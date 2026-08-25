"""进程内值班状态：调度器是否在跑、下一轮何时到。"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.models import Trader

_scheduler = None
_ping: dict = {"at": 0.0, "ok": None}
_snap: dict[str, tuple[float, object]] = {}
_SNAP_TTL = 12.0


def set_scheduler(sched) -> None:
    """main 启动后挂上调度器。"""
    global _scheduler
    _scheduler = sched


def scheduler_info() -> dict:
    """给 /health 用。进程未走 lifespan 时 scheduler_ok 为假。"""
    if _scheduler is None:
        return {"scheduler_ok": False, "jobs": []}
    jobs = []
    try:
        if _scheduler.running:
            jobs = [j.id for j in _scheduler.get_jobs()]
    except Exception:
        return {"scheduler_ok": False, "jobs": []}
    return {"scheduler_ok": bool(_scheduler.running), "jobs": jobs}


def next_cycle_at(trader: Trader, now: datetime | None = None) -> datetime | None:
    """例行下一轮。未启动则空；点预测不占档。启动后尚未跑过则马上到期，过期也马上到期。"""
    if not trader.running:
        return None
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    mins = settings.live_cycle_minutes()
    started = getattr(trader, "running_since", None)
    last = trader.last_cycle_at

    def aware(v: datetime | None) -> datetime | None:
        if v is None:
            return None
        if getattr(v, "tzinfo", None) is None:
            return v.replace(tzinfo=timezone.utc)
        return v

    started = aware(started)
    last = aware(last)
    if started and last and last < started:
        last = None
    if last is None:
        return now
    nxt = last + timedelta(minutes=mins)
    if nxt <= now:
        return now
    return nxt


def note_exchange(ok: bool) -> None:
    """采集或账户同步后记下交易所是否通。"""
    _ping["ok"] = bool(ok)
    _ping["at"] = time.time()


def exchange_ok(ttl: float = 180.0) -> bool | None:
    """读采集留下的缓存，避免 /health 每 2 秒打币安。过期则空。"""
    if _ping["ok"] is None:
        return None
    if time.time() - float(_ping["at"] or 0) > ttl:
        return None
    return bool(_ping["ok"])


def cached_snap(key: str):
    """看板账户快照。过期返回 None。"""
    item = _snap.get(key)
    if not item:
        return None
    at, val = item
    if time.time() - at > _SNAP_TTL:
        return None
    return val


def store_snap(key: str, val) -> None:
    """写入账户快照缓存。"""
    _snap[key] = (time.time(), val)


def drop_snap(key: str | None = None) -> None:
    """下单或切网后丢掉缓存。"""
    if key is None:
        _snap.clear()
        return
    _snap.pop(key, None)
