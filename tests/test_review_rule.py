"""无模型时的规则复盘模板。"""

from app.db import SessionLocal, ensure_schema
from app.engine import get_or_create_trader
from app.llm import LLMError
from app.memory import list_all
from app.models import Position
from app.review import _rule_template, review_trade


def setup_module():
    """建表。"""
    ensure_schema()


def test_liquidation_is_f():
    p = Position(symbol="BTCUSDT", side="long", qty=1, entry_price=100, leverage=10, exit_reason="liquidation", realized_pnl=-50)
    d = _rule_template(p, None)
    assert d["grade"] == "F"


def test_stop_is_c():
    p = Position(symbol="ETHUSDT", side="short", qty=1, entry_price=10, leverage=3, exit_reason="stop_loss", realized_pnl=-2)
    d = _rule_template(p, -1)
    assert d["grade"] == "C"


def test_review_trade_writes_lesson(monkeypatch):
    from app import review as review_mod

    monkeypatch.setattr(
        review_mod,
        "complete",
        lambda *a, **k: (_ for _ in ()).throw(LLMError("skip")),
    )
    db = SessionLocal()
    t = get_or_create_trader(db)
    p = Position(
        trader_id=t.id,
        symbol="ETHUSDT",
        side="short",
        qty=1,
        entry_price=10,
        leverage=3,
        status="closed",
        exit_reason="stop_loss",
        exit_price=11,
        realized_pnl=-2,
        fees=0.05,
        stop_loss=11,
        thesis="回调空",
    )
    db.add(p)
    db.commit()
    row = review_trade(db, t.id, p)
    assert row is not None
    assert row.grade == "C"
    lessons = [m for m in list_all(db, t.id) if m.kind == "lesson" and m.symbol == "ETHUSDT"]
    assert lessons
    assert "亏" in lessons[0].content
    db.close()
