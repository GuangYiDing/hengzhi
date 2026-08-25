"""账户熔断与清算距离。"""

from app.circuit import decide, liq_distance, metrics
from app.risk import evaluate
from app.schemas import AccountSnapshot, Action, PositionView


def test_liq_distance():
    assert liq_distance(100, 0) is None
    assert liq_distance(100, 92) == 0.08
    assert liq_distance(None, 90) is None


def test_day_loss_trips():
    tripped, reason = decide(equity=94, peak=100, day_start=100, max_day_loss_pct=0.05, max_drawdown_pct=0.5)
    assert tripped
    assert "当日亏损" in reason


def test_drawdown_trips():
    tripped, reason = decide(equity=87, peak=100, day_start=87, max_day_loss_pct=0.5, max_drawdown_pct=0.12)
    assert tripped
    assert "回撤" in reason


def test_inside_limits_off():
    tripped, reason = decide(equity=98, peak=100, day_start=100, max_day_loss_pct=0.05, max_drawdown_pct=0.12)
    assert not tripped
    assert reason == ""


def test_metrics_day_pnl():
    m = metrics(95, 100, 100)
    assert m["day_pnl"] == -5
    assert abs(m["day_loss_pct"] - 0.05) < 1e-9
    assert abs(m["drawdown"] - 0.05) < 1e-9


def test_circuit_blocks_open():
    snap = AccountSnapshot(cash=8000, equity=10000, unrealized=0, positions=[], circuit=True, circuit_reason="当日亏损")
    v = evaluate(
        snap,
        Action(type="open", symbol="BTCUSDT", side="long", size_pct=5, thesis="t", bear_case="b", stop_loss=97),
        mark=100,
    )
    assert v.status == "reject"
    assert "R24" in v.reason


def test_r24_allows_close():
    pos = PositionView(symbol="BTCUSDT", side="long", qty=1, entry=100, leverage=5, margin=20, upnl=0, mark=100, opened_cycle_ago=3)
    snap = AccountSnapshot(cash=8000, equity=10000, unrealized=0, positions=[pos], circuit=True)
    v = evaluate(snap, Action(type="close", symbol="BTCUSDT"), mark=101)
    assert v.status == "allow"
