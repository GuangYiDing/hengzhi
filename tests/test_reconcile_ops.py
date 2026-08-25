"""对账补档、全平失败、备份校验。"""

from app.db import SessionLocal, ensure_schema
from app.engine import _guess_reason, _reconcile, flatten, get_or_create_trader
from app.models import Position
from app.ops import backup_db, restore_db, verify_backup
from app.schemas import AccountSnapshot, FillEvent, PositionView
from app.venue import BinanceVenue


def setup_module():
    ensure_schema()


def test_reconcile_adopts_exchange_only():
    db = SessionLocal()
    try:
        t = get_or_create_trader(db)
        db.query(Position).filter(Position.trader_id == t.id, Position.symbol == "ORPHANUSDT").delete()
        db.commit()
        snap = AccountSnapshot(
            cash=1000,
            equity=1000,
            unrealized=0,
            positions=[
                PositionView(
                    symbol="ORPHANUSDT",
                    side="long",
                    qty=2,
                    entry=10,
                    leverage=3,
                    margin=7,
                    upnl=0,
                    mark=10.1,
                )
            ],
        )

        class FakeVenue:
            def last_exit_fill(self, *a, **k):
                return None

        _reconcile(db, t, FakeVenue(), snap, {})
        row = (
            db.query(Position)
            .filter(Position.trader_id == t.id, Position.symbol == "ORPHANUSDT", Position.status == "open")
            .one()
        )
        assert row.qty == 2
        assert "对账补档" in (row.thesis or "")
    finally:
        db.query(Position).filter(Position.symbol == "ORPHANUSDT").delete()
        db.commit()
        db.close()


def test_guess_liquidation_beyond_stop():
    p = Position(symbol="X", side="long", qty=1, entry_price=100, leverage=5, stop_loss=99)
    assert _guess_reason(p, 96) == "liquidation"
    assert _guess_reason(p, 99.1) == "stop_loss"


def test_flatten_all_continues_after_error():
    class FakeClient:
        _filters = {"GOODUSDT": {"step": 0.001, "min_qty": 0.001}}

        def quantize_qty(self, symbol, qty):
            return qty

        def min_qty(self, symbol):
            return 0.001

    v = BinanceVenue(client=FakeClient())

    def fake_close(symbol, qty, side, reason):
        if symbol == "BADUSDT":
            raise RuntimeError("拒单")
        return FillEvent(symbol=symbol, side=side, action="close", qty=qty, price=1, fee=0.01, reason=reason)

    v.close = fake_close  # type: ignore[method-assign]
    snap = AccountSnapshot(
        cash=1,
        equity=1,
        unrealized=0,
        positions=[
            PositionView(symbol="BADUSDT", side="long", qty=1, entry=1, leverage=1, margin=1, upnl=0, mark=1),
            PositionView(symbol="GOODUSDT", side="short", qty=2, entry=1, leverage=1, margin=1, upnl=0, mark=1),
        ],
    )
    fills, errors = v.flatten_all(snap)
    assert [f.symbol for f in fills] == ["GOODUSDT"]
    assert errors[0]["symbol"] == "BADUSDT"


def test_backup_verify_and_restore(tmp_path):
    import sqlite3

    src = tmp_path / "a.db"
    con = sqlite3.connect(str(src))
    con.execute("create table t(x int)")
    con.execute("insert into t values (7)")
    con.commit()
    con.close()
    dest = tmp_path / "bak"
    p = backup_db(db_path=str(src), dest_dir=dest, keep=2)
    chk = verify_backup(p)
    assert chk["ok"] is True
    assert "t" in chk["tables"]
    out = tmp_path / "restored.db"
    restore_db(p, out)
    con = sqlite3.connect(str(out))
    assert con.execute("select x from t").fetchone()[0] == 7
    con.close()


def test_flatten_engine_reports_failed(monkeypatch):
    from app import engine as eng

    class FakeVenue:
        def __init__(self, *a, **k):
            pass

        def snapshot(self, overlays=None):
            return AccountSnapshot(
                cash=1,
                equity=1,
                unrealized=0,
                positions=[
                    PositionView(symbol="FAILUSDT", side="long", qty=1, entry=1, leverage=1, margin=1, upnl=0, mark=1)
                ],
            )

        def flatten_all(self, snap):
            return [], [{"symbol": "FAILUSDT", "error": "拒单"}]

    monkeypatch.setattr(eng, "BinanceVenue", FakeVenue)
    monkeypatch.setattr(eng, "notify", lambda *a, **k: None)
    db = SessionLocal()
    t = get_or_create_trader(db)
    old_run, old_since = t.running, t.running_since
    db.close()
    try:
        r = flatten()
        assert r["ok"] is False
        assert r["failed"][0]["symbol"] == "FAILUSDT"
    finally:
        db = SessionLocal()
        t = get_or_create_trader(db)
        t.running = old_run
        t.running_since = old_since
        db.commit()
        db.close()
