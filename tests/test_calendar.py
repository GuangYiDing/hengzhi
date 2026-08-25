"""宏观日历解析。"""

import json
from datetime import datetime, timezone

from app.calendar import parse_calendar_xml
from app.ingest import watch_label


SAMPLE = """<?xml version="1.0"?>
<weeklyevents>
  <event>
    <title>Core PCE Price Index m/m</title>
    <country>USD</country>
    <date>08-26-2026</date>
    <time>12:30pm</time>
    <impact>High</impact>
    <forecast>0.2%</forecast>
    <previous>0.3%</previous>
  </event>
  <event>
    <title>Existing Home Sales</title>
    <country>USD</country>
    <date>08-26-2026</date>
    <time>2:00pm</time>
    <impact>High</impact>
    <forecast></forecast>
    <previous></previous>
  </event>
  <event>
    <title>CPI m/m</title>
    <country>AUD</country>
    <date>08-26-2026</date>
    <time>1:30am</time>
    <impact>High</impact>
    <forecast></forecast>
    <previous></previous>
  </event>
  <event>
    <title>Core Retail Sales q/q</title>
    <country>NZD</country>
    <date>08-23-2026</date>
    <time>10:45pm</time>
    <impact>Low</impact>
    <forecast>0.3%</forecast>
    <previous>1.0%</previous>
  </event>
</weeklyevents>
"""


def test_keeps_usd_high_drops_aud():
    now = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)
    out = parse_calendar_xml(SAMPLE, now=now)
    titles = [e["title_cn"] for e in out["data"]["events"]]
    assert "核心PCE" in titles
    assert "CPI" not in titles  # AUD 被丢掉
    assert "本周无" not in out["text"]
    assert "核心PCE" in out["text"] or "PCE" in out["text"]


def test_rejects_html():
    now = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)
    try:
        parse_calendar_xml("<html><head></head></html>", now=now)
        assert False, "should fail"
    except ValueError as exc:
        assert "xml" in str(exc)


def test_empty_week():
    now = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)
    out = parse_calendar_xml("<weeklyevents></weeklyevents>", now=now)
    assert out["text"] == "本周无高影响 USD 数据"
    assert out["data"]["events"] == []


def test_nearby_macro_blackout(tmp_path):
    from app.calendar import nearby_macro, parse_calendar_xml

    now = datetime(2026, 8, 26, 16, 0, tzinfo=timezone.utc)
    parsed = parse_calendar_xml(SAMPLE, now=now)
    path = tmp_path / "c.json"
    path.write_text(
        json.dumps({"fetched_at": now.isoformat(), "backoff_until": None, "payload": parsed}, ensure_ascii=False),
        encoding="utf-8",
    )
    hit, why = nearby_macro(now=now, cache_path=path, hours_before=24, hours_after=1)
    assert hit
    assert "PCE" in why or "核心" in why


def test_nearby_macro_quiet_without_cache(tmp_path):
    from app.calendar import nearby_macro

    now = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)
    hit, why = nearby_macro(now=now, cache_path=tmp_path / "missing.json")
    assert hit is False
    assert why == ""


def test_watch_label_cal():
    assert "宏观" in watch_label("cal:核心PCE")


def test_429_uses_disk_and_stops_retry(tmp_path):
    from app.calendar import load_calendar, parse_calendar_xml

    path = tmp_path / "calendar_cache.json"
    now = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)
    good = parse_calendar_xml(SAMPLE, now=now)
    hits = {"n": 0}

    def getter(_url):
        hits["n"] += 1
        return 200, SAMPLE

    first = load_calendar(now=now, getter=getter, cache_path=path)
    assert first["ok"]
    assert hits["n"] == 1

    def boom(_url):
        hits["n"] += 1
        return 429, "denied"

    later = now.replace(hour=20)
    out = load_calendar(now=later, getter=boom, cache_path=path)
    assert out["ok"]
    assert out["data"].get("stale") is True
    assert "核心PCE" in (out.get("text") or "")
    assert hits["n"] == 2

    again = load_calendar(now=later, getter=boom, cache_path=path)
    assert again["ok"]
    assert hits["n"] == 2  # 冷却期内不再请求


def test_429_without_cache_does_not_raise(tmp_path):
    from app.calendar import load_calendar

    path = tmp_path / "calendar_cache.json"
    now = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)

    def boom(_url):
        return 429, "denied"

    out = load_calendar(now=now, getter=boom, cache_path=path)
    assert out["ok"] is False
    assert "限流" in (out.get("error") or out.get("text") or "")
    second = load_calendar(now=now, getter=lambda u: (_ for _ in ()).throw(RuntimeError("should not hit")), cache_path=path)
    assert second["ok"] is False
    assert "限流" in (second.get("error") or "")
