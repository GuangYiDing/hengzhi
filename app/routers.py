"""HTTP API。前端只读这里，不下单。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.alloc import alloc_usdt, budget_left, equity_target, used_margin, working_equity
from app.book import book_from_decision as _book_out
from app.config import ROOT, settings
from app.account import sync_venue_account
from app.db import SessionLocal, get_db
from app.circuit import apply_circuit
from app.engine import (
    busy,
    clear_automation,
    close_symbol,
    flatten,
    get_or_create_trader,
    is_predicting,
    overlays,
    preflight,
    run_cycle,
)
from app.notify import event as notify_event
from app.notify import send as telegram_send
from app.stats import closed_attribution
from app.llm import LLMError, probe
from app.market import factor_matrix, fetch_chart, fetch_strip
from app.memory import delete_one, list_all, set_pin
from app.models import AppEvent, Decision, EquitySnap, Fill, Position, Review, Trader, utcnow
from app.runtime import cached_snap, drop_snap, exchange_ok, next_cycle_at, scheduler_info, store_snap
from app.news import recent_for_api, refresh as news_refresh
from app.review import session_review
from app.aux import snapshot as aux_snapshot
from app.ingest import latest_factor_rows, live_payload, status as ingest_status
from app.protect import status as protect_status
from app.sources import add_source, ai_maintain, load_catalog, probe_all, set_enabled
from app.universe import (
    accept_all_pending,
    accept_pending,
    add_symbol,
    ai_pick,
    listed_catalog,
    load_state as load_universe,
    reject_pending,
    remove_symbol,
    set_enabled as set_universe_enabled,
    set_mode as set_universe_mode,
)
from app.venue import BinanceVenue
from app.auth import current_role
from app.public import build_public_board

public_router = APIRouter()
router = APIRouter()


class CloseBody(BaseModel):
    """手动平仓。"""

    symbol: str


class ResetBody(BaseModel):
    """重置本地日记。不会给币安账户加钱。"""

    wipe: str = "journal"


class PinBody(BaseModel):
    """钉选记忆。"""

    pin: int = 1


class SetupBody(BaseModel):
    """设置页写入本机 .env。空 Key 表示不改已有值。"""

    llm_api_key: str | None = None
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_reasoning_effort: str | None = None
    llm_context_tokens: int | None = None
    xai_api_key: str | None = None  # 兼容旧字段
    binance_api_key: str | None = None  # 兼容：写入当前网络那一套
    binance_api_secret: str | None = None
    binance_testnet_api_key: str | None = None
    binance_testnet_api_secret: str | None = None
    binance_mainnet_api_key: str | None = None
    binance_mainnet_api_secret: str | None = None
    binance_network: str | None = None
    i_understand_mainnet: str | None = None
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    desk_password: str | None = None
    equity_target: float | None = None
    cycle_minutes: int | None = None
    testnet_alloc_usdt: float | None = None
    mainnet_alloc_usdt: float | None = None
    testnet_equity_target: float | None = None
    mainnet_equity_target: float | None = None


def _desk_status(db: Session) -> dict:
    """测试网/正式网各自是否在跑。"""
    rows = {t.network: t for t in db.query(Trader).all()}
    out = {}
    for net in ("testnet", "mainnet"):
        t = rows.get(net)
        out[net] = {
            "running": bool(t.running) if t else False,
            "predicting": is_predicting(t) if t else False,
            "equity": float(t.last_equity) if t else None,
            "alloc_usdt": alloc_usdt(net),
            "equity_target": equity_target(net),
            "last_error": t.last_error if t else None,
        }
    return out


def _dt(v):
    """datetime 转 iso。"""
    if v is None:
        return None
    if getattr(v, "tzinfo", None) is None:
        v = v.replace(tzinfo=timezone.utc)
    return v.isoformat()


def _duty_out() -> dict:
    """看板值班字段：密钥有没有配齐，不含密钥本身。"""
    return {
        "has_llm": bool(settings.llm_api_key),
        "has_binance": bool(settings.active_api_key and settings.active_api_secret),
        "has_testnet_keys": bool(settings.binance_testnet_api_key and settings.binance_testnet_api_secret),
        "has_mainnet_keys": bool(settings.binance_mainnet_api_key and settings.binance_mainnet_api_secret),
        "reasoning_effort": settings.llm_reasoning_effort,
    }


@public_router.get("/health")
def health(request: Request, db: Session = Depends(get_db)):
    """存活。游客只看到网络和模型名；管理员另见值班字段，不含密钥。"""
    out = {
        "ok": True,
        "network": "mainnet" if settings.is_mainnet else "testnet",
        "model": settings.llm_model,
        "protocol": "responses",
        "reasoning_effort": settings.llm_reasoning_effort,
    }
    if current_role(request) != "owner":
        return out
    out.update(
        llm_base_url=settings.llm_base_url,
        has_llm=bool(settings.llm_api_key),
        has_xai=bool(settings.llm_api_key),
        has_binance=bool(settings.active_api_key and settings.active_api_secret),
        has_binance_key=bool(settings.active_api_key),
        has_binance_secret=bool(settings.active_api_secret),
        has_testnet_keys=bool(settings.binance_testnet_api_key and settings.binance_testnet_api_secret),
        has_mainnet_keys=bool(settings.binance_mainnet_api_key and settings.binance_mainnet_api_secret),
        host=settings.host,
        has_telegram=bool(settings.telegram_bot_token and settings.telegram_chat_id),
        has_desk_password=bool((settings.desk_password or "").strip()),
        reasoning_effort=settings.llm_reasoning_effort,
        cycle_minutes=settings.live_cycle_minutes(),
    )
    try:
        t = get_or_create_trader(db)
        last = t.last_cycle_at
        age = None
        if last is not None:
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            age = int((datetime.now(timezone.utc) - last).total_seconds())
        from app.ops import list_backups

        baks = list_backups()
        out.update(
            db_ok=True,
            running=bool(t.running),
            predicting=is_predicting(t),
            last_cycle_at=_dt(t.last_cycle_at),
            last_cycle_age_sec=age,
            circuit=bool(t.circuit_reason),
            safe_mode=t.consecutive_llm_fail >= 3,
            consecutive_llm_fail=int(t.consecutive_llm_fail or 0),
            latest_backup=baks[0]["name"] if baks else None,
            running_since=_dt(getattr(t, "running_since", None)),
            last_error=(t.last_error or "")[:200] or None,
            next_cycle_at=_dt(next_cycle_at(t)),
            exchange_ok=exchange_ok(),
            **scheduler_info(),
        )
    except Exception:
        out["db_ok"] = False
    return out


@public_router.get("/public")
def api_public(db: Session = Depends(get_db)):
    """游客看板。不打币安、不带提示词。"""
    return build_public_board(db)


@router.get("/settings")
def get_settings(db: Session = Depends(get_db)):
    """设置表单回显，不返回完整密钥。"""
    key = settings.llm_api_key
    tk = settings.binance_testnet_api_key
    mk = settings.binance_mainnet_api_key
    running = {t.network: bool(t.running) for t in db.query(Trader).all()}
    return {
        "llm_base_url": settings.llm_base_url,
        "llm_model": settings.llm_model,
        "llm_reasoning_effort": settings.llm_reasoning_effort,
        "llm_context_tokens": settings.normalized_context_tokens(),
        "has_llm_key": bool(key),
        "llm_key_hint": ("••••" + key[-4:]) if len(key) >= 4 else "",
        "has_binance": bool(settings.active_api_key and settings.active_api_secret),
        "has_testnet_keys": bool(tk and settings.binance_testnet_api_secret),
        "has_mainnet_keys": bool(mk and settings.binance_mainnet_api_secret),
        "testnet_key_hint": ("••••" + tk[-4:]) if len(tk) >= 4 else "",
        "mainnet_key_hint": ("••••" + mk[-4:]) if len(mk) >= 4 else "",
        "binance_network": settings.binance_network,
        "i_understand_mainnet": settings.i_understand_mainnet,
        "protocol": "responses",
        "has_telegram": bool(settings.telegram_bot_token and settings.telegram_chat_id),
        "has_desk_password": bool((settings.desk_password or "").strip()),
        "equity_target": float(equity_target() or 0),
        "cycle_minutes": settings.live_cycle_minutes(),
        "risk_pct": float(settings.risk_pct),
        "max_leverage": int(settings.max_leverage),
        "max_positions": int(settings.max_positions),
        "testnet_alloc_usdt": float(settings.testnet_alloc_usdt or 0),
        "mainnet_alloc_usdt": float(settings.mainnet_alloc_usdt or 0),
        "testnet_equity_target": float(settings.testnet_equity_target or 0),
        "mainnet_equity_target": float(settings.mainnet_equity_target or 0),
        "testnet_running": bool(running.get("testnet")),
        "mainnet_running": bool(running.get("mainnet")),
    }


class BinanceTestBody(BaseModel):
    """币安连通测试，可用表单里尚未保存的密钥。"""

    binance_api_key: str | None = None
    binance_api_secret: str | None = None
    binance_testnet_api_key: str | None = None
    binance_testnet_api_secret: str | None = None
    binance_mainnet_api_key: str | None = None
    binance_mainnet_api_secret: str | None = None
    binance_network: str | None = None


class LlmTestBody(BaseModel):
    """模型连通测试。可带表单里尚未保存的配置。"""

    prompt: str = "你好"
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = None
    reasoning_effort: str | None = None


@router.get("/preflight")
def api_preflight():
    """启动前自检。"""
    return preflight()


@router.post("/llm/test")
def api_llm_test(body: LlmTestBody):
    """发「你好」之类，必须有回复才算模型可用。"""
    try:
        return probe(
            body.prompt or "你好",
            api_key=body.llm_api_key,
            base_url=body.llm_base_url,
            model=body.llm_model,
            reasoning_effort=body.reasoning_effort,
        )
    except LLMError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/binance/test")
def api_binance_test(body: BinanceTestBody):
    """拉一次账户，能读到权益才算测试网/正式网配好。"""
    from app.binance_client import BinanceClient, BinanceError
    from app.config import settings as st

    net = (body.binance_network or st.binance_network or "testnet").lower()
    if net == "mainnet":
        form_k = body.binance_mainnet_api_key or body.binance_api_key
        form_s = body.binance_mainnet_api_secret or body.binance_api_secret
        saved_k, saved_s = st.binance_mainnet_api_key, st.binance_mainnet_api_secret
    else:
        form_k = body.binance_testnet_api_key or body.binance_api_key
        form_s = body.binance_testnet_api_secret or body.binance_api_secret
        saved_k, saved_s = st.binance_testnet_api_key, st.binance_testnet_api_secret
    if form_k or form_s:
        if not form_k or not form_s:
            raise HTTPException(400, "测试时请同时填写该网络的 API Key 和 Secret")
        key, secret = form_k, form_s
    else:
        key, secret = saved_k, saved_s
    base = st.binance_mainnet_base if net == "mainnet" else st.binance_testnet_base
    if not key or not secret:
        which = "正式网" if net == "mainnet" else "测试网"
        raise HTTPException(400, f"请先填写{which} API Key 和 Secret（Secret 不会回显）")
    try:
        # 允许在未解锁正式网时先验证密钥，真正下单仍走 mainnet_unlocked。
        c = BinanceClient(base=base.rstrip("/"), api_key=key, api_secret=secret, allow_mainnet=True)
        c.ping()
        acc = c.account()
        equity = float(acc.get("totalMarginBalance") or acc.get("availableBalance") or 0)
        return {
            "ok": True,
            "network": net,
            "base": base,
            "equity": equity,
            "available": float(acc.get("availableBalance") or 0),
        }
    except BinanceError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(400, f"币安连不上: {exc}") from exc


@router.post("/setup")
def setup(body: SetupBody):
    """把密钥写进 .env 并热更新 settings（进程内）。"""
    path = ROOT / ".env"
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    kv = _parse_env(existing)
    llm_key = body.llm_api_key if body.llm_api_key not in (None, "") else body.xai_api_key
    net = (body.binance_network or settings.binance_network or "testnet").lower()
    testnet_k, testnet_s = body.binance_testnet_api_key, body.binance_testnet_api_secret
    mainnet_k, mainnet_s = body.binance_mainnet_api_key, body.binance_mainnet_api_secret
    # 旧表单只传一对密钥：落到当前选中的网络，不覆盖另一套。
    if body.binance_api_key and not testnet_k and not mainnet_k:
        if net == "mainnet":
            mainnet_k = body.binance_api_key
            mainnet_s = body.binance_api_secret
        else:
            testnet_k = body.binance_api_key
            testnet_s = body.binance_api_secret
    mapping = {
        "LLM_API_KEY": llm_key,
        "LLM_BASE_URL": body.llm_base_url,
        "LLM_MODEL": body.llm_model,
        "LLM_REASONING_EFFORT": body.llm_reasoning_effort,
        "LLM_CONTEXT_TOKENS": None if body.llm_context_tokens is None else str(int(body.llm_context_tokens)),
        "BINANCE_TESTNET_API_KEY": testnet_k,
        "BINANCE_TESTNET_API_SECRET": testnet_s,
        "BINANCE_MAINNET_API_KEY": mainnet_k,
        "BINANCE_MAINNET_API_SECRET": mainnet_s,
        "BINANCE_NETWORK": body.binance_network,
        "I_UNDERSTAND_MAINNET": body.i_understand_mainnet,
        "TELEGRAM_BOT_TOKEN": body.telegram_bot_token,
        "TELEGRAM_CHAT_ID": body.telegram_chat_id,
        "DESK_PASSWORD": body.desk_password,
        "EQUITY_TARGET": None if body.equity_target is None else str(body.equity_target),
        "CYCLE_MINUTES": None if body.cycle_minutes is None else str(int(body.cycle_minutes)),
        "TESTNET_ALLOC_USDT": None if body.testnet_alloc_usdt is None else str(body.testnet_alloc_usdt),
        "MAINNET_ALLOC_USDT": None if body.mainnet_alloc_usdt is None else str(body.mainnet_alloc_usdt),
        "TESTNET_EQUITY_TARGET": None if body.testnet_equity_target is None else str(body.testnet_equity_target),
        "MAINNET_EQUITY_TARGET": None if body.mainnet_equity_target is None else str(body.mainnet_equity_target),
    }
    for k, v in mapping.items():
        if v is not None and str(v) != "":
            kv[k] = str(v)
    _migrate_env_keys(kv)
    text = "\n".join(f"{k}={v}" for k, v in kv.items()) + "\n"
    path.write_text(text, encoding="utf-8")
    if llm_key:
        settings.llm_api_key = llm_key
        from app.llm import reset_client

        reset_client()
    if body.llm_base_url:
        settings.llm_base_url = body.llm_base_url.rstrip("/")
        from app.llm import reset_client

        reset_client()
    if body.llm_model:
        settings.llm_model = body.llm_model
    if body.llm_reasoning_effort:
        from app.llm import normalize_effort

        settings.llm_reasoning_effort = normalize_effort(body.llm_reasoning_effort)
    if body.llm_context_tokens is not None:
        from app.config import normalize_context_tokens

        settings.llm_context_tokens = normalize_context_tokens(body.llm_context_tokens)
    if kv.get("BINANCE_TESTNET_API_KEY"):
        settings.binance_testnet_api_key = kv["BINANCE_TESTNET_API_KEY"]
    if kv.get("BINANCE_TESTNET_API_SECRET"):
        settings.binance_testnet_api_secret = kv["BINANCE_TESTNET_API_SECRET"]
    if kv.get("BINANCE_MAINNET_API_KEY"):
        settings.binance_mainnet_api_key = kv["BINANCE_MAINNET_API_KEY"]
    if kv.get("BINANCE_MAINNET_API_SECRET"):
        settings.binance_mainnet_api_secret = kv["BINANCE_MAINNET_API_SECRET"]
    if body.binance_network:
        settings.binance_network = body.binance_network
    if body.i_understand_mainnet is not None:
        settings.i_understand_mainnet = body.i_understand_mainnet
    if body.telegram_bot_token:
        settings.telegram_bot_token = body.telegram_bot_token
    if body.telegram_chat_id:
        settings.telegram_chat_id = body.telegram_chat_id
    if body.desk_password:
        settings.desk_password = body.desk_password
    if body.equity_target is not None:
        settings.equity_target = max(0.0, float(body.equity_target))
    if body.testnet_alloc_usdt is not None:
        settings.testnet_alloc_usdt = max(0.0, float(body.testnet_alloc_usdt))
    if body.mainnet_alloc_usdt is not None:
        settings.mainnet_alloc_usdt = max(0.0, float(body.mainnet_alloc_usdt))
    if body.testnet_equity_target is not None:
        settings.testnet_equity_target = max(0.0, float(body.testnet_equity_target))
    if body.mainnet_equity_target is not None:
        settings.mainnet_equity_target = max(0.0, float(body.mainnet_equity_target))
    if body.cycle_minutes is not None:
        settings.cycle_minutes = max(1, min(60, int(body.cycle_minutes)))
        try:
            from app.main import refresh_schedule

            refresh_schedule()
        except Exception:
            pass
    sdb = SessionLocal()
    try:
        for net in ("testnet", "mainnet"):
            t = get_or_create_trader(sdb, net)
            sync_venue_account(sdb, t)
        sdb.commit()
    finally:
        sdb.close()
    return {"ok": True, "network": settings.binance_network, "llm_base_url": settings.llm_base_url}


class NetworkBody(BaseModel):
    """顶栏切换测试网/正式网。"""

    network: str
    i_understand_mainnet: str | None = None


class SourceToggle(BaseModel):
    """新闻源开关。"""

    id: str
    enabled: bool


class SourceAdd(BaseModel):
    """追加新闻/辅助源。"""

    name: str
    url: str
    kind: str = "rss"
    group: str = "news"


def _parse_env(text: str) -> dict[str, str]:
    """简单 .env 解析。"""
    out: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip() or line.strip().startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _migrate_env_keys(kv: dict[str, str]) -> None:
    """旧的一对 BINANCE_API_* 拷到当前网络，不覆盖已分开保存的。"""
    net = (kv.get("BINANCE_NETWORK") or settings.binance_network or "testnet").lower()
    legacy_k = (kv.get("BINANCE_API_KEY") or "").strip()
    legacy_s = (kv.get("BINANCE_API_SECRET") or "").strip()
    if not legacy_k:
        return
    if net == "mainnet" and not (kv.get("BINANCE_MAINNET_API_KEY") or "").strip():
        kv["BINANCE_MAINNET_API_KEY"] = legacy_k
        kv["BINANCE_MAINNET_API_SECRET"] = legacy_s
    elif net != "mainnet" and not (kv.get("BINANCE_TESTNET_API_KEY") or "").strip():
        kv["BINANCE_TESTNET_API_KEY"] = legacy_k
        kv["BINANCE_TESTNET_API_SECRET"] = legacy_s


def _write_env(updates: dict[str, str]) -> None:
    """合并写 .env。"""
    path = ROOT / ".env"
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    kv = _parse_env(existing)
    for k, v in updates.items():
        if v is not None:
            kv[k] = str(v)
    _migrate_env_keys(kv)
    path.write_text("\n".join(f"{k}={v}" for k, v in kv.items()) + "\n", encoding="utf-8")


@router.post("/network")
def api_network(body: NetworkBody, db: Session = Depends(get_db)):
    """顶栏切换网络。正式网必须确认。"""
    net = (body.network or "").lower()
    if net not in {"testnet", "mainnet"}:
        raise HTTPException(400, "只能是 testnet 或 mainnet")
    if net == "mainnet":
        confirm = (body.i_understand_mainnet or settings.i_understand_mainnet or "").lower()
        if confirm not in {"yes", "true", "1"}:
            raise HTTPException(409, "切换正式网将使用真金，请确认（yes）")
        if not (settings.binance_mainnet_api_key and settings.binance_mainnet_api_secret):
            raise HTTPException(409, "请先在设置里单独填写正式网 API Key / Secret")
        settings.i_understand_mainnet = "yes"
        _write_env({"BINANCE_NETWORK": "mainnet", "I_UNDERSTAND_MAINNET": "yes"})
    else:
        if not (settings.binance_testnet_api_key and settings.binance_testnet_api_secret):
            raise HTTPException(409, "请先在设置里单独填写测试网 API Key / Secret")
        _write_env({"BINANCE_NETWORK": "testnet"})
    settings.binance_network = net
    get_or_create_trader(db, net)
    db.commit()
    drop_snap()
    return {"ok": True, "network": net, "base": settings.fapi_base}


@router.get("/desk")
def desk(db: Session = Depends(get_db)):
    """看板聚合。"""
    trader = get_or_create_trader(db)
    if (
        settings.active_api_key
        and settings.active_api_secret
        and trader.last_error
        and ("BINANCE_API" in trader.last_error or "缺少" in trader.last_error)
    ):
        trader.last_error = None
        db.commit()
    venue = BinanceVenue(network=trader.network)
    account = {
        "cash": trader.last_cash,
        "equity": trader.last_equity,
        "unrealized": trader.last_unrealized,
        "starting_equity": trader.starting_equity,
        "day_pnl": None,
        "return_pct": None,
    }
    positions = []
    feed_error = None
    try:
        snap = cached_snap(trader.network)
        if snap is None:
            snap = venue.snapshot(overlays(db, trader))
            store_snap(trader.network, snap)
        if (
            trader.last_cash != snap.cash
            or trader.last_equity != snap.equity
            or trader.last_unrealized != snap.unrealized
        ):
            trader.last_cash = snap.cash
            trader.last_equity = snap.equity
            trader.last_unrealized = snap.unrealized
        if sync_venue_account(db, trader, live_equity=snap.equity):
            db.commit()
        if trader.starting_equity is None and snap.equity:
            cap = alloc_usdt(trader.network)
            trader.starting_equity = min(cap, snap.equity) if cap > 0 else snap.equity
        # 轮询成功则清掉「缺 Key」这类过期提示，不覆盖模型调度错误。
        if trader.last_error and any(
            x in trader.last_error
            for x in ("BINANCE_API_KEY", "BINANCE_API_SECRET", "缺少", "Server disconnected")
        ):
            trader.last_error = None
        db.commit()
        account.update(cash=snap.cash, equity=snap.equity, unrealized=snap.unrealized)
        circ = apply_circuit(db, trader, working_equity(snap, trader.network), notify_change=False)
        account["drawdown"] = circ.get("drawdown")
        account["day_loss_pct"] = circ.get("day_loss_pct")
        account["peak_equity"] = trader.peak_equity
        db.commit()
        local = {
            p.symbol: p
            for p in db.query(Position).filter(Position.trader_id == trader.id, Position.status == "open")
        }
        for p in snap.positions:
            loc = local.get(p.symbol)
            positions.append(
                {
                    **p.model_dump(),
                    "thesis": loc.thesis if loc else p.thesis,
                    "bear_case": loc.bear_case if loc else None,
                    "stop_loss": loc.stop_loss if loc else p.stop_loss,
                    "take_profit": loc.take_profit if loc else p.take_profit,
                    "confidence": loc.confidence if loc else None,
                    "id": loc.id if loc else None,
                    "sl_order_id": (loc.sl_order_id if loc else "") or "",
                    "tp_order_id": (loc.tp_order_id if loc else "") or "",
                }
            )
    except Exception as exc:
        feed_error = str(exc)
        # 看板轮询失败不写进 last_error，避免配好密钥后红条永远不消失。
        circ = apply_circuit(db, trader, float(account.get("equity") or 0), notify_change=False)
        account["drawdown"] = circ.get("drawdown")
        account["day_loss_pct"] = circ.get("day_loss_pct")
        account["peak_equity"] = trader.peak_equity
        db.commit()

    sleeve_snap = SimpleNamespace(
        equity=account["equity"],
        cash=account["cash"],
        unrealized=account["unrealized"],
        positions=[SimpleNamespace(margin=p.get("margin") or 0) for p in positions],
    )
    sleeve = working_equity(sleeve_snap, trader.network)
    cap = alloc_usdt(trader.network)
    account["alloc_usdt"] = cap
    account["working_equity"] = sleeve
    account["used_margin"] = used_margin(sleeve_snap)
    account["budget_left"] = budget_left(sleeve_snap, trader.network)
    if trader.starting_equity:
        account["return_pct"] = (sleeve - trader.starting_equity) / trader.starting_equity
    day_pnl = _day_pnl(db, trader, sleeve if cap > 0 else account["equity"])
    account["day_pnl"] = day_pnl

    curve = (
        db.query(EquitySnap)
        .filter(EquitySnap.trader_id == trader.id)
        .order_by(EquitySnap.ts.desc())
        .limit(240)
        .all()
    )
    curve = list(reversed(curve))
    latest = None
    for row in (
        db.query(Decision)
        .filter(Decision.trader_id == trader.id)
        .order_by(Decision.id.desc())
        .limit(12)
        .all()
    ):
        from app.ops import is_junk_decision

        if not is_junk_decision(row.raw_response, row.thought):
            latest = row
            break
    fills = (
        db.query(Fill).filter(Fill.trader_id == trader.id).order_by(Fill.id.desc()).limit(10).all()
    )
    reviews = (
        db.query(Review).filter(Review.trader_id == trader.id).order_by(Review.id.desc()).limit(5).all()
    )
    return {
        "trader": {
            "id": trader.id,
            "model": trader.model,
            "reasoning_effort": settings.llm_reasoning_effort,
            "network": trader.network,
            "running": bool(trader.running),
            "predicting": is_predicting(trader),
            "cycle_count": trader.cycle_count,
            "last_cycle_at": _dt(trader.last_cycle_at),
            "last_error": trader.last_error,
            "prompt_version": trader.prompt_version,
            "safe_mode": trader.consecutive_llm_fail >= 3,
            "circuit": bool(trader.circuit_reason),
            "circuit_reason": trader.circuit_reason,
            "circuit_at": _dt(trader.circuit_at),
            "peak_equity": trader.peak_equity,
            "stop_reason": trader.stop_reason,
            "equity_target": float(equity_target(trader.network) or 0),
            "cycle_minutes": settings.live_cycle_minutes(),
            "alloc_usdt": float(alloc_usdt(trader.network) or 0),
            "running_since": _dt(getattr(trader, "running_since", None)),
            "predicting_since": _dt(getattr(trader, "predicting_since", None)),
            "next_cycle_at": _dt(next_cycle_at(trader)),
        },
        "feed_error": feed_error,
        "account": account,
        "positions": positions,
        "stats": closed_attribution(db, trader.id),
        "equity_curve": [
            {"t": _dt(s.ts), "equity": s.equity, "btc_mark": s.btc_mark} for s in curve[-400:]
        ],
        "latest_decision": _dec_out(latest, full=False) if latest else None,
        "recent_fills": [_fill_out(f) for f in fills],
        "recent_reviews": [_rev_out(r) for r in reviews],
        "busy": busy(),
        "ingest": ingest_status(),
        "live": live_payload(db),
        "duty": _duty_out(),
        "protect": _protect_out(),
        "desks": _desk_status(db),
    }


class UniverseModeBody(BaseModel):
    """品种权限。"""

    mode: str


class UniverseToggleBody(BaseModel):
    """开关某个品种。"""

    id: str
    enabled: bool


class UniverseAddBody(BaseModel):
    """加入品种。"""

    symbol: str


@router.get("/universe")
def api_universe():
    """交易品种目录。"""
    return load_universe()


@router.get("/universe/listed")
def api_universe_listed():
    """币安当前可交易的 USDT 永续清单（按成交额）。"""
    try:
        rows = listed_catalog()
    except Exception as exc:
        raise HTTPException(502, f"拉币种失败: {exc}") from exc
    return {"count": len(rows), "symbols": rows}


@router.post("/universe/mode")
def api_universe_mode(body: UniverseModeBody):
    """仅自选 / AI 推荐待确认 / AI 可自行加入。"""
    try:
        return set_universe_mode(body.mode)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/universe/toggle")
def api_universe_toggle(body: UniverseToggleBody):
    """启用或关掉某个品种。"""
    return set_universe_enabled(body.id, body.enabled)


@router.post("/universe/add")
def api_universe_add(body: UniverseAddBody):
    """自选加入，校验币安 USDT 永续。"""
    try:
        return add_symbol(body.symbol, source="user")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/universe/remove")
def api_universe_remove(body: UniverseAddBody):
    """移出自选。内置币只关闭。"""
    return remove_symbol(body.symbol)


@router.post("/universe/accept")
def api_universe_accept(body: UniverseAddBody):
    """采纳 AI 推荐。"""
    try:
        return accept_pending(body.symbol)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/universe/reject")
def api_universe_reject(body: UniverseAddBody):
    """忽略 AI 推荐。"""
    return reject_pending(body.symbol)


@router.post("/universe/accept-all")
def api_universe_accept_all():
    """采纳全部 AI 推荐。"""
    return accept_all_pending()


@router.post("/universe/ai-pick")
def api_universe_ai_pick():
    """当场让模型根据成交额和新闻帮你选币，写入待确认。"""
    try:
        return ai_pick()
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/ingest")
def api_ingest():
    """采集状态。程序启动后就会跑，不必点交易启动。"""
    return ingest_status()


@router.get("/live")
def api_live(db: Session = Depends(get_db)):
    """页面实时采集：新闻、因子、辅助数据均来自已入库快照。"""
    return live_payload(db)


def _day_pnl(db: Session, trader: Trader, equity: float) -> float | None:
    """当日盈亏：相对 UTC 0 点前最后一根。有 AI 额度时按额度截。"""
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    prev = (
        db.query(EquitySnap)
        .filter(EquitySnap.trader_id == trader.id, EquitySnap.ts < start)
        .order_by(EquitySnap.ts.desc())
        .first()
    )
    cap = alloc_usdt(trader.network)
    if prev:
        base = float(prev.equity)
        if cap > 0:
            base = min(base, cap)
        return equity - base
    if trader.starting_equity:
        return equity - trader.starting_equity
    return None


def _dec_out(d: Decision, *, full: bool = False) -> dict:
    """决策序列化。列表默认不带完整提示词。"""
    from app.ops import is_junk_decision

    out = {
        "id": d.id,
        "cycle": d.cycle,
        "kind": getattr(d, "kind", None) or "trade",
        "thought": d.thought,
        "actions": json.loads(d.actions_json or "[]"),
        "accepted": json.loads(d.accepted_json or "[]"),
        "rejected": json.loads(d.rejected_json or "[]"),
        "latency_ms": d.latency_ms,
        "ts": _dt(d.ts),
        "failed": is_junk_decision(d.raw_response, d.thought),
        "book": _book_out(d),
    }
    if full:
        out["raw_response"] = d.raw_response
        out["user_prompt"] = d.user_prompt
    return out


def _protect_out() -> dict:
    """仓内保护状态。"""
    try:
        return protect_status()
    except Exception:
        return {}


def _fill_out(f: Fill) -> dict:
    """成交序列化。"""
    return {
        "id": f.id,
        "symbol": f.symbol,
        "side": f.side,
        "action": f.action,
        "qty": f.qty,
        "price": f.price,
        "fee": f.fee,
        "reason": f.reason,
        "order_id": f.order_id,
        "client_order_id": getattr(f, "client_order_id", None),
        "ts": _dt(f.ts),
    }


def _rev_out(r: Review) -> dict:
    """复盘序列化。"""
    return {
        "id": r.id,
        "kind": r.kind,
        "position_id": r.position_id,
        "title": r.title,
        "body": r.body,
        "grade": r.grade,
        "thesis_valid": r.thesis_valid,
        "ts": _dt(r.ts),
    }


class DeskNetBody(BaseModel):
    """启动/停止某一网。空则用当前看板。"""

    network: str | None = None


@router.post("/desk/start")
async def start(body: DeskNetBody | None = None, db: Session = Depends(get_db)):
    """启动某一网的自动交易，不影响另一网。"""
    net = (body.network if body else None) or settings.binance_network
    pf = preflight(net)
    if not pf.get("ok"):
        raise HTTPException(409, pf)
    from app.engine import account_target_hit, overlays
    from app.venue import BinanceVenue

    t = get_or_create_trader(db, net)
    eq = float(t.last_equity or 0)
    try:
        snap = BinanceVenue(network=net).snapshot(overlays(db, t))
        eq = working_equity(snap, net)
    except Exception:
        pass
    tgt = equity_target(net)
    if account_target_hit(eq, net):
        raise HTTPException(
            409,
            f"当前 AI 权益 {eq:.2f} 已达目标 {tgt:.0f}，请先在设置里提高目标再启动",
        )
    t.predicting = 0
    t.predicting_since = None
    t.running = 1
    t.stop_reason = None
    t.running_since = utcnow()
    db.commit()
    notify_event("启动交易", t.network)
    asyncio.create_task(run_cycle("start", t.network))
    return {"ok": True, "running": True, "predicting": False, "network": t.network}


@router.post("/desk/stop")
def stop(body: DeskNetBody | None = None, db: Session = Depends(get_db)):
    """停止某一网。另一网若在跑则继续。"""
    net = (body.network if body else None) or settings.binance_network
    t = get_or_create_trader(db, net)
    t.running = 0
    t.running_since = None
    db.commit()
    notify_event("停止交易", t.network)
    return {"ok": True, "running": False, "predicting": is_predicting(t), "network": t.network}


@router.post("/desk/predict")
@router.post("/desk/predict/once")
async def predict_once(db: Session = Depends(get_db)):
    """点一下预测：同一模型同一提示词，过风控，弹窗展示，绝不下单。"""
    net = settings.binance_network
    t = get_or_create_trader(db, net)
    if getattr(t, "predicting", 0):
        t.predicting = 0
        t.predicting_since = None
        db.commit()
    pf = preflight(net)
    if not pf.get("ok"):
        raise HTTPException(409, pf)
    return await run_cycle("manual", net, intent="predict")


@router.post("/desk/predict/stop")
def stop_predict(body: DeskNetBody | None = None, db: Session = Depends(get_db)):
    """关掉旧版常驻预测旗标。"""
    net = (body.network if body else None) or settings.binance_network
    t = get_or_create_trader(db, net)
    t.predicting = 0
    t.predicting_since = None
    db.commit()
    return {"ok": True, "running": bool(t.running), "predicting": False, "network": t.network}


class TelegramTestBody(BaseModel):
    """Telegram 试发。空则用已保存的。"""

    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None


@router.post("/telegram/test")
def api_telegram_test(body: TelegramTestBody | None = None):
    """发一条测试，确认值班铃通。"""
    body = body or TelegramTestBody()
    token = body.telegram_bot_token or settings.telegram_bot_token
    chat = body.telegram_chat_id or settings.telegram_chat_id
    if not token or not chat:
        raise HTTPException(400, "请先填 Bot Token 和 Chat ID")
    r = telegram_send("衡知 测试：值班铃正常。启动/停止/平仓/止损/熔断会推到这里。", token=token, chat=chat)
    if not r.get("ok"):
        raise HTTPException(400, r.get("error") or "发送失败")
    return {"ok": True}


@router.get("/stats")
def api_stats(db: Session = Depends(get_db)):
    """平仓归因数字。"""
    t = get_or_create_trader(db)
    return closed_attribution(db, t.id)


@router.post("/desk/cycle")
async def cycle():
    """立刻跑当前看板这一网。仅当本网已启动交易才会下单，否则只预测。"""
    net = settings.binance_network
    pf = preflight(net)
    if not pf.get("ok"):
        raise HTTPException(409, pf)
    return await run_cycle("manual", net)


@router.post("/desk/flatten")
def api_flatten():
    """一键全平。"""
    try:
        return flatten()
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/desk/backups")
def api_backups():
    """热备份列表。"""
    from app.ops import list_backups, verify_backup

    items = []
    for row in list_backups():
        chk = verify_backup(row["path"])
        items.append({**row, "ok": bool(chk.get("ok"))})
    return {"items": items}


class RestoreBody(BaseModel):
    """按文件名恢复备份。默认写成 .restored，不覆盖正在用的库。"""

    name: str
    replace_live: bool = False


@router.post("/desk/backups/restore")
def api_restore(body: RestoreBody, db: Session = Depends(get_db)):
    """恢复备份。交易运行中拒绝覆盖正式库。"""
    from app.ops import BACKUP_DIR, restore_db

    t = get_or_create_trader(db)
    if body.replace_live and (t.running or is_predicting(t)):
        raise HTTPException(409, "请先停止交易和预测再覆盖正在用的库")
    src = BACKUP_DIR / Path(body.name).name
    if not src.exists():
        raise HTTPException(404, "备份不存在")
    try:
        path = restore_db(src, replace_live=body.replace_live)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "ok": True,
        "path": str(path),
        "replaced": body.replace_live,
        "note": "覆盖正式库后请重启进程" if body.replace_live else "已写到 .restored，确认后再替换正式库并重启",
    }


@router.post("/desk/close")
def api_close(body: CloseBody):
    """手动平一个品种。"""
    try:
        return close_symbol(body.symbol)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/desk/reset")
def reset(body: ResetBody, db: Session = Depends(get_db)):
    """清空本地日记，不重置币安余额。"""
    t = get_or_create_trader(db)
    clear_automation(t)
    t.cycle_count = 0
    t.last_error = None
    t.starting_equity = None
    t.consecutive_llm_fail = 0
    t.peak_equity = None
    t.circuit_reason = None
    t.circuit_at = None
    db.query(Decision).filter(Decision.trader_id == t.id).delete()
    db.query(Fill).filter(Fill.trader_id == t.id).delete()
    db.query(Review).filter(Review.trader_id == t.id).delete()
    db.query(EquitySnap).filter(EquitySnap.trader_id == t.id).delete()
    if body.wipe == "all":
        db.query(Position).filter(Position.trader_id == t.id).delete()
    else:
        db.query(Position).filter(Position.trader_id == t.id, Position.status == "closed").delete()
    db.commit()
    return {"ok": True}


@router.get("/decisions")
def decisions(limit: int = 50, db: Session = Depends(get_db)):
    """决策列表。"""
    t = get_or_create_trader(db)
    rows = (
        db.query(Decision)
        .filter(Decision.trader_id == t.id)
        .order_by(Decision.id.desc())
        .limit(limit)
        .all()
    )
    from app.ops import is_junk_decision

    return [_dec_out(d) for d in rows if not is_junk_decision(d.raw_response, d.thought)]


@router.get("/decisions/{did}")
def decision_one(did: int, db: Session = Depends(get_db)):
    """一条决策的完整提示词，给详情弹窗。"""
    t = get_or_create_trader(db)
    d = db.query(Decision).filter(Decision.id == did, Decision.trader_id == t.id).first()
    if not d:
        raise HTTPException(404, "没有这条决策")
    return _dec_out(d, full=True)


@router.get("/positions")
def positions(status: str = "open", db: Session = Depends(get_db)):
    """本地仓位覆盖。"""
    t = get_or_create_trader(db)
    q = db.query(Position).filter(Position.trader_id == t.id)
    if status != "all":
        q = q.filter(Position.status == status)
    rows = q.order_by(Position.id.desc()).all()
    return [
        {
            "id": p.id,
            "symbol": p.symbol,
            "side": p.side,
            "qty": p.qty,
            "entry_price": p.entry_price,
            "leverage": p.leverage,
            "stop_loss": p.stop_loss,
            "take_profit": p.take_profit,
            "thesis": p.thesis,
            "bear_case": p.bear_case,
            "status": p.status,
            "exit_reason": p.exit_reason,
            "realized_pnl": p.realized_pnl,
            "grade_wait": True,
        }
        for p in rows
    ]


@router.get("/events")
def api_events(limit: int = 40, db: Session = Depends(get_db)):
    """运行事件：熔断、备份、下单、值班。"""
    t = get_or_create_trader(db)
    rows = (
        db.query(AppEvent)
        .filter((AppEvent.trader_id == t.id) | (AppEvent.trader_id.is_(None)))
        .order_by(AppEvent.id.desc())
        .limit(min(max(int(limit), 1), 200))
        .all()
    )
    return [
        {
            "id": e.id,
            "kind": e.kind,
            "title": e.title,
            "detail": e.detail,
            "symbol": e.symbol,
            "order_id": e.order_id,
            "ts": _dt(e.ts),
        }
        for e in rows
    ]


@router.get("/fills")
def fills(limit: int = 100, db: Session = Depends(get_db)):
    """成交。"""
    t = get_or_create_trader(db)
    rows = db.query(Fill).filter(Fill.trader_id == t.id).order_by(Fill.id.desc()).limit(limit).all()
    return [_fill_out(f) for f in rows]


@router.get("/reviews")
def reviews(kind: str | None = None, db: Session = Depends(get_db)):
    """复盘。"""
    t = get_or_create_trader(db)
    q = db.query(Review).filter(Review.trader_id == t.id)
    if kind:
        q = q.filter(Review.kind == kind)
    return [_rev_out(r) for r in q.order_by(Review.id.desc()).limit(50)]


@router.post("/reviews/session")
def api_session(db: Session = Depends(get_db)):
    """会话复盘。"""
    t = get_or_create_trader(db)
    closed = (
        db.query(Position)
        .filter(Position.trader_id == t.id, Position.status == "closed")
        .order_by(Position.closed_at.desc())
        .limit(20)
        .all()
    )
    snaps = db.query(EquitySnap).filter(EquitySnap.trader_id == t.id).order_by(EquitySnap.ts.asc()).all()
    start = snaps[0].equity if snaps else (t.starting_equity or 0)
    end = snaps[-1].equity if snaps else (t.last_equity or 0)
    peak = start
    mdd = 0.0
    for s in snaps:
        peak = max(peak, s.equity)
        if peak > 0:
            mdd = max(mdd, (peak - s.equity) / peak)
    row = session_review(db, t.id, closed, start, end, mdd)
    return _rev_out(row)


@router.get("/market")
def market():
    """总览启用品种行情（轻量）。"""
    try:
        return fetch_strip()
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get("/market/{symbol}/chart")
def api_chart(symbol: str, interval: str = "15m", limit: int = 80):
    """单币 K 线 + 因子。"""
    try:
        return fetch_chart(symbol, interval, limit)
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get("/factors")
def api_factors():
    """全市场因子：优先已入库快照，没有再现场算。"""
    rows = latest_factor_rows()
    if len(rows) >= 3:
        return rows
    try:
        return factor_matrix()
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@router.post("/news/refresh")
def api_news_refresh(db: Session = Depends(get_db)):
    """立刻抓新闻。"""
    news_refresh(db)
    return news(db)


@router.get("/news")
def news(db: Session = Depends(get_db)):
    """新闻。"""
    rows = recent_for_api(db)
    return [
        {
            "id": n.id,
            "source": n.source,
            "title": n.title,
            "url": n.url,
            "symbols": json.loads(n.symbols or "[]"),
            "published_at": _dt(n.published_at),
        }
        for n in rows
    ]


@router.get("/memories")
def memories(db: Session = Depends(get_db)):
    """记忆列表。"""
    t = get_or_create_trader(db)
    return [
        {
            "id": m.id,
            "kind": m.kind,
            "symbol": m.symbol,
            "content": m.content,
            "pin": m.pin,
            "source": m.source,
        }
        for m in list_all(db, t.id)
    ]


@router.post("/memories/{mem_id}/pin")
def pin_mem(mem_id: int, body: PinBody, db: Session = Depends(get_db)):
    """钉选。"""
    t = get_or_create_trader(db)
    row = set_pin(db, t.id, mem_id, body.pin)
    if not row:
        raise HTTPException(404, "not found")
    db.commit()
    return {"ok": True, "pin": row.pin}


@router.delete("/memories/{mem_id}")
def del_mem(mem_id: int, db: Session = Depends(get_db)):
    """删除记忆。"""
    t = get_or_create_trader(db)
    if not delete_one(db, t.id, mem_id):
        raise HTTPException(404, "not found")
    db.commit()
    return {"ok": True}


@router.get("/sources")
def api_sources(group: str | None = None):
    """数据源目录，可按 news/factor/aux 过滤。"""
    rows = load_catalog()
    if group:
        rows = [s for s in rows if (s.get("group") or "news") == group]
    return rows


@router.post("/sources/toggle")
def api_source_toggle(body: SourceToggle):
    """开关某个源。"""
    return set_enabled(body.id, body.enabled)


@router.post("/sources/add")
def api_source_add(body: SourceAdd):
    """追加源。"""
    return add_source(body.name, body.url, body.kind, body.group)


@router.post("/sources/probe")
def api_source_probe():
    """探活全部源。"""
    return probe_all()


@router.post("/sources/audit")
def api_source_audit():
    """探活 + AI 巡检：关掉死源、必要时补源。"""
    return ai_maintain()


@router.get("/aux")
def api_aux():
    """辅助决策数据快照（情绪、多空、主动买卖、市值占比）。"""
    try:
        return aux_snapshot(enabled_only=True)
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc
