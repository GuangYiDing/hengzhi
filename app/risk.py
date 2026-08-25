"""代码风控。方向和开平归模型；仓位、杠杆按本金与止损来。"""

from __future__ import annotations

from app.config import settings
from app.schemas import AccountSnapshot, Action, PositionView, Verdict
from app.universe import active_symbols

MIN_SIZE_PCT = 0.2
MIN_NOTIONAL = 5.0


def _macro_blackout() -> tuple[bool, str]:
    """FOMC/非农/CPI 前后提示。开仓是否拒由调用方决定。"""
    try:
        from app.calendar import nearby_macro

        return nearby_macro()
    except Exception:
        return False, ""


def _pos(snap: AccountSnapshot, symbol: str) -> PositionView | None:
    """按品种找仓。"""
    for p in snap.positions:
        if p.symbol == symbol:
            return p
    return None


def _cfg(limits: dict | None) -> dict:
    """合并默认限额与本轮传入值。"""
    out = {
        "risk_pct": settings.risk_pct,
        "max_leverage": settings.max_leverage,
        "max_positions": settings.max_positions,
        "max_margin_pct": settings.max_margin_pct,
        "max_total_margin_pct": settings.max_total_margin_pct,
        "max_total_risk_pct": settings.max_total_risk_pct,
        "alloc_usdt": 0.0,
        "used_margin": 0.0,
    }
    if limits:
        out.update(limits)
    return out


def stop_pct(mark: float, sl: float | None) -> float:
    """止损距离占标记价。"""
    if not sl or mark <= 0:
        return 0.0
    return abs(mark - sl) / mark


def position_risk_usdt(p: PositionView) -> float:
    """该仓打到计划止损会亏多少。无止损则按全部保证金。"""
    if p.stop_loss and p.entry > 0 and p.qty:
        return abs(p.entry - p.stop_loss) * p.qty
    return max(float(p.margin or 0), 0.0)


def cap_leverage(sl_pct: float, asked: int, max_leverage: int, mmr: float | None = None) -> int:
    """杠杆封顶：模型意向、硬顶、以及强平须远于止损。"""
    asked = max(1, int(asked or 1))
    hard = max(1, int(max_leverage or 1))
    if sl_pct <= 0:
        return 1
    maint = settings.maintenance_ratio if mmr is None else mmr
    # 清算约在 1/lev - 维持保证金。止损至少在清算的 1/1.6 处。
    raw = 1.0 / (1.6 * sl_pct + max(float(maint or 0), 0.004))
    cap = max(1, min(hard, int(raw)))
    return max(1, min(asked, cap))


def min_stop_pct() -> float:
    """盖不住来回手续费的止损视为无效。"""
    round_trip = 2.0 * settings.taker_fee
    return max(round_trip * settings.min_stop_to_fee, 0.002)


def evaluate(
    snap: AccountSnapshot,
    action: Action,
    limits: dict | None = None,
    mark: float | None = None,
    atr: float | None = None,
) -> Verdict:
    """裁定一条动作。能改仓位就 amend，不改模型的方向和止损价。"""
    cfg = _cfg(limits)
    a = action.model_copy(deep=True)
    a.symbol = (a.symbol or "").upper()

    if a.type == "hold":
        return Verdict(status="reject", action=a, reason="R16 hold 不执行")
    if a.type not in {"open", "close", "update_exits"}:
        return Verdict(status="reject", action=a, reason="R2 非法 type")
    allowed = set(active_symbols())
    if a.type == "open" and a.symbol not in allowed:
        return Verdict(status="reject", action=a, reason="R1 不在交易品种")
    if a.type in {"close", "update_exits"} and a.symbol not in allowed and _pos(snap, a.symbol) is None:
        return Verdict(status="reject", action=a, reason="R1 不在交易品种")

    pos = _pos(snap, a.symbol)

    if a.type in {"close", "update_exits"} and pos is None:
        return Verdict(status="reject", action=a, reason="R4 无仓")

    if a.type == "close":
        return Verdict(status="allow", action=a, reason="close")

    if a.type == "update_exits":
        if a.stop_loss is None and a.take_profit is None:
            return Verdict(status="reject", action=a, reason="R4 未给新止盈止损")
        return Verdict(status="allow", action=a, reason="update_exits")

    if snap.circuit:
        return Verdict(status="reject", action=a, reason=f"R24 熔断中暂停开仓（{snap.circuit_reason or '回撤或当日亏损'}）")

    if a.side not in {"long", "short"}:
        return Verdict(status="reject", action=a, reason="R5 side 必须 long/short")
    if a.size_pct is None or a.size_pct <= 0 or a.size_pct > 100:
        return Verdict(status="reject", action=a, reason="R15 size_pct 非法")
    if a.stop_loss is not None and a.stop_loss <= 0:
        a.stop_loss = None
    if a.take_profit is not None and a.take_profit <= 0:
        a.take_profit = None

    if mark is None or mark <= 0:
        return Verdict(status="reject", action=a, reason="无标记价")

    sl = a.stop_loss if a.stop_loss is not None else (pos.stop_loss if pos else None)
    if sl is None:
        return Verdict(status="reject", action=a, reason="R17 开仓必须带价格止损，用来按本金算风险")
    a.stop_loss = sl

    if a.side == "long" and sl >= mark:
        return Verdict(status="reject", action=a, reason="R13 止损方向错误")
    if a.side == "short" and sl <= mark:
        return Verdict(status="reject", action=a, reason="R13 止损方向错误")

    sl_p = stop_pct(mark, sl)
    if sl_p < min_stop_pct() - 1e-12:
        return Verdict(status="reject", action=a, reason="R18 止损过近，盖不住手续费")

    reasons: list[str] = []
    asked_lev = int(a.leverage or 1)
    if asked_lev < 1:
        asked_lev = 1
        reasons.append("杠杆过小，改为 1")
    lev = cap_leverage(sl_p, asked_lev, int(cfg["max_leverage"]))
    if lev != asked_lev:
        reasons.append(f"杠杆 {asked_lev}x→{lev}x（止损宽度 {sl_p:.2%}）")
    a.leverage = lev

    if a.take_profit is None:
        return Verdict(status="reject", action=a, reason="R19 开仓必须带价格止盈，用来见好就收")
    bad_tp = (a.side == "long" and a.take_profit <= mark) or (
        a.side == "short" and a.take_profit >= mark
    )
    if bad_tp:
        return Verdict(status="reject", action=a, reason="R14 止盈方向错误")

    new_symbol = pos is None
    if new_symbol and len(snap.positions) >= int(cfg["max_positions"]):
        return Verdict(status="reject", action=a, reason=f"R6 已有 {len(snap.positions)} 个仓，不再新开")

    equity = float(snap.equity or 0)
    alloc = float(cfg.get("alloc_usdt") or 0)
    used = float(cfg.get("used_margin") or 0)
    base = alloc if alloc > 0 else equity
    if alloc > 0:
        base = min(base, equity)
    if base <= 0:
        return Verdict(status="reject", action=a, reason="R8 可用权益为 0")

    size_pct = float(a.size_pct)
    risk_pct = float(cfg["risk_pct"])
    cap_risk = base * risk_pct
    existing_risk = sum(position_risk_usdt(p) for p in snap.positions)
    room = max(0.0, float(cfg["max_total_risk_pct"]) * base - existing_risk)
    if room <= 1e-9:
        return Verdict(status="reject", action=a, reason="R7 组合风险已满，先平或收再开")
    cap_risk = min(cap_risk, room)

    asked_margin = base * (size_pct / 100.0)
    asked_risk = asked_margin * lev * sl_p
    if asked_risk > cap_risk + 1e-9:
        size_pct = size_pct * (cap_risk / asked_risk)
        reasons.append(f"按本金风险 {risk_pct:.1%} 缩小仓位")

    max_margin = base * float(cfg["max_margin_pct"])
    if alloc > 0:
        max_margin = min(max_margin, max(0.0, alloc - used))
    total_room = max(0.0, float(cfg["max_total_margin_pct"]) * base - used)
    max_margin = min(max_margin, total_room)
    margin = base * (size_pct / 100.0)
    if margin > max_margin + 1e-9:
        if max_margin <= 1e-9:
            return Verdict(status="reject", action=a, reason="R8 保证金额度已用完")
        size_pct = max_margin / base * 100.0
        reasons.append("保证金触及上限，缩小仓位")
        margin = max_margin

    if size_pct < MIN_SIZE_PCT or margin * lev < MIN_NOTIONAL:
        return Verdict(status="reject", action=a, reason="R15 风险预算下数量过小")

    if alloc > 0 and used + margin > alloc + 1e-9:
        return Verdict(status="reject", action=a, reason=f"R8 超过分配给 AI 的资金（已用 {used:.2f} + 本单 {margin:.2f} > {alloc:.2f}）")
    if margin + margin * settings.taker_fee * lev > snap.cash:
        return Verdict(status="reject", action=a, reason="R8 可用余额不足")

    if atr and sl_p * mark < 1.2 * atr:
        reasons.append("止损窄于 1.2 ATR，已按风险预算裁仓")

    a.size_pct = round(size_pct, 4)
    if pos is not None and pos.side == a.side:
        reasons.append("同向加仓")
    elif pos is not None:
        reasons.append("反向将减仓或翻向")

    status = "amend" if reasons else "allow"
    return Verdict(status=status, action=a, reason="; ".join(reasons) or "open")


def sort_actions(actions: list[Action]) -> list[Action]:
    """先平、再改止盈止损、再开。"""
    rank = {"close": 0, "update_exits": 1, "open": 2, "hold": 9}
    return sorted(actions, key=lambda x: rank.get(x.type, 5))


def should_giveback(pos: PositionView, r_mult_peak: float) -> bool:
    """已废弃。回吐平仓走 protect.decide_flatten，evaluate 不调用这里。"""
    if not pos.stop_loss:
        return False
    r = abs(pos.entry - pos.stop_loss) * pos.qty
    if r <= 0:
        return False
    return r_mult_peak >= settings.giveback_r
