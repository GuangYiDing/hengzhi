"""FastAPI 入口：默认只绑 127.0.0.1。进程一启动就开始采集信息。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.db import SessionLocal, ensure_schema
from app.engine import get_or_create_trader, run_cycle, scheduled_traders
from app.models import Trader
from app.ingest import INGEST_SEC, note_watch, run_ingest, should_wake
from app.protect import run_protect
from app.ops import backup_db, check_cycle_watchdog
from app.runtime import set_scheduler
from app.auth import auth_router, require_owner
from app.routers import public_router, router

scheduler = AsyncIOScheduler()


async def _ingest_job():
    """常驻采集，与是否交易无关。"""
    await asyncio.to_thread(run_ingest)


async def _scheduled_cycle():
    """例行决策。各网独立；刚被新闻叫醒过则跳过。"""
    db = SessionLocal()
    due: list[str] = []
    try:
        gap = max(20, min(120, int(settings.live_cycle_minutes() * 12)))
        now = datetime.now(timezone.utc)
        for t in scheduled_traders(db):
            last = t.last_cycle_at
            started = getattr(t, "running_since", None) or getattr(t, "predicting_since", None)
            if last is not None and last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            if started is not None and started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            if started and last and last < started:
                last = None
            if last is not None and (now - last).total_seconds() < gap:
                continue
            due.append(t.network)
    finally:
        db.close()
    for net in due:
        await run_cycle("sched", net)


def refresh_schedule() -> None:
    """设置改了决策间隔后重挂任务。"""
    if not scheduler.running:
        return
    mins = settings.live_cycle_minutes()
    for jid in ("cycle15", "cycle"):
        try:
            scheduler.remove_job(jid)
        except Exception:
            pass
    scheduler.add_job(
        _scheduled_cycle,
        IntervalTrigger(minutes=mins),
        id="cycle",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=600,
    )
    scheduler.add_job(
        _watch_job,
        IntervalTrigger(seconds=60),
        id="watch",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=120,
    )


async def _protect_job():
    """有仓时 20 秒保护：代码保本/回吐，侦察再叫醒对应网络。"""
    result = await asyncio.to_thread(run_protect)
    wakes = list(result.get("wakes") or [])
    if not wakes and result.get("wake") and result.get("network"):
        wakes = [result["network"]]
    for net in wakes:
        await run_cycle("protect", net)


async def _watch_job():
    """每分钟看新新闻和结构异动，提前决策。"""
    db = SessionLocal()
    nets: list[str] = []
    try:
        from app.engine import busy

        if busy():
            return
        for t in scheduled_traders(db):
            if not should_wake(db, t):
                continue
            note_watch(db, t.id)
            nets.append(t.network)
        db.commit()
    finally:
        db.close()
    for net in nets:
        await run_cycle("watch", net)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """建表、恢复调度、立刻采集一轮。"""
    if settings.public_bind_blocked():
        raise RuntimeError("对外监听必须设置 DESK_PASSWORD")
    ensure_schema()
    db = SessionLocal()
    try:
        get_or_create_trader(db)
    finally:
        db.close()
    scheduler.add_job(
        _ingest_job,
        IntervalTrigger(seconds=INGEST_SEC),
        id="ingest",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=INGEST_SEC,
        next_run_time=datetime.now(timezone.utc),
    )
    scheduler.add_job(
        _scheduled_cycle,
        IntervalTrigger(minutes=settings.live_cycle_minutes()),
        id="cycle",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=600,
    )
    scheduler.add_job(
        _protect_job,
        IntervalTrigger(seconds=20),
        id="protect",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=30,
    )
    scheduler.add_job(
        _watch_job,
        IntervalTrigger(seconds=60),
        id="watch",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=120,
    )
    scheduler.add_job(
        _watchdog_job,
        IntervalTrigger(minutes=5),
        id="watchdog",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=120,
    )
    scheduler.add_job(
        _backup_job,
        IntervalTrigger(hours=6),
        id="backup",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc),
    )
    scheduler.start()
    set_scheduler(scheduler)
    db = SessionLocal()
    try:
        get_or_create_trader(db)
        boot_nets = [t.network for t in scheduled_traders(db)]
    finally:
        db.close()
    for net in boot_nets:
        # 进程起来时若交易已是启动状态，不要干等到下一轮例行决策。
        asyncio.create_task(_boot_cycle(net))
    yield
    scheduler.shutdown(wait=False)


async def _boot_cycle(network: str | None = None):
    """启动后补一轮决策。"""
    await asyncio.sleep(2)
    await run_cycle("boot", network)


async def _watchdog_job():
    """交易已启动却长时间无决策则告警。"""

    def run():
        db = SessionLocal()
        try:
            check_cycle_watchdog(db)
        finally:
            db.close()

    await asyncio.to_thread(run)


async def _backup_job():
    """SQLite 热备份。"""
    await asyncio.to_thread(backup_db)


app = FastAPI(title="AIBI", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(auth_router, prefix="/api")
app.include_router(public_router, prefix="/api")
app.include_router(router, prefix="/api", dependencies=[Depends(require_owner)])


def _scrub(text: str) -> str:
    """异常正文里抠掉密钥。"""
    out = text
    for secret in (
        settings.llm_api_key,
        settings.binance_testnet_api_secret,
        settings.binance_mainnet_api_secret,
        settings.binance_api_secret,
        settings.active_api_secret,
        settings.desk_password,
        settings.telegram_bot_token,
    ):
        s = (secret or "").strip()
        if len(s) >= 6:
            out = out.replace(s, "***")
    return out


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception):
    """未捕获错误不回 Settings、不回密钥。"""
    if isinstance(exc, HTTPException):
        raise exc
    return JSONResponse({"detail": _scrub(str(exc))[:300]}, status_code=500)

_dist = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if _dist.exists():
    _index = _dist / "index.html"

    @app.get("/desk")
    @app.get("/view")
    def spa_pages():
        """生产环境前端路由，交给 index.html。"""
        return FileResponse(_index)

    app.mount("/", StaticFiles(directory=str(_dist), html=True), name="ui")
