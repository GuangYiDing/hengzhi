"""AI 资金袖套：账户更大时只许用分配额。"""

from app.alloc import budget_left, used_margin, working_equity
from app.risk import evaluate
from app.schemas import AccountSnapshot, Action, PositionView


def _snap(equity=2000, cash=1800, positions=None, unrealized=0):
    return AccountSnapshot(
        cash=cash,
        equity=equity,
        unrealized=unrealized,
        positions=positions or [],
    )


def test_working_equity_caps_at_alloc():
    assert working_equity(_snap(), alloc=500) == 500
    assert working_equity(_snap(), alloc=0) == 2000


def test_working_equity_includes_upnl():
    pos = [PositionView(symbol="ETHUSDT", side="long", qty=1, entry=1, leverage=5, margin=200, upnl=-20, mark=1)]
    s = _snap(equity=1980, cash=1600, positions=pos, unrealized=-20)
    assert abs(working_equity(s, alloc=500) - 480) < 1e-9
    assert abs(used_margin(s) - 200) < 1e-9
    assert abs(budget_left(s, alloc=500) - 300) < 1e-9


def test_open_rejected_when_alloc_exhausted():
    pos = [PositionView(symbol="ETHUSDT", side="long", qty=1, entry=1, leverage=5, margin=500, upnl=0, mark=1, stop_loss=0.97)]
    a = Action(type="open", symbol="BTCUSDT", side="short", size_pct=50, leverage=3, stop_loss=103, take_profit=96)
    v = evaluate(
        _snap(positions=pos),
        a,
        mark=100,
        limits={"alloc_usdt": 500, "used_margin": 500},
    )
    assert v.status == "reject"
    assert "R8" in v.reason or "R7" in v.reason or "额度" in v.reason


def test_open_sized_down_inside_alloc():
    pos = [PositionView(symbol="ETHUSDT", side="long", qty=1, entry=1, leverage=5, margin=100, upnl=0, mark=1, stop_loss=0.97)]
    a = Action(type="open", symbol="BTCUSDT", side="short", size_pct=50, leverage=3, stop_loss=103, take_profit=96)
    v = evaluate(
        _snap(positions=pos),
        a,
        mark=100,
        limits={"alloc_usdt": 500, "used_margin": 100},
    )
    assert v.status in {"allow", "amend"}
    margin = 500 * (float(v.action.size_pct) / 100.0)
    assert 100 + margin <= 500 + 1e-6
    assert v.action.size_pct < 50


def test_circuit_rebases_peak_when_alloc_set(monkeypatch):
    from app.config import settings
    from app.circuit import apply_circuit
    from app.db import SessionLocal, ensure_schema
    from app.engine import get_or_create_trader

    ensure_schema()
    monkeypatch.setattr(settings, "testnet_alloc_usdt", 500.0)
    db = SessionLocal()
    try:
        t = get_or_create_trader(db, "testnet")
        t.peak_equity = 2000
        t.starting_equity = 2000
        db.commit()
        out = apply_circuit(db, t, 500.0, notify_change=False)
        assert t.peak_equity == 500
        assert t.starting_equity == 500
        assert not out.get("tripped")
    finally:
        db.close()


def test_two_network_traders():
    from app.db import SessionLocal, ensure_schema
    from app.engine import get_or_create_trader

    ensure_schema()
    db = SessionLocal()
    try:
        a = get_or_create_trader(db, "testnet")
        b = get_or_create_trader(db, "mainnet")
        assert a.id != b.id
        assert a.network == "testnet"
        assert b.network == "mainnet"
    finally:
        db.close()


def test_open_allowed_within_alloc():
    a = Action(type="open", symbol="BTCUSDT", side="long", size_pct=20, leverage=5, stop_loss=97, take_profit=104)
    v = evaluate(_snap(), a, mark=100, limits={"alloc_usdt": 500, "used_margin": 0})
    assert v.status in {"allow", "amend"}
