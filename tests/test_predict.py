"""仅预测：同一模型过风控，但不下单。"""

from types import SimpleNamespace

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.auth import auth_router, require_owner
from app.config import settings
from app.db import SessionLocal, ensure_schema
from app.engine import _run_cycle_sync, get_or_create_trader, scheduled_traders
from app.models import Decision, Fill
from app.routers import public_router, router
from app.schemas import AccountSnapshot, Action, SymbolMarket, Verdict


def setup_module():
    ensure_schema()


RAW = (
    '{"thought":"看多btc","book":[{"symbol":"BTCUSDT","stance":"open_long",'
    '"why":"15m站上均线做突破","trigger":"15m收盘站上100","invalidation":"跌破90"}],'
    '"actions":[{"type":"open","symbol":"BTCUSDT","side":"long",'
    '"leverage":3,"stop_loss":90,"size_pct":0.15,"thesis":"x","bear_case":"y"}],'
    '"memory_ops":[{"op":"add","kind":"note","content":"x"}]}'
)


def _stub_cycle(monkeypatch, execute_log, memory_log):
    class FakeVenue:
        def __init__(self, *a, **k):
            self.client = SimpleNamespace()

        def snapshot(self, overlays):
            return AccountSnapshot(cash=5000, equity=5000, unrealized=0, positions=[])

    act = Action(
        type="open",
        symbol="BTCUSDT",
        side="long",
        leverage=3,
        stop_loss=90,
        size_pct=0.15,
        thesis="x",
        bear_case="y",
    )
    monkeypatch.setattr("app.engine.BinanceVenue", FakeVenue)
    monkeypatch.setattr(
        "app.engine.fetch_universe",
        lambda c: {"BTCUSDT": SymbolMarket(symbol="BTCUSDT", mark=100)},
    )
    monkeypatch.setattr("app.engine.complete", lambda *a, **k: (RAW, 12))
    monkeypatch.setattr("app.engine.news_refresh", lambda db: None)
    monkeypatch.setattr("app.engine.apply_circuit", lambda *a, **k: {"tripped": False})
    monkeypatch.setattr("app.engine.apply_account_target", lambda *a, **k: False)
    monkeypatch.setattr("app.engine._repair_protect", lambda *a, **k: None)
    monkeypatch.setattr("app.engine._maybe_giveback", lambda *a, **k: {})
    monkeypatch.setattr("app.engine.evaluate", lambda *a, **k: Verdict(status="allow", action=act, reason="ok"))
    monkeypatch.setattr("app.engine.sort_actions", lambda xs: xs)
    monkeypatch.setattr("app.engine._execute", lambda *a, **k: execute_log.append(1))
    monkeypatch.setattr("app.engine.apply_ops", lambda *a, **k: memory_log.append(1))
    monkeypatch.setattr("app.engine.save_playbooks", lambda *a, **k: None)


def test_predict_intent_skips_execute_while_running(monkeypatch):
    execute_log: list[int] = []
    memory_log: list[int] = []
    _stub_cycle(monkeypatch, execute_log, memory_log)
    db = SessionLocal()
    t = get_or_create_trader(db)
    old = (t.running, t.predicting, t.cycle_count)
    t.running = 1
    t.predicting = 0
    db.commit()
    db.close()
    try:
        out = _run_cycle_sync("manual", None, "predict")
        assert out["ok"] is True
        assert out["kind"] == "predict"
        assert out["executed"] is False
        assert execute_log == []
        assert memory_log == []
    finally:
        db = SessionLocal()
        t = get_or_create_trader(db)
        t.running, t.predicting, t.cycle_count = old
        db.commit()
        db.close()


def test_predict_cycle_does_not_execute(monkeypatch):
    execute_log: list[int] = []
    memory_log: list[int] = []
    _stub_cycle(monkeypatch, execute_log, memory_log)
    db = SessionLocal()
    t = get_or_create_trader(db)
    old = (t.running, t.predicting, t.cycle_count)
    fills_before = db.query(Fill).filter(Fill.trader_id == t.id).count()
    t.running = 0
    t.predicting = 1
    db.commit()
    db.close()
    try:
        out = _run_cycle_sync("manual", None)
        assert out["ok"] is True
        assert out["kind"] == "predict"
        assert out["executed"] is False
        assert out["accepted"]
        assert execute_log == []
        assert memory_log == []
        db = SessionLocal()
        t = get_or_create_trader(db)
        dec = db.query(Decision).filter(Decision.trader_id == t.id).order_by(Decision.id.desc()).first()
        assert dec is not None
        assert dec.kind == "predict"
        assert "预测未下单" in (dec.accepted_json or "")
        assert db.query(Fill).filter(Fill.trader_id == t.id).count() == fills_before
    finally:
        db = SessionLocal()
        t = get_or_create_trader(db)
        t.running, t.predicting, t.cycle_count = old
        db.commit()
        db.close()


def test_llm_fail_does_not_write_decision(monkeypatch):
    from app.llm import LLMError

    execute_log: list[int] = []
    memory_log: list[int] = []
    _stub_cycle(monkeypatch, execute_log, memory_log)

    def boom(*_a, **_k):
        raise LLMError("连不上")

    monkeypatch.setattr("app.engine.complete", boom)
    db = SessionLocal()
    t = get_or_create_trader(db)
    old = (t.running, t.predicting, t.cycle_count, t.last_error)
    before = db.query(Decision).filter(Decision.trader_id == t.id).count()
    t.running = 1
    t.predicting = 0
    db.commit()
    db.close()
    try:
        out = _run_cycle_sync("manual", None)
        assert out["ok"] is False
        assert out["kind"] == "fail"
        assert execute_log == []
        db = SessionLocal()
        t = get_or_create_trader(db)
        assert db.query(Decision).filter(Decision.trader_id == t.id).count() == before
        assert t.cycle_count == old[2]
        assert t.last_error
    finally:
        db = SessionLocal()
        t = get_or_create_trader(db)
        t.running, t.predicting, t.cycle_count, t.last_error = old
        db.commit()
        db.close()


def test_trade_cycle_executes(monkeypatch):
    execute_log: list[int] = []
    memory_log: list[int] = []
    _stub_cycle(monkeypatch, execute_log, memory_log)
    db = SessionLocal()
    t = get_or_create_trader(db)
    old = (t.running, t.predicting)
    t.running = 1
    t.predicting = 0
    db.commit()
    db.close()
    try:
        out = _run_cycle_sync("manual", None)
        assert out["kind"] == "trade"
        assert out["executed"] is True
        assert execute_log == [1]
        assert memory_log == [1]
        db = SessionLocal()
        t = get_or_create_trader(db)
        dec = db.query(Decision).filter(Decision.trader_id == t.id).order_by(Decision.id.desc()).first()
        assert dec.kind == "trade"
    finally:
        db = SessionLocal()
        t = get_or_create_trader(db)
        t.running, t.predicting = old
        db.commit()
        db.close()


def test_scheduled_traders_include_predicting():
    db = SessionLocal()
    t = get_or_create_trader(db)
    old = (t.running, t.predicting)
    t.running = 0
    t.predicting = 1
    db.commit()
    try:
        rows = scheduled_traders(db)
        assert any(x.id == t.id for x in rows)
    finally:
        t.running, t.predicting = old
        db.commit()
        db.close()


def _api():
    app = FastAPI()
    app.include_router(auth_router, prefix="/api")
    app.include_router(public_router, prefix="/api")
    app.include_router(router, prefix="/api", dependencies=[Depends(require_owner)])
    return TestClient(app)


def test_predict_click_allowed_when_trading(monkeypatch):
    monkeypatch.setattr(settings, "desk_password", "")
    monkeypatch.setattr("app.routers.preflight", lambda net=None: {"ok": True})
    seen = {}

    async def fake_cycle(trigger="manual", network=None, intent=None):
        seen["intent"] = intent
        return {"ok": True, "kind": "predict", "thought": "观望", "accepted": [], "rejected": [], "cycle": 9}

    monkeypatch.setattr("app.routers.run_cycle", fake_cycle)
    db = SessionLocal()
    t = get_or_create_trader(db)
    old = (t.running, t.predicting)
    t.running = 1
    t.predicting = 1
    db.commit()
    try:
        r = _api().post("/api/desk/predict")
        assert r.status_code == 200
        assert r.json()["kind"] == "predict"
        assert seen["intent"] == "predict"
        db.refresh(t)
        assert t.predicting == 0
    finally:
        t.running, t.predicting = old
        t.predicting_since = None
        db.commit()
        db.close()


def test_start_trade_clears_predict(monkeypatch):
    monkeypatch.setattr(settings, "desk_password", "")
    monkeypatch.setattr("app.routers.preflight", lambda net=None: {"ok": True})
    monkeypatch.setattr("app.engine.account_target_hit", lambda *a, **k: False)

    async def fake_cycle(*a, **k):
        return {"ok": True}

    monkeypatch.setattr("app.routers.run_cycle", fake_cycle)
    db = SessionLocal()
    t = get_or_create_trader(db)
    old = (t.running, t.predicting)
    t.running = 0
    t.predicting = 1
    db.commit()
    try:
        r = _api().post("/api/desk/start")
        assert r.status_code == 200
        db.refresh(t)
        assert t.running == 1
        assert t.predicting == 0
    finally:
        t.running, t.predicting = old
        t.running_since = None
        t.predicting_since = None
        db.commit()
        db.close()
