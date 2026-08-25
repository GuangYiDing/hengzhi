"""静态壳与游客字段。不打币安、不启动调度。"""

from fastapi.testclient import TestClient

from app.config import settings
from app.db import ensure_schema
from tests.ui_app import DIST, make_ui_app


def setup_module():
    ensure_schema()


def test_spa_shell_has_brand():
    assert DIST.joinpath("index.html").exists()
    c = TestClient(make_ui_app())
    r = c.get("/view")
    assert r.status_code == 200
    assert "衡知" in r.text
    desk = c.get("/desk")
    assert desk.status_code == 200
    assert "衡知" in desk.text


def test_desk_bundle_has_live_and_duty(monkeypatch):
    from app.schemas import AccountSnapshot

    monkeypatch.setattr(settings, "desk_password", "")
    monkeypatch.setattr(
        "app.routers.cached_snap",
        lambda _net: AccountSnapshot(cash=1000, equity=1000, unrealized=0, positions=[]),
    )
    c = TestClient(make_ui_app())
    r = c.get("/api/desk")
    assert r.status_code == 200
    d = r.json()
    assert "headlines" in d["live"]
    assert "factors" in d["live"]
    assert "has_llm" in d["duty"]
    assert "has_binance" in d["duty"]


def test_public_operator_fields(monkeypatch):
    monkeypatch.setattr(settings, "desk_password", "lock")
    c = TestClient(make_ui_app())
    p = c.get("/api/public").json()["trader"]
    for key in ("cycle_minutes", "safe_mode", "circuit", "running", "predicting", "next_cycle_at"):
        assert key in p
    h = c.get("/api/health").json()
    assert "llm_base_url" not in h
    assert "has_binance" not in h
