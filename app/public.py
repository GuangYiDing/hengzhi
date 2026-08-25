"""游客看板：只用库里的权益和仓位，不打币安、不带密钥和完整提示词。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.book import book_from_decision as _book_out
from app.circuit import day_anchor_equity, metrics
from app.config import settings
from app.engine import busy, get_or_create_trader, is_predicting
from app.models import Decision, EquitySnap, FactorSnap, Fill, Position, Review, Trader, utcnow
from app.runtime import next_cycle_at
from app.stats import closed_attribution


def build_public_board(db: Session) -> dict:
    """公开展示用的只读快照。"""
    rows = db.query(Trader).all()
    live = [t for t in rows if t.running]
    pred = [t for t in rows if is_predicting(t) and not t.running]
    trader = next((t for t in live if t.network == "mainnet"), None)
    if trader is None and live:
        trader = live[0]
    if trader is None:
        trader = next((t for t in pred if t.network == "mainnet"), None) or (pred[0] if pred else None)
    if trader is None:
        trader = get_or_create_trader(db)
    equity = float(trader.last_equity or 0)
    day_start = day_anchor_equity(db, trader)
    m = metrics(equity, trader.peak_equity, day_start)
    ret = None
    if trader.starting_equity:
        ret = (equity - trader.starting_equity) / trader.starting_equity
    opens = (
        db.query(Position)
        .filter(Position.trader_id == trader.id, Position.status == "open")
        .order_by(Position.id.desc())
        .all()
    )
    from app.ops import is_junk_decision

    latest = None
    for row in (
        db.query(Decision)
        .filter(Decision.trader_id == trader.id)
        .order_by(Decision.id.desc())
        .limit(12)
        .all()
    ):
        if not is_junk_decision(row.raw_response, row.thought):
            latest = row
            break
    fills = (
        db.query(Fill)
        .filter(Fill.trader_id == trader.id)
        .order_by(Fill.id.desc())
        .limit(20)
        .all()
    )
    reviews = (
        db.query(Review)
        .filter(Review.trader_id == trader.id)
        .order_by(Review.id.desc())
        .limit(12)
        .all()
    )
    decisions = [
        d
        for d in (
            db.query(Decision)
            .filter(Decision.trader_id == trader.id)
            .order_by(Decision.id.desc())
            .limit(24)
            .all()
        )
        if not is_junk_decision(d.raw_response, d.thought)
    ][:20]
    curve = (
        db.query(EquitySnap)
        .filter(EquitySnap.trader_id == trader.id)
        .order_by(EquitySnap.ts.desc())
        .limit(240)
        .all()
    )
    curve = list(reversed(curve))
    return {
        "trader": {
            "model": trader.model,
            "network": trader.network,
            "running": bool(trader.running),
            "predicting": is_predicting(trader),
            "cycle_count": trader.cycle_count,
            "last_cycle_at": _dt(trader.last_cycle_at),
            "cycle_minutes": settings.live_cycle_minutes(),
            "prompt_version": trader.prompt_version,
            "circuit": bool(trader.circuit_reason),
            "circuit_reason": trader.circuit_reason,
            "safe_mode": trader.consecutive_llm_fail >= 3,
            "running_since": _dt(getattr(trader, "running_since", None)),
            "next_cycle_at": _dt(next_cycle_at(trader)),
        },
        "account": {
            "equity": equity,
            "unrealized": float(trader.last_unrealized or 0),
            "cash": float(trader.last_cash or 0),
            "starting_equity": trader.starting_equity,
            "day_pnl": m.get("day_pnl"),
            "return_pct": ret,
            "drawdown": m.get("drawdown"),
            "peak_equity": trader.peak_equity,
        },
        "positions": [_pos_out(db, p) for p in opens],
        "stats": closed_attribution(db, trader.id),
        "equity_curve": [
            {"t": _dt(s.ts), "equity": s.equity, "btc_mark": s.btc_mark} for s in curve[-400:]
        ],
        "latest_decision": _dec_public(latest) if latest else None,
        "decisions": [_dec_public(d) for d in decisions],
        "recent_fills": [_fill_out(f) for f in fills],
        "recent_reviews": [_rev_out(r) for r in reviews],
        "busy": busy(),
        "asof": _dt(utcnow()),
    }


def _pos_out(db: Session, p: Position) -> dict:
    """持仓：用最近因子标记价估浮盈，不请求交易所。"""
    fs = (
        db.query(FactorSnap)
        .filter(FactorSnap.trader_id == p.trader_id, FactorSnap.symbol == p.symbol)
        .order_by(FactorSnap.id.desc())
        .first()
    )
    mark = float(fs.mark) if fs and fs.mark else float(p.entry_price or 0)
    sign = 1 if p.side == "long" else -1
    upnl = (mark - float(p.entry_price or 0)) * float(p.qty or 0) * sign
    return {
        "symbol": p.symbol,
        "side": p.side,
        "qty": p.qty,
        "entry": p.entry_price,
        "mark": mark,
        "leverage": p.leverage,
        "upnl": upnl,
        "stop_loss": p.stop_loss,
        "take_profit": p.take_profit,
        "thesis": p.thesis,
        "sl_order_id": p.sl_order_id or "",
        "tp_order_id": p.tp_order_id or "",
    }


def _dec_public(d: Decision) -> dict:
    """决策对游客不带完整提示词和模型原文。"""
    import json

    return {
        "id": d.id,
        "cycle": d.cycle,
        "kind": getattr(d, "kind", None) or "trade",
        "thought": d.thought,
        "actions": json.loads(d.actions_json or "[]"),
        "accepted": json.loads(d.accepted_json or "[]"),
        "rejected": json.loads(d.rejected_json or "[]"),
        "latency_ms": d.latency_ms,
        "ts": _dt(d.ts),
        "book": _book_out(d),
    }


def _fill_out(f: Fill) -> dict:
    """成交。"""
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
        "ts": _dt(f.ts),
    }


def _rev_out(r: Review) -> dict:
    """复盘。"""
    return {
        "id": r.id,
        "kind": r.kind,
        "title": r.title,
        "body": r.body,
        "grade": r.grade,
        "ts": _dt(r.ts),
    }


def _dt(v):
    """datetime 转 iso。"""
    if v is None:
        return None
    if getattr(v, "tzinfo", None) is None:
        from datetime import timezone

        v = v.replace(tzinfo=timezone.utc)
    return v.isoformat()
