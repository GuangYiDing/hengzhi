"""记忆限额与近义去重。"""

from app.db import SessionLocal, ensure_schema
from app.engine import get_or_create_trader
from app.memory import apply_ops, ensure_standing, inject_text, list_all, upsert
from app.models import Memory


def setup_module():
    """建表。"""
    ensure_schema()


def test_add_and_inject():
    db = SessionLocal()
    t = get_or_create_trader(db)
    db.query(Memory).filter(Memory.trader_id == t.id).delete()
    db.commit()
    apply_ops(db, t.id, [{"op": "add", "kind": "rule", "content": "止损后冷却两轮"}], "test")
    apply_ops(db, t.id, [{"op": "add", "kind": "rule", "content": "止损后冷却两轮"}], "test")
    db.commit()
    rows = list_all(db, t.id)
    assert len(rows) == 1
    text = inject_text(db, t.id)
    assert "冷却" in text
    apply_ops(db, t.id, [{"op": "forget", "content": "冷却"}], "test")
    db.commit()
    assert list_all(db, t.id) == []
    db.close()


def test_standing_and_upsert():
    db = SessionLocal()
    t = get_or_create_trader(db)
    db.query(Memory).filter(Memory.trader_id == t.id).delete()
    db.commit()
    ensure_standing(db, t.id)
    db.commit()
    ensure_standing(db, t.id)
    db.commit()
    rows = list_all(db, t.id)
    assert len(rows) == 5
    assert all(m.pin == 1 for m in rows)
    text = inject_text(db, t.id)
    assert "4bps" in text or "手续费" in text
    assert "不要默认 BTC" in text
    assert "未成交" in text
    assert "每个币" in text or "独立" in text
    assert "1%" in text
    assert "不是上限" not in text
    upsert(db, t.id, kind="regime", content="情绪=恐慌 28", source="ingest")
    upsert(db, t.id, kind="regime", content="情绪=贪婪 73", source="ingest")
    db.commit()
    regimes = [m for m in list_all(db, t.id) if m.kind == "regime"]
    assert len(regimes) == 1
    assert "贪婪" in regimes[0].content
    assert "贪婪" not in inject_text(db, t.id)
    db.close()


def test_volatile_purged_and_model_cannot_write_regime():
    db = SessionLocal()
    t = get_or_create_trader(db)
    db.query(Memory).filter(Memory.trader_id == t.id).delete()
    db.commit()
    upsert(db, t.id, kind="digest", content="新闻摘要假数据", source="ingest")
    upsert(db, t.id, kind="regime", content="情绪=99", source="ingest")
    upsert(
        db,
        t.id,
        kind="playbook",
        content="空仓等待：旧版钉住的 hold",
        symbol="BTCUSDT",
        source="playbook",
        pin=1,
    )
    db.commit()
    ensure_standing(db, t.id)
    db.commit()
    rows = list_all(db, t.id)
    assert not any(m.kind in {"digest", "regime"} for m in rows)
    books = [m for m in rows if m.kind == "playbook"]
    assert books
    assert all(m.source == "working" and m.pin == 0 for m in books)
    apply_ops(db, t.id, [{"op": "add", "kind": "regime", "content": "盘面不该进记忆"}], "cycle")
    apply_ops(db, t.id, [{"op": "add", "kind": "playbook", "content": "未成交计划不该钉住"}], "cycle")
    db.commit()
    assert not any(m.kind == "regime" and "不该进记忆" in m.content for m in list_all(db, t.id))
    assert not any(m.kind == "playbook" and "不该钉住" in (m.content or "") for m in list_all(db, t.id))
    db.close()


def test_soften_old_verified_size():
    db = SessionLocal()
    t = get_or_create_trader(db)
    db.query(Memory).filter(Memory.trader_id == t.id, Memory.kind == "playbook").delete()
    db.commit()
    upsert(
        db,
        t.id,
        kind="playbook",
        content="long 已成交 size=20.0% SL=2438 失效:15m收盘跌破",
        symbol="ETHUSDT",
        source="verified",
        pin=1,
    )
    db.commit()
    ensure_standing(db, t.id)
    db.commit()
    books = [m for m in list_all(db, t.id) if m.kind == "playbook" and m.symbol == "ETHUSDT"]
    assert books
    assert "size=20" not in books[0].content
    assert "勿照抄" in books[0].content
    db.close()
