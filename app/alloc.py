"""AI 资金袖套：账户可能有 2000，只允许模型用其中 500 做保证金。"""

from __future__ import annotations

from app.config import settings


def network_name(raw: str | None = None) -> str:
    """归一成 testnet / mainnet。"""
    net = (raw or settings.binance_network or "testnet").strip().lower()
    return "mainnet" if net == "mainnet" else "testnet"


def alloc_usdt(network: str | None = None) -> float:
    """分配给该网 AI 的保证金上限。0 表示不限制，用账户全部权益。"""
    net = network_name(network)
    if net == "mainnet":
        return max(0.0, float(settings.mainnet_alloc_usdt or 0))
    return max(0.0, float(settings.testnet_alloc_usdt or 0))


def equity_target(network: str | None = None) -> float:
    """该网权益目标。未填则回退旧的总开关。"""
    net = network_name(network)
    if net == "mainnet":
        v = float(settings.mainnet_equity_target or 0)
    else:
        v = float(settings.testnet_equity_target or 0)
    if v > 0:
        return v
    return max(0.0, float(settings.equity_target or 0))


def used_margin(snap) -> float:
    """当前仓占用的保证金。"""
    return sum(float(getattr(p, "margin", 0) or 0) for p in (getattr(snap, "positions", None) or []))


def working_equity(snap, network: str | None = None, alloc: float | None = None) -> float:
    """模型下单用的权益：有分配则用分配额（加该套仓浮盈），不超过账户。"""
    eq = float(getattr(snap, "equity", 0) or 0)
    cap = float(alloc) if alloc is not None else alloc_usdt(network)
    if cap <= 0:
        return eq
    used = used_margin(snap)
    upnl = float(getattr(snap, "unrealized", 0) or 0)
    sleeve = max(cap - used, 0.0) + used + upnl
    return max(0.0, min(eq, sleeve))


def budget_left(snap, network: str | None = None, alloc: float | None = None) -> float:
    """还能再开多少保证金。"""
    cap = float(alloc) if alloc is not None else alloc_usdt(network)
    used = used_margin(snap)
    cash = float(getattr(snap, "cash", 0) or 0)
    if cap <= 0:
        return max(0.0, cash)
    return max(0.0, min(cash, cap - used))
