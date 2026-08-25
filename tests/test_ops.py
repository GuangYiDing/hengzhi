"""心跳与备份。"""

import sqlite3
from datetime import timedelta

from app.db import SessionLocal, ensure_schema
from app.engine import get_or_create_trader
from app.models import utcnow
from app.ops import backup_db, check_cycle_watchdog


def setup_module():
    """建表。"""
    ensure_schema()


def test_exchange_ok_cache():
    from app import runtime

    runtime._ping.update(at=0.0, ok=None)
    assert runtime.exchange_ok() is None
    runtime.note_exchange(True)
    assert runtime.exchange_ok() is True
    runtime.note_exchange(False)
    assert runtime.exchange_ok() is False


def test_next_cycle_at(monkeypatch):
    from datetime import datetime, timezone

    from app.config import settings
    from app.engine import get_or_create_trader
    from app.models import utcnow
    from app.runtime import next_cycle_at

    monkeypatch.setattr(settings, "cycle_minutes", 5)
    db = SessionLocal()
    t = get_or_create_trader(db)
    old_run, old_ts, old_since = t.running, t.last_cycle_at, t.running_since
    t.running = 0
    t.predicting = 0
    t.running_since = None
    assert next_cycle_at(t) is None
    now = datetime(2026, 8, 25, 3, 16, tzinfo=timezone.utc)
    t.running = 1
    t.running_since = now
    t.last_cycle_at = now
    nxt = next_cycle_at(t, now)
    assert nxt is not None
    assert 4 * 60 <= (nxt - t.last_cycle_at).total_seconds() <= 6 * 60
    t.running = 0
    t.predicting = 1
    t.predicting_since = now
    t.last_cycle_at = now
    assert next_cycle_at(t, now) is None
    t.predicting = 0
    t.predicting_since = None
    t.running = 1
    t.running_since = now
    t.last_cycle_at = now.replace(hour=3, minute=3, second=57)
    late = next_cycle_at(t, now)
    assert late is not None
    assert abs((late - now).total_seconds()) < 2
    t.last_cycle_at = None
    assert abs((next_cycle_at(t, now) - now).total_seconds()) < 2
    t.running = old_run
    t.running_since = old_since
    t.last_cycle_at = old_ts
    db.commit()
    db.close()


def test_scrub_secrets(monkeypatch):
    from app.config import settings
    from app.main import _scrub

    monkeypatch.setattr(settings, "llm_api_key", "SECRETKEY99")
    text = _scrub("failed SECRETKEY99 boom")
    assert "SECRETKEY99" not in text
    assert "***" in text


def test_public_bind_blocked(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "host", "0.0.0.0")
    monkeypatch.setattr(settings, "desk_password", "")
    assert settings.public_bind_blocked() is True
    monkeypatch.setattr(settings, "desk_password", "set")
    assert settings.public_bind_blocked() is False
    monkeypatch.setattr(settings, "host", "127.0.0.1")
    monkeypatch.setattr(settings, "desk_password", "")
    assert settings.public_bind_blocked() is False


def test_live_cycle_minutes(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "cycle_minutes", 5)
    assert settings.live_cycle_minutes() == 5
    monkeypatch.setattr(settings, "cycle_minutes", 0)
    assert settings.live_cycle_minutes() == 1
    monkeypatch.setattr(settings, "cycle_minutes", 99)
    assert settings.live_cycle_minutes() == 60


def test_backup_roundtrip(tmp_path):
    src = tmp_path / "a.db"
    con = sqlite3.connect(str(src))
    con.execute("create table t(x int)")
    con.execute("insert into t values (1)")
    con.commit()
    con.close()
    dest = tmp_path / "bak"
    p = backup_db(db_path=str(src), dest_dir=dest, keep=2)
    assert p is not None and p.exists()
    backup_db(db_path=str(src), dest_dir=dest, keep=2)
    backup_db(db_path=str(src), dest_dir=dest, keep=2)
    files = list(dest.glob("aibi-*.db"))
    assert len(files) == 2


def test_watchdog_alerts_once(monkeypatch, tmp_path):
    from app import ops

    monkeypatch.setattr(ops, "WATCHDOG_STATE", tmp_path / "w.json")
    calls = []
    monkeypatch.setattr(ops, "event", lambda *a, **k: calls.append(a))
    db = SessionLocal()
    t = get_or_create_trader(db)
    old_run, old_ts = t.running, t.last_cycle_at
    t.running = 1
    t.last_cycle_at = utcnow() - timedelta(minutes=40)
    db.commit()
    try:
        r1 = check_cycle_watchdog(db)
        r2 = check_cycle_watchdog(db)
        assert r1["stale"] and r1["alerted"]
        assert r2["stale"] and r2["alerted"] is False
        assert len(calls) == 1
        t.last_cycle_at = utcnow()
        db.commit()
        r3 = check_cycle_watchdog(db)
        assert r3["stale"] is False
    finally:
        t.running = old_run
        t.last_cycle_at = old_ts
        t.running_since = None
        db.commit()
        db.close()


def test_is_junk_decision():
    from app.ops import is_junk_decision

    assert is_junk_decision("Connection error", "")
    assert is_junk_decision("Error code: 503", None)
    assert is_junk_decision("模型调用失败", "")
    assert is_junk_decision("模型网关 503", None)
    assert not is_junk_decision('{"thought":"看多"}', "看多")


def test_dec_out_omits_prompt():
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from app.routers import _dec_out

    d = SimpleNamespace(
        id=1,
        cycle=2,
        kind="trade",
        thought="看多",
        raw_response="ok",
        user_prompt="HUGE PROMPT",
        actions_json="[]",
        accepted_json="[]",
        rejected_json="[]",
        latency_ms=12,
        ts=datetime.now(timezone.utc),
    )
    slim = _dec_out(d)
    assert "user_prompt" not in slim
    assert "raw_response" not in slim
    assert slim["failed"] is False
    assert slim["thought"] == "看多"
    full = _dec_out(d, full=True)
    assert full["user_prompt"] == "HUGE PROMPT"
    assert full["raw_response"] == "ok"
    junk = SimpleNamespace(**{**d.__dict__, "raw_response": "Connection error", "thought": ""})
    assert _dec_out(junk)["failed"] is True


def test_purge_runtime_junk_keeps_fills():
    from app.models import Decision, Fill, Memory
    from app.ops import purge_runtime_junk

    db = SessionLocal()
    t = get_or_create_trader(db)
    junk = Decision(
        trader_id=t.id,
        cycle=1,
        prompt_version="t",
        user_prompt="x" * 80,
        thought="",
        raw_response="Connection error",
        actions_json="[]",
        kind="trade",
    )
    good = Decision(
        trader_id=t.id,
        cycle=2,
        prompt_version="t",
        user_prompt="p",
        thought="看多",
        raw_response='{"thought":"看多"}',
        actions_json="[]",
        kind="predict",
    )
    mem = Memory(trader_id=t.id, kind="playbook", content="未成交剧本", source="working")
    fill = Fill(trader_id=t.id, symbol="BTCUSDT", side="long", action="open", qty=1, price=1, fee=0)
    db.add_all([junk, good, mem, fill])
    db.commit()
    jid, gid, mid, fid = junk.id, good.id, mem.id, fill.id
    try:
        out = purge_runtime_junk(db)
        assert out["decisions"] >= 1
        assert out["working_playbooks"] >= 1
        assert db.get(Decision, jid) is None
        assert db.get(Decision, gid) is not None
        assert db.get(Memory, mid) is None
        assert db.get(Fill, fid) is not None
    finally:
        leftover = db.get(Decision, gid)
        if leftover:
            db.delete(leftover)
        gone_fill = db.get(Fill, fid)
        if gone_fill:
            db.delete(gone_fill)
        db.commit()
        db.close()


def test_watchdog_ignores_last_session(monkeypatch, tmp_path):
    from app import ops

    monkeypatch.setattr(ops, "WATCHDOG_STATE", tmp_path / "w2.json")
    monkeypatch.setattr(ops, "event", lambda *a, **k: None)
    db = SessionLocal()
    t = get_or_create_trader(db)
    old_run, old_ts, old_since = t.running, t.last_cycle_at, t.running_since
    t.running = 1
    t.last_cycle_at = utcnow() - timedelta(minutes=40)
    t.running_since = utcnow()
    db.commit()
    try:
        r = check_cycle_watchdog(db)
        assert r["stale"] is False
    finally:
        t.running = old_run
        t.last_cycle_at = old_ts
        t.running_since = old_since
        db.commit()
        db.close()
