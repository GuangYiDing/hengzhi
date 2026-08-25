"""风控 R 规则。"""

from app.risk import evaluate, sort_actions
from app.schemas import AccountSnapshot, Action, PositionView


def snap(positions=None, equity=10000, cash=8000, safe=False):
    """构造快照。"""
    return AccountSnapshot(
        cash=cash,
        equity=equity,
        unrealized=0,
        positions=positions or [],
        safe_mode=safe,
    )


def test_fee_from_usdt_fill():
    from app.venue import fee_from_order

    assert fee_from_order({"fills": [{"commission": "0.12", "commissionAsset": "USDT"}]}, 1, 100) == 0.12
    est = fee_from_order({}, 1, 100)
    assert abs(est - 0.04) < 1e-9


def test_order_fill_from_cum_quote():
    from app.venue import order_fill_stats

    qty, avg, fee, oid = order_fill_stats(
        {"executedQty": "0.016", "avgPrice": "0.00000", "price": "0", "cumQuote": "1240.224"},
        0.016,
    )
    assert abs(avg - 77514) < 1
    assert qty == 0.016
    assert fee > 0
    assert oid == ""


def test_order_fill_from_user_trades():
    from app.venue import order_fill_stats

    class Fake:
        def user_trades(self, symbol, limit=40):
            return [
                {"orderId": 9, "qty": "4.5", "price": "180.2", "commission": "0.0324", "commissionAsset": "USDT"}
            ]

    qty, avg, fee, oid = order_fill_stats(
        {"orderId": 9, "executedQty": "4.5", "avgPrice": "0"},
        4.5,
        client=Fake(),
        symbol="AAVEUSDT",
    )
    assert abs(avg - 180.2) < 1e-9
    assert abs(fee - 0.0324) < 1e-9
    assert oid == "9"


def test_order_fill_prefers_real_commission_over_estimate():
    from app.venue import order_fill_stats

    class Fake:
        def user_trades(self, symbol, limit=40):
            return [
                {
                    "orderId": 1,
                    "qty": "16",
                    "price": "77.997",
                    "commission": "0.55",
                    "commissionAsset": "USDT",
                    "side": "SELL",
                    "time": 2,
                }
            ]

    qty, avg, fee, oid = order_fill_stats(
        {"orderId": 1, "executedQty": "16", "avgPrice": "0", "cumQuote": "1247.952", "side": "SELL"},
        16,
        client=Fake(),
        symbol="HYPEUSDT",
        side="SELL",
    )
    assert abs(avg - 77.997) < 1e-9
    assert abs(fee - 0.55) < 1e-9
    assert oid == "1"


def test_order_fill_retries_user_trades(monkeypatch):
    from app import venue as vmod
    from app.venue import order_fill_stats

    monkeypatch.setattr(vmod, "TRADE_PAUSE", 0)

    class Fake:
        n = 0

        def user_trades(self, symbol, limit=40):
            self.n += 1
            if self.n < 3:
                return []
            return [
                {
                    "orderId": 9,
                    "qty": "4.5",
                    "price": "180.2",
                    "commission": "0.0324",
                    "commissionAsset": "USDT",
                    "side": "BUY",
                    "time": 1,
                }
            ]

    fake = Fake()
    qty, avg, fee, oid = order_fill_stats(
        {"orderId": 9, "executedQty": "4.5", "avgPrice": "0"},
        4.5,
        client=fake,
        symbol="AAVEUSDT",
        side="BUY",
    )
    assert fake.n == 3
    assert abs(fee - 0.0324) < 1e-9
    assert oid == "9"


def test_last_exit_fill_has_fee_and_order_id():
    from app.venue import BinanceVenue

    class C:
        def user_trades(self, symbol, limit=10):
            return [
                {
                    "orderId": 857293390,
                    "qty": "12.78",
                    "price": "78.514",
                    "commission": "0.50170446",
                    "commissionAsset": "USDT",
                    "side": "BUY",
                    "time": 9,
                }
            ]

    ev = BinanceVenue(client=C()).last_exit_fill("HYPEUSDT", qty=12.78, pos_side="short")
    assert ev is not None
    assert abs(ev.price - 78.514) < 1e-9
    assert abs(ev.fee - 0.50170446) < 1e-8
    assert ev.order_id == "857293390"


def test_last_exit_fill_estimates_if_no_commission():
    from app.venue import BinanceVenue

    class C:
        def user_trades(self, symbol, limit=10):
            return [
                {
                    "orderId": 1,
                    "qty": "1",
                    "price": "100",
                    "commission": "0",
                    "commissionAsset": "USDT",
                    "side": "SELL",
                    "time": 1,
                }
            ]

    ev = BinanceVenue(client=C()).last_exit_fill("BTCUSDT", qty=1, pos_side="long")
    assert ev is not None
    assert abs(ev.fee - 0.04) < 1e-9


def test_reconcile_writes_fee_and_order_id():
    from app.db import SessionLocal, ensure_schema
    from app.engine import _reconcile, get_or_create_trader
    from app.models import Fill, Position
    from app.schemas import AccountSnapshot, FillEvent

    ensure_schema()
    db = SessionLocal()
    try:
        t = get_or_create_trader(db)
        p = Position(
            trader_id=t.id,
            symbol="FEEUSDT",
            side="short",
            qty=12.78,
            entry_price=78.145,
            leverage=10,
            status="open",
            fees=0.406,
        )
        db.add(p)
        db.commit()

        class FakeVenue:
            def last_exit_fill(self, symbol, qty=None, pos_side=None):
                return FillEvent(
                    symbol=symbol,
                    side=pos_side or "short",
                    action="close",
                    qty=12.78,
                    price=78.514,
                    fee=0.50170446,
                    order_id="857293390",
                )

        snap = AccountSnapshot(cash=1000, equity=1000, unrealized=0, positions=[])
        closed = _reconcile(db, t, FakeVenue(), snap, {})
        assert len(closed) == 1
        f = db.query(Fill).filter(Fill.symbol == "FEEUSDT", Fill.action == "close").one()
        assert abs(f.fee - 0.50170446) < 1e-8
        assert f.order_id == "857293390"
        assert f.price > 0
        pos = db.query(Position).filter(Position.symbol == "FEEUSDT").one()
        assert pos.status == "closed"
        assert pos.fees >= 0.50170446
    finally:
        db.query(Fill).filter(Fill.symbol == "FEEUSDT").delete()
        db.query(Position).filter(Position.symbol == "FEEUSDT").delete()
        db.commit()
        db.close()


def test_repair_fill_without_order_id(monkeypatch):
    from app.db import SessionLocal, ensure_schema
    from app.engine import get_or_create_trader
    from app.models import Fill, Position
    from app.ops import repair_fill_prices

    class C:
        def user_trades(self, symbol, limit=80):
            return [
                {
                    "orderId": 857293390,
                    "qty": "12.78",
                    "price": "78.514",
                    "commission": "0.5017",
                    "commissionAsset": "USDT",
                    "side": "BUY",
                    "time": 1,
                }
            ]

    class FakeVenue:
        def __init__(self):
            self.client = C()

    monkeypatch.setattr("app.venue.BinanceVenue", FakeVenue)
    ensure_schema()
    db = SessionLocal()
    try:
        t = get_or_create_trader(db)
        pos = Position(
            trader_id=t.id,
            symbol="REPAIRUSDT",
            side="short",
            qty=12.78,
            entry_price=78.145,
            leverage=10,
            status="closed",
            fees=0.406,
            exit_price=78.514,
        )
        db.add(pos)
        db.flush()
        f = Fill(
            trader_id=t.id,
            position_id=pos.id,
            symbol="REPAIRUSDT",
            side="short",
            action="close",
            qty=12.78,
            price=78.514,
            fee=0.0,
            order_id=None,
        )
        db.add(f)
        db.commit()
        repair_fill_prices(db)
        db.commit()
        got = db.query(Fill).filter(Fill.symbol == "REPAIRUSDT").one()
        assert abs(got.fee - 0.5017) < 1e-6
        assert got.order_id == "857293390"
    finally:
        db.query(Fill).filter(Fill.symbol == "REPAIRUSDT").delete()
        db.query(Position).filter(Position.symbol == "REPAIRUSDT").delete()
        db.commit()
        db.close()


def test_r1_universe():
    v = evaluate(snap(), Action(type="open", symbol="APEUSDT", side="long", size_pct=5, thesis="t", bear_case="b"), mark=1)
    assert v.status == "reject" and "R1" in v.reason


def test_open_without_bear_case_allowed():
    v = evaluate(
        snap(),
        Action(type="open", symbol="BTCUSDT", side="long", size_pct=5, thesis="t", stop_loss=97, take_profit=104),
        mark=100,
    )
    assert v.status in {"allow", "amend"}


def test_r13_bad_sl():
    v = evaluate(
        snap(),
        Action(type="open", symbol="BTCUSDT", side="long", size_pct=5, thesis="t", bear_case="b", stop_loss=120),
        mark=100,
    )
    assert v.status == "reject" and "R13" in v.reason


def test_leverage_clamped_to_stop_and_cap():
    v = evaluate(
        snap(),
        Action(type="open", symbol="BTCUSDT", side="long", size_pct=5, thesis="t", bear_case="b", leverage=50, stop_loss=97, take_profit=104),
        mark=100,
    )
    assert v.status == "amend"
    assert v.action.leverage <= 8
    assert "杠杆" in v.reason


def test_same_symbol_add_allowed():
    pos = PositionView(symbol="BTCUSDT", side="long", qty=1, entry=100, leverage=5, margin=20, upnl=0, mark=100)
    v = evaluate(
        snap([pos]),
        Action(type="open", symbol="BTCUSDT", side="long", size_pct=5, thesis="t", bear_case="b", stop_loss=97, take_profit=104),
        mark=100,
    )
    assert v.status in {"allow", "amend"}
    assert "加仓" in v.reason


def test_macro_blackout_does_not_block(monkeypatch):
    from app import risk

    monkeypatch.setattr(risk, "_macro_blackout", lambda: (True, "非农 0.4h 后公布"))
    v = evaluate(
        snap(),
        Action(type="open", symbol="BTCUSDT", side="long", size_pct=5, thesis="t", bear_case="b", stop_loss=97, take_profit=104),
        mark=100,
    )
    assert v.status in {"allow", "amend"}


def test_safe_mode_does_not_block():
    v = evaluate(
        snap(safe=True),
        Action(type="open", symbol="BTCUSDT", side="long", size_pct=5, thesis="t", bear_case="b", stop_loss=97, take_profit=104),
        mark=100,
    )
    assert v.status in {"allow", "amend"}


def test_tp_not_autofilled():
    v = evaluate(
        snap(),
        Action(type="open", symbol="BTCUSDT", side="long", size_pct=5, thesis="t", bear_case="b", stop_loss=97, take_profit=104),
        mark=100,
    )
    assert v.status in {"allow", "amend"}
    assert v.action.take_profit == 104


def test_open_requires_take_profit():
    v = evaluate(
        snap(),
        Action(type="open", symbol="BTCUSDT", side="long", size_pct=5, thesis="t", bear_case="b", stop_loss=97),
        mark=100,
    )
    assert v.status == "reject"
    assert "R19" in v.reason


def test_r14_bad_tp_rejected():
    v = evaluate(
        snap(),
        Action(type="open", symbol="BTCUSDT", side="long", size_pct=5, thesis="t", bear_case="b", stop_loss=97, take_profit=90),
        mark=100,
    )
    assert v.status == "reject"
    assert "R14" in v.reason


def test_r16_hold():
    v = evaluate(snap(), Action(type="hold"))
    assert "R16" in v.reason


def test_r4_close_flat():
    v = evaluate(snap(), Action(type="close", symbol="BTCUSDT"))
    assert "R4" in v.reason


def test_close_near_sl_allowed():
    pos = PositionView(
        symbol="BTCUSDT", side="long", qty=1, entry=100, leverage=5, margin=20, upnl=-2, mark=97.2, stop_loss=97, opened_cycle_ago=3
    )
    v = evaluate(snap([pos]), Action(type="close", symbol="BTCUSDT"), mark=97.1)
    assert v.status == "allow"


def test_sort_close_before_open():
    acts = [
        Action(type="open", symbol="ETHUSDT"),
        Action(type="close", symbol="BTCUSDT"),
        Action(type="update_exits", symbol="BTCUSDT"),
    ]
    s = sort_actions(acts)
    assert [a.type for a in s] == ["close", "update_exits", "open"]


def test_open_requires_stop():
    v = evaluate(
        snap(),
        Action(type="open", symbol="BTCUSDT", side="long", size_pct=5, thesis="做多", bear_case="假突破"),
        mark=100,
    )
    assert v.status == "reject"
    assert "R17" in v.reason


def test_tight_stop_rejected_as_fee_noise():
    v = evaluate(
        snap(),
        Action(type="open", symbol="BTCUSDT", side="long", size_pct=5, thesis="t", bear_case="b", stop_loss=99.9, leverage=5),
        mark=100,
    )
    assert v.status == "reject"
    assert "R18" in v.reason


def test_risk_budget_shrinks_size_never_grows():
    big = evaluate(
        snap(),
        Action(type="open", symbol="BTCUSDT", side="long", size_pct=40, leverage=10, stop_loss=97, take_profit=104, thesis="t", bear_case="b"),
        mark=100,
    )
    assert big.status == "amend"
    assert big.action.size_pct < 40
    small = evaluate(
        snap(),
        Action(type="open", symbol="BTCUSDT", side="long", size_pct=2, leverage=3, stop_loss=97, take_profit=104, thesis="t", bear_case="b"),
        mark=100,
    )
    assert small.status in {"allow", "amend"}
    assert small.action.size_pct <= 2 + 1e-9


def test_does_not_change_stop_price():
    v = evaluate(
        snap(),
        Action(type="open", symbol="BTCUSDT", side="long", size_pct=20, leverage=12, stop_loss=96.5, take_profit=104, thesis="t", bear_case="b"),
        mark=100,
    )
    assert v.status in {"allow", "amend"}
    assert v.action.stop_loss == 96.5
