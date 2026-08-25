"""Telegram 发送形状与本地事件。"""

from app.db import SessionLocal, ensure_schema
from app.models import AppEvent
from app.notify import configured, event, send


def test_not_configured(monkeypatch):
    from app import notify

    monkeypatch.setattr(notify.settings, "telegram_bot_token", "")
    monkeypatch.setattr(notify.settings, "telegram_chat_id", "")
    assert configured() is False
    r = send("hi")
    assert r["ok"] is False
    assert "未配置" in r["error"]


def test_send_ok(monkeypatch):
    from app import notify

    class Fake:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, json):
            assert "sendMessage" in url
            assert json["text"].startswith("hi")

            class R:
                status_code = 200
                headers = {"content-type": "application/json"}

                def json(self):
                    return {"ok": True}

            return R()

    monkeypatch.setattr(notify.httpx, "Client", Fake)
    r = send("hi", token="t", chat="1")
    assert r == {"ok": True}


def test_event_writes_app_event(monkeypatch):
    ensure_schema()
    monkeypatch.setattr("app.notify.send", lambda *a, **k: {"ok": True})
    event("熔断提示", "当日亏损", trader_id=None)
    db = SessionLocal()
    try:
        row = db.query(AppEvent).filter(AppEvent.title == "熔断提示").order_by(AppEvent.id.desc()).first()
        assert row is not None
        assert row.kind == "circuit"
        assert "当日" in (row.detail or "")
    finally:
        db.close()
