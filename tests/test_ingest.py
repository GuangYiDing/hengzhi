"""采集入库与页面 live 读库。"""

from datetime import timedelta

from app.db import SessionLocal, ensure_schema
from app.engine import get_or_create_trader
from app.ingest import holds_need_watch, live_payload, should_wake, structure_alerts, watch_label, world_brief
from app.memory import inject_text
from app.models import AuxSnap, FactorSnap, NewsItem, utcnow


def setup_module():
    """建表。"""
    ensure_schema()


def test_live_reads_factor_and_aux():
    db = SessionLocal()
    t = get_or_create_trader(db)
    db.add(FactorSnap(trader_id=t.id, symbol="BTCUSDT", mark=100.5, rsi=41.2, funding=0.0001))
    db.add(
        AuxSnap(
            trader_id=t.id,
            feed_id="aux_fng",
            name="恐慌贪婪指数",
            ok=1,
            text="28（恐慌）",
            payload='{"value": 28, "class": "恐慌"}',
        )
    )
    db.commit()
    payload = live_payload(db)
    assert payload["factors"][0]["symbol"] == "BTCUSDT"
    assert payload["factors"][0]["rsi"] == 41.2
    assert any(x["id"] == "aux_fng" for x in payload["aux"])
    assert payload["fng"].get("value") == 28
    text = world_brief(db, t.id)
    assert "BTCUSDT" in text
    assert "恐慌贪婪" in text or "28" in text
    mem = inject_text(db, t.id)
    assert "手续费" in mem or "4bps" in mem
    db.query(FactorSnap).filter(FactorSnap.trader_id == t.id, FactorSnap.mark == 100.5).delete()
    db.query(AuxSnap).filter(AuxSnap.trader_id == t.id, AuxSnap.feed_id == "aux_fng", AuxSnap.text == "28（恐慌）").delete()
    db.commit()
    db.close()


def test_trim_hot_snaps_keeps_latest_per_symbol():
    from app.ingest import FACTOR_PER_SYMBOL, trim_hot_snaps

    db = SessionLocal()
    t = get_or_create_trader(db)
    old = utcnow() - timedelta(hours=10)
    db.add(FactorSnap(trader_id=t.id, symbol="AAAUSDT", mark=1, ts=old))
    for i in range(FACTOR_PER_SYMBOL + 5):
        db.add(FactorSnap(trader_id=t.id, symbol="BBBUSDT", mark=float(i), ts=utcnow()))
    db.commit()
    trim_hot_snaps(db, t.id)
    db.commit()
    left_old = db.query(FactorSnap).filter(FactorSnap.trader_id == t.id, FactorSnap.symbol == "AAAUSDT").count()
    left_new = db.query(FactorSnap).filter(FactorSnap.trader_id == t.id, FactorSnap.symbol == "BBBUSDT").count()
    assert left_old == 0
    assert left_new <= FACTOR_PER_SYMBOL
    db.query(FactorSnap).filter(FactorSnap.trader_id == t.id, FactorSnap.symbol.in_(["AAAUSDT", "BBBUSDT"])).delete()
    db.commit()
    db.close()


def test_run_ingest_skips_when_busy():
    from app import ingest

    assert ingest._INGEST_LOCK.acquire(blocking=False)
    try:
        out = ingest.run_ingest()
        assert "ok" in out
        assert out.get("last_at") == ingest.status().get("last_at")
    finally:
        ingest._INGEST_LOCK.release()


def test_ingest_interval_covers_write_gap():
    from app.ingest import INGEST_SEC, SNAP_WRITE_SEC

    assert INGEST_SEC >= SNAP_WRITE_SEC
    assert INGEST_SEC >= 60


def test_watch_label():
    assert "新闻" in watch_label("news")
    assert "BTC" in watch_label("fund:BTCUSDT:0.00080")
    assert "跳档" in watch_label("fng:40->55")


def test_watch_skips_without_news():
    db = SessionLocal()
    t = get_or_create_trader(db)
    t.running = 1
    t.last_cycle_at = utcnow()
    db.commit()
    assert holds_need_watch(db, t) is False
    db.close()


def test_watch_universe_news_without_position():
    db = SessionLocal()
    t = get_or_create_trader(db)
    t.running = 1
    t.last_cycle_at = utcnow() - timedelta(minutes=20)
    db.add(
        NewsItem(
            source="t",
            external_id="wake-sui-" + utcnow().isoformat(),
            title="Sui network halt",
            symbols='["SUIUSDT"]',
            fetched_at=utcnow(),
        )
    )
    db.commit()
    assert holds_need_watch(db, t) is True
    db.close()


def test_should_wake_on_new_news():
    db = SessionLocal()
    t = get_or_create_trader(db)
    t.running = 1
    t.last_cycle_at = utcnow() - timedelta(minutes=3)
    db.add(
        NewsItem(
            source="t",
            external_id="wake-any-" + utcnow().isoformat(),
            title="宏观突发加息预期",
            symbols="[]",
            fetched_at=utcnow(),
        )
    )
    db.commit()
    assert should_wake(db, t) is True
    t.last_cycle_at = utcnow()
    db.commit()
    assert should_wake(db, t) is False
    db.close()


def test_structure_alerts_funding():
    db = SessionLocal()
    t = get_or_create_trader(db)
    db.add(FactorSnap(trader_id=t.id, symbol="BTCUSDT", mark=100, funding=0.0008))
    db.add(
        AuxSnap(
            trader_id=t.id,
            feed_id="aux_ticker24",
            name="24h",
            ok=1,
            text="BTC -9%",
            payload='{"BTCUSDT": {"chg": -9.2, "quote_vol": 1}}',
        )
    )
    db.commit()
    alerts = structure_alerts(db, t.id)
    assert any(a.startswith("fund:BTCUSDT") for a in alerts)
    assert any(a.startswith("chg24:BTCUSDT") for a in alerts)
    db.query(FactorSnap).filter(FactorSnap.trader_id == t.id, FactorSnap.funding == 0.0008).delete()
    db.query(AuxSnap).filter(AuxSnap.trader_id == t.id, AuxSnap.feed_id == "aux_ticker24", AuxSnap.text == "BTC -9%").delete()
    db.commit()
    db.close()
