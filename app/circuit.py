"""账户熔断：当日亏损、峰值回撤。只拦开仓，模型改不了。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.config import settings
from app.models import EquitySnap, Trader, utcnow


def utc_day_start(now: datetime | None = None) -> datetime:
    """当天 UTC 0 点。"""
    now = now or utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def day_anchor_equity(db: Session, trader: Trader, now: datetime | None = None) -> float | None:
    """当日盈亏对照：UTC 0 点前最后一根权益，没有则用开跑权益。"""
    start = utc_day_start(now)
    prev = (
        db.query(EquitySnap)
        .filter(EquitySnap.trader_id == trader.id, EquitySnap.ts < start)
        .order_by(EquitySnap.ts.desc())
        .first()
    )
    if prev and prev.equity:
        return float(prev.equity)
    if trader.starting_equity:
        return float(trader.starting_equity)
    return None


def liq_distance(mark: float | None, liq: float | None) -> float | None:
    """标记价离清算价的比例。清算价为 0 表示交易所没给。"""
    if mark is None or liq is None or mark <= 0 or liq <= 0:
        return None
    return abs(mark - liq) / mark


def metrics(equity: float, peak: float | None, day_start: float | None) -> dict:
    """回撤与当日亏损。"""
    dd = 0.0
    if peak and peak > 0:
        dd = max(0.0, (peak - equity) / peak)
    day_pnl = None
    day_loss_pct = 0.0
    if day_start is not None:
        day_pnl = equity - day_start
        if day_start > 0 and day_pnl < 0:
            day_loss_pct = (-day_pnl) / day_start
    return {"drawdown": dd, "day_pnl": day_pnl, "day_loss_pct": day_loss_pct, "peak": peak, "day_start": day_start}


def decide(
    equity: float,
    peak: float | None,
    day_start: float | None,
    max_day_loss_pct: float | None = None,
    max_drawdown_pct: float | None = None,
) -> tuple[bool, str]:
    """是否触发熔断，以及原因。"""
    day_lim = settings.max_day_loss_pct if max_day_loss_pct is None else max_day_loss_pct
    dd_lim = settings.max_drawdown_pct if max_drawdown_pct is None else max_drawdown_pct
    m = metrics(equity, peak, day_start)
    reasons = []
    if m["day_loss_pct"] >= day_lim - 1e-12:
        reasons.append(f"当日亏损 {m['day_loss_pct']:.1%} ≥ {day_lim:.0%}")
    if m["drawdown"] >= dd_lim - 1e-12:
        reasons.append(f"回撤 {m['drawdown']:.1%} ≥ {dd_lim:.0%}")
    return bool(reasons), "；".join(reasons)


def apply_circuit(db: Session, trader: Trader, equity: float, *, notify_change: bool = False) -> dict:
    """更新峰值、写入熔断原因。数字恢复则自动解除。"""
    from app.alloc import alloc_usdt

    cap = alloc_usdt(trader.network)
    # 设了 AI 额度后，峰值/开跑权益若还是账户全额，会立刻误报回撤。
    if cap > 0:
        if trader.starting_equity and trader.starting_equity > cap * 1.01:
            trader.starting_equity = cap
        if trader.peak_equity and trader.peak_equity > cap * 1.01:
            trader.peak_equity = max(float(equity or 0), cap)
    if equity and (trader.peak_equity is None or equity > trader.peak_equity):
        trader.peak_equity = equity
    if trader.peak_equity is None and trader.starting_equity:
        trader.peak_equity = trader.starting_equity
    day_start = day_anchor_equity(db, trader)
    if cap > 0 and day_start and day_start > cap * 1.01:
        day_start = cap
    tripped, reason = decide(equity, trader.peak_equity, day_start)
    prev = trader.circuit_reason or ""
    newly = False
    cleared = False
    if tripped:
        newly = prev != reason
        trader.circuit_reason = reason
        if newly or not trader.circuit_at:
            trader.circuit_at = utcnow()
        if newly and notify_change:
            from app.notify import event

            event("熔断提示", reason + "。暂停新开仓；已有仓位可平或改止盈止损。")
    else:
        if prev:
            cleared = True
            trader.circuit_reason = None
            trader.circuit_at = None
            if notify_change:
                from app.notify import event

                event("熔断解除", "当日亏损与回撤已回到阈值内，允许新开仓。")
    m = metrics(equity, trader.peak_equity, day_start)
    return {
        "tripped": tripped,
        "reason": reason or None,
        "newly": newly,
        "cleared": cleared,
        **m,
    }
