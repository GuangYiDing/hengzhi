"""平仓归因数字。"""

from app.models import Position
from app.stats import attribution


def _p(**kw):
    """最小平仓行。"""
    base = dict(
        trader_id=1,
        symbol="BTCUSDT",
        side="long",
        qty=1,
        entry_price=100,
        leverage=5,
        stop_loss=97,
        exit_price=103,
        realized_pnl=3,
        fees=0.08,
        status="closed",
        exit_reason="take_profit",
    )
    base.update(kw)
    return Position(**base)


def test_win_rate_and_r():
    rows = [
        _p(realized_pnl=3, fees=0.1, exit_reason="take_profit"),
        _p(symbol="ETHUSDT", realized_pnl=-1.5, fees=0.1, exit_reason="stop_loss"),
    ]
    s = attribution(rows)
    assert s["n"] == 2
    assert s["wins"] == 1
    assert s["win_rate"] == 0.5
    assert abs(s["fees"] - 0.2) < 1e-9
    assert s["avg_r"] is not None
    assert {x["symbol"] for x in s["by_symbol"]} == {"BTCUSDT", "ETHUSDT"}
    reasons = {x["reason"] for x in s["by_exit"]}
    assert reasons == {"take_profit", "stop_loss"}


def test_empty():
    s = attribution([])
    assert s["n"] == 0
    assert s["win_rate"] is None
    assert s["by_symbol"] == []
