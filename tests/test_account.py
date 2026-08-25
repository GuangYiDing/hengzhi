"""换币安账户后重新起算权益和熔断。"""

from app.account import looks_like_other_account, sync_venue_account, venue_fingerprint
from app.db import SessionLocal, ensure_schema
from app.engine import get_or_create_trader
from app.models import EquitySnap, Position


def setup_module():
    ensure_schema()


def test_fingerprint_changes_with_key(monkeypatch):
    from app import config

    monkeypatch.setattr(config.settings, "binance_network", "mainnet")
    monkeypatch.setattr(config.settings, "binance_mainnet_api_key", "AAAA")
    a = venue_fingerprint("mainnet")
    monkeypatch.setattr(config.settings, "binance_mainnet_api_key", "BBBB")
    b = venue_fingerprint("mainnet")
    assert a and b and a != b
    assert venue_fingerprint("mainnet", "AAAA") == a


def test_looks_like_other_account():
    t = type("T", (), {"starting_equity": 1172.0, "peak_equity": 1172.0, "circuit_reason": "回撤"})()
    assert looks_like_other_account(t, 99.94)
    t.circuit_reason = None
    assert looks_like_other_account(t, 99.94)
    t.starting_equity = 100
    t.peak_equity = 102
    assert not looks_like_other_account(t, 99.94)


def test_sync_resets_old_session(monkeypatch):
    from app import config

    db = SessionLocal()
    try:
        t = get_or_create_trader(db, "mainnet")
        t.starting_equity = 1172
        t.peak_equity = 1172
        t.circuit_reason = "当日亏损 91.5% ≥ 5%"
        t.venue_fp = "oldoldoldoldold"
        db.add(EquitySnap(trader_id=t.id, equity=1172, cash=1172, unrealized=0))
        db.add(
            Position(
                trader_id=t.id,
                symbol="OLDUSDT",
                side="long",
                qty=1,
                entry_price=1,
                leverage=5,
                status="open",
            )
        )
        db.commit()
        monkeypatch.setattr(config.settings, "binance_mainnet_api_key", "NEWKEYNEWKEY")
        changed = sync_venue_account(db, t, live_equity=99.94, notify=False)
        db.commit()
        assert changed
        assert t.starting_equity == 99.94
        assert t.peak_equity == 99.94
        assert t.circuit_reason is None
        assert t.venue_fp == venue_fingerprint("mainnet")
        assert db.query(EquitySnap).filter(EquitySnap.trader_id == t.id).count() == 0
        pos = db.query(Position).filter(Position.symbol == "OLDUSDT").one()
        assert pos.status == "closed"
        assert pos.exit_reason == "account_switch"
    finally:
        db.query(EquitySnap).filter(EquitySnap.trader_id == t.id).delete()
        db.query(Position).filter(Position.trader_id == t.id, Position.symbol == "OLDUSDT").delete()
        t.starting_equity = None
        t.peak_equity = None
        t.circuit_reason = None
        t.venue_fp = None
        t.account_since = None
        db.commit()
        db.close()


def test_first_bind_resets_mismatched_legacy(monkeypatch):
    from app import config

    db = SessionLocal()
    try:
        t = get_or_create_trader(db, "mainnet")
        t.starting_equity = 1172
        t.peak_equity = 1100
        t.circuit_reason = "回撤 91%"
        t.venue_fp = None
        db.commit()
        monkeypatch.setattr(config.settings, "binance_mainnet_api_key", "LEGACYFIXKEY")
        assert sync_venue_account(db, t, live_equity=99.94, notify=False)
        assert t.starting_equity == 99.94
        assert not t.circuit_reason
    finally:
        t.starting_equity = None
        t.peak_equity = None
        t.circuit_reason = None
        t.venue_fp = None
        t.account_since = None
        db.commit()
        db.close()
