"""管理台密码与游客接口。"""

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.auth import auth_router, require_owner
from app.config import settings
from app.db import ensure_schema
from app.routers import public_router, router


def setup_module():
    """建表。"""
    ensure_schema()


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(auth_router, prefix="/api")
    app.include_router(public_router, prefix="/api")
    app.include_router(router, prefix="/api", dependencies=[Depends(require_owner)])
    return TestClient(app)


def test_loopback_is_owner_without_password(monkeypatch):
    monkeypatch.setattr(settings, "desk_password", "")
    c = _client()
    me = c.get("/api/auth/me").json()
    assert me["role"] == "owner"
    assert me["auth_required"] is False
    assert c.get("/api/settings").status_code == 200


def test_forwarded_request_is_guest_without_password(monkeypatch):
    monkeypatch.setattr(settings, "desk_password", "")
    c = _client()
    headers = {"X-Forwarded-For": "8.8.8.8"}
    me = c.get("/api/auth/me", headers=headers).json()
    assert me["role"] == "guest"
    assert c.get("/api/settings", headers=headers).status_code == 401
    pub = c.get("/api/public", headers=headers)
    assert pub.status_code == 200
    data = pub.json()
    assert "account" in data
    assert "user_prompt" not in (data.get("latest_decision") or {})
    health = c.get("/api/health", headers=headers).json()
    assert "llm_base_url" not in health
    assert "has_binance" not in health


def test_password_required_then_login(monkeypatch):
    monkeypatch.setattr(settings, "desk_password", "s3cret!")
    c = _client()
    assert c.get("/api/auth/me").json()["role"] == "guest"
    assert c.get("/api/settings").status_code == 401
    bad = c.post("/api/auth/login", json={"password": "nope"})
    assert bad.status_code == 401
    ok = c.post("/api/auth/login", json={"password": "s3cret!"})
    assert ok.status_code == 200
    assert c.get("/api/auth/me").json()["role"] == "owner"
    assert c.get("/api/settings").status_code == 200
    health = c.get("/api/health").json()
    assert "has_llm" in health
    assert health.get("db_ok") is True
    assert "cycle_minutes" in health
    assert "scheduler_ok" in health
    assert "next_cycle_at" in health
    c.post("/api/auth/logout")
    assert c.get("/api/settings").status_code == 401


def test_public_health_hides_keys_when_locked(monkeypatch):
    monkeypatch.setattr(settings, "desk_password", "lock")
    c = _client()
    h = c.get("/api/health").json()
    assert h["ok"] is True
    assert "llm_base_url" not in h
    assert c.get("/api/public").status_code == 200
