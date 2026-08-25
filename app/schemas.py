"""Pydantic 模型：LLM 动作、账户快照、风控裁定。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field


class Action(BaseModel):
    """模型输出的单条动作。"""

    type: Literal["hold", "open", "close", "update_exits"]
    symbol: str = ""
    side: str | None = None
    leverage: int | None = None
    size_pct: float | None = None
    confidence: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    invalidation: str | None = None
    thesis: str | None = None
    bear_case: str | None = None


class SymbolBook(BaseModel):
    """单个品种本轮结论。"""

    symbol: str
    stance: Literal["skip", "hold", "open_long", "open_short", "close"] = "skip"
    why: str = ""
    trigger: str = ""
    invalidation: str = ""


class ModelOutput(BaseModel):
    """一轮 JSON 根对象。"""

    thought: str = ""
    book: list[SymbolBook] = Field(default_factory=list)
    actions: list[Action] = Field(default_factory=list)
    memory_ops: list[dict[str, Any]] = Field(default_factory=list)
    universe_ops: list[dict[str, Any]] = Field(default_factory=list)
    probe: list[str] = Field(default_factory=list)


class Bar(BaseModel):
    """一根 K 线。"""

    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    open_time: int = 0


class IndicatorSet(BaseModel):
    """单周期指标。核心 + Hyper-Alpha-Arena 可复用的 K 线因子。"""

    ema20: float | None = None
    ema50: float | None = None
    rsi: float | None = None
    macd_hist: float | None = None
    atr: float | None = None
    rsi7: float | None = None
    sma20: float | None = None
    roc10: float | None = None
    stoch_k: float | None = None
    macd_signal: float | None = None
    boll_width: float | None = None
    boll_pctb: float | None = None
    obv: float | None = None
    vol_ratio: float | None = None
    vwap_dev: float | None = None
    bar: Bar | None = None


class SymbolMarket(BaseModel):
    """一个品种的行情包。"""

    symbol: str
    mark: float
    index: float | None = None
    funding: float | None = None
    next_funding: int | None = None
    oi: float | None = None
    long_short: float | None = None
    by_interval: dict[str, IndicatorSet] = Field(default_factory=dict)
    closes_15m: list[float] = Field(default_factory=list)


class PositionView(BaseModel):
    """风控看到的仓位。"""

    symbol: str
    side: str
    qty: float
    entry: float
    leverage: int
    margin: float
    upnl: float
    mark: float
    stop_loss: float | None = None
    take_profit: float | None = None
    thesis: str | None = None
    bear_case: str | None = None
    invalidation: str | None = None
    opened_cycle_ago: int = 0
    liq_price: float | None = None
    liq_dist_pct: float | None = None
    protect: str | None = None


class AccountSnapshot(BaseModel):
    """账户快照，数字来自币安。"""

    cash: float
    equity: float
    unrealized: float
    positions: list[PositionView] = Field(default_factory=list)
    safe_mode: bool = False
    cycle: int = 0
    circuit: bool = False
    circuit_reason: str | None = None


class Verdict(BaseModel):
    """风控结果。"""

    status: Literal["allow", "reject", "amend"]
    action: Action
    reason: str = ""


@dataclass
class OpenOrder:
    """发往交易所的开仓意图。"""

    symbol: str
    side: str
    qty: float
    leverage: int
    stop_loss: float | None
    take_profit: float | None
    thesis: str | None = None
    bear_case: str | None = None
    invalidation: str | None = None
    confidence: float | None = None
    decision_id: int | None = None


@dataclass
class FillEvent:
    """一次成交或一次平仓发现。"""

    symbol: str
    side: str
    action: str
    qty: float
    price: float
    fee: float = 0.0
    reason: str = ""
    order_id: str = ""
    extra: dict = field(default_factory=dict)
