"""平仓归因：胜率、平均 R、手续费、按币/出场。数字由代码算。"""

from __future__ import annotations

from collections import defaultdict

from datetime import datetime

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models import Position, Trader


def _r_multiple(p: Position) -> float | None:
    """相对计划止损距离的盈亏倍数。平仓价缺失时不算。"""
    if not p.stop_loss or not p.qty:
        return None
    if p.status == "closed" and (p.exit_price is None or p.exit_price <= 0):
        return None
    r = abs(p.entry_price - p.stop_loss) * p.qty
    if r <= 0:
        return None
    return p.realized_pnl / r


def attribution(closed: list[Position]) -> dict:
    """已平仓列表 → 看板数字。"""
    n = len(closed)
    wins = [p for p in closed if (p.realized_pnl or 0) > 0]
    pnl = sum(p.realized_pnl or 0 for p in closed)
    fees = sum(p.fees or 0 for p in closed)
    rs = [x for x in (_r_multiple(p) for p in closed) if x is not None]
    by_symbol: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0, "wins": 0, "fees": 0.0})
    by_exit: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for p in closed:
        s = by_symbol[p.symbol]
        s["n"] += 1
        s["pnl"] += p.realized_pnl or 0
        s["fees"] += p.fees or 0
        if (p.realized_pnl or 0) > 0:
            s["wins"] += 1
        k = p.exit_reason or "?"
        by_exit[k]["n"] += 1
        by_exit[k]["pnl"] += p.realized_pnl or 0
    return {
        "n": n,
        "wins": len(wins),
        "win_rate": (len(wins) / n) if n else None,
        "pnl": pnl,
        "fees": fees,
        "avg_r": (sum(rs) / len(rs)) if rs else None,
        "by_symbol": [
            {
                "symbol": k,
                "n": v["n"],
                "pnl": v["pnl"],
                "wins": v["wins"],
                "win_rate": (v["wins"] / v["n"]) if v["n"] else None,
                "fees": v["fees"],
            }
            for k, v in sorted(by_symbol.items(), key=lambda kv: kv[1]["pnl"])
        ],
        "by_exit": [
            {"reason": k, "n": v["n"], "pnl": v["pnl"]}
            for k, v in sorted(by_exit.items(), key=lambda kv: -kv[1]["n"])
        ],
    }


def closed_attribution(db: Session, trader_id: int, limit: int = 200, since: datetime | None = None) -> dict:
    """库里已平仓。换户之后只统计本户。"""
    if since is None:
        t = db.query(Trader).filter(Trader.id == trader_id).first()
        since = getattr(t, "account_since", None) if t else None
    q = db.query(Position).filter(
        Position.trader_id == trader_id,
        Position.status == "closed",
        or_(Position.exit_reason.is_(None), Position.exit_reason != "account_switch"),
    )
    if since is not None:
        q = q.filter(Position.closed_at >= since)
    rows = q.order_by(Position.closed_at.desc()).limit(limit).all()
    return attribution(rows)
