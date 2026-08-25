"""币安账户身份：换 Key 后重新起算权益和熔断，不把上一户的数算进来。"""

from __future__ import annotations

import hashlib
import logging

from sqlalchemy.orm import Session

from app.config import settings
from app.models import EquitySnap, Position, Trader, utcnow

log = logging.getLogger(__name__)


def venue_fingerprint(network: str | None = None, api_key: str | None = None) -> str:
    """网络 + Key 的短指纹，不存密钥本身。"""
    net = (network or settings.binance_network or "testnet").strip().lower()
    if net == "mainnet":
        key = (api_key if api_key is not None else settings.binance_mainnet_api_key) or ""
    else:
        key = (api_key if api_key is not None else settings.binance_testnet_api_key) or ""
    key = key.strip()
    if not key:
        return ""
    return hashlib.sha256(f"{net}:{key}".encode()).hexdigest()[:16]


def looks_like_other_account(trader: Trader, live_equity: float | None) -> bool:
    """库里的开跑/峰值对不上当前权益：多半换过户，不是慢慢亏下来。"""
    live = float(live_equity or 0)
    if live <= 0:
        return False
    old = max(float(trader.starting_equity or 0), float(trader.peak_equity or 0))
    if old < live * 2.5:
        return False
    drop = (old - live) / old
    return drop >= 0.5 or bool(trader.circuit_reason)


def reset_account_session(db: Session, trader: Trader, live_equity: float | None = None) -> None:
    """按当前币安账户重新起算。旧日记保留，不计入本户统计。"""
    live = float(live_equity) if live_equity and live_equity > 0 else None
    trader.starting_equity = live
    trader.peak_equity = live
    if live is not None:
        trader.last_equity = live
    trader.circuit_reason = None
    trader.circuit_at = None
    trader.stop_reason = None
    trader.account_since = utcnow()
    db.query(EquitySnap).filter(EquitySnap.trader_id == trader.id).delete()
    now = utcnow()
    for p in db.query(Position).filter(Position.trader_id == trader.id, Position.status == "open"):
        p.status = "closed"
        p.closed_at = now
        p.exit_reason = "account_switch"
        p.exit_price = p.entry_price
        p.realized_pnl = 0.0
    log.info("account session reset network=%s equity=%s", trader.network, live)


def sync_venue_account(
    db: Session,
    trader: Trader,
    *,
    live_equity: float | None = None,
    notify: bool = True,
) -> bool:
    """Key 变了，或库里还是上一户的权益，就重起算。变了返回 True。"""
    fp = venue_fingerprint(trader.network)
    if not fp:
        return False
    prev = (getattr(trader, "venue_fp", None) or "").strip()
    changed = False
    if prev and prev != fp:
        reset_account_session(db, trader, live_equity)
        changed = True
    elif not prev and looks_like_other_account(trader, live_equity):
        reset_account_session(db, trader, live_equity)
        changed = True
    trader.venue_fp = fp
    if changed and notify:
        try:
            from app.notify import event

            event("账户已更换", "已按当前币安账户重新起算权益、回撤和熔断。上一户的日记还在，不计入本户统计。")
        except Exception:
            pass
    return changed
