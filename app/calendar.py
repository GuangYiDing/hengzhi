"""宏观日历：Forex Factory 本周 XML，筛 USD 高影响（FOMC/CPI/非农/PCE）。"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from app.config import DATA_DIR

CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.xml"
CACHE_PATH = DATA_DIR / "calendar_cache.json"
SUCCESS_TTL = 6 * 3600
BACKOFF = 45 * 60

_ET = ZoneInfo("America/New_York")
_CN = ZoneInfo("Asia/Shanghai")

# 标题关键词：美国宏观，加密会跟。
_KEYS = (
    "fomc",
    "cpi",
    "nfp",
    "non-farm",
    "nonfarm",
    "payroll",
    "pce",
    "powell",
    "rate decision",
    "interest rate",
    "unemployment",
    "fed ",
    "federal reserve",
)

_TITLE_CN = (
    ("non-farm employment", "非农"),
    ("nonfarm payroll", "非农"),
    ("core pce", "核心PCE"),
    ("pce price", "PCE"),
    ("core cpi", "核心CPI"),
    ("cpi", "CPI"),
    ("fomc statement", "FOMC声明"),
    ("fomc minutes", "FOMC纪要"),
    ("fomc", "FOMC"),
    ("fed chair powell", "鲍威尔讲话"),
    ("powell", "鲍威尔"),
    ("unemployment claims", "初请失业金"),
    ("unemployment rate", "失业率"),
    ("interest rate decision", "利率决议"),
    ("federal funds", "联邦基金利率"),
)


def parse_calendar_xml(xml_text: str, now: datetime | None = None) -> dict:
    """解析周历，只留 USD 高影响和宏观关键词。"""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if "<weeklyevents" not in xml_text:
        raise ValueError("not calendar xml")
    cleaned = re.sub(r"&(?!(?:[a-zA-Z]+|#\d+|#x[0-9a-fA-F]+);)", "&amp;", xml_text)
    root = ET.fromstring(cleaned)
    events = []
    for el in root.findall(".//event"):
        ev = _one(el, now)
        if ev:
            events.append(ev)
    events.sort(key=lambda x: x["ts"] or "")
    return _pack(events, now)


_BLACKOUT_KEYS = (
    "fomc",
    "非农",
    "cpi",
    "pce",
    "鲍威尔",
    "利率",
    "nfp",
    "payroll",
    "powell",
    "rate decision",
)


def nearby_macro(
    now: datetime | None = None,
    cache_path: Path | None = None,
    hours_before: float | None = None,
    hours_after: float | None = None,
) -> tuple[bool, str]:
    """高影响宏观前后是否禁止开仓。只读磁盘缓存，不打网。"""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    before = settings_before() if hours_before is None else hours_before
    after = settings_after() if hours_after is None else hours_after
    cached = _read_cache(cache_path or CACHE_PATH)
    payload = cached.get("payload") if isinstance(cached, dict) else None
    events = []
    if isinstance(payload, dict):
        events = (payload.get("data") or {}).get("events") or []
    for raw in events:
        if not isinstance(raw, dict):
            continue
        blob = f"{raw.get('title_cn') or ''} {raw.get('title') or ''}".lower()
        if not any(k.lower() in blob for k in _BLACKOUT_KEYS):
            continue
        ts = _parse_iso(raw.get("ts"))
        if not ts:
            continue
        hours = (ts - now).total_seconds() / 3600.0
        if -after <= hours <= before:
            name = str(raw.get("title_cn") or raw.get("title") or "宏观")
            if hours >= 0:
                return True, f"{name} {hours:.1f}h 后公布"
            return True, f"{name} 已公布 {abs(hours):.1f}h"
    return False, ""


def settings_before() -> float:
    """开仓禁窗：公布前几小时。"""
    from app.config import settings

    return float(settings.blackout_hours_before)


def settings_after() -> float:
    """开仓禁窗：公布后几小时。"""
    from app.config import settings

    return float(settings.blackout_hours_after)


def load_calendar(now: datetime | None = None, getter=None, cache_path: Path | None = None) -> dict:
    """拉周历。成功缓存 6 小时；429 用磁盘旧数据并冷却 45 分钟，不再连打。"""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    path = cache_path or CACHE_PATH
    cached = _read_cache(path)
    if cached:
        until = _parse_iso(cached.get("backoff_until"))
        fetched = _parse_iso(cached.get("fetched_at"))
        payload = cached.get("payload") if isinstance(cached.get("payload"), dict) else None
        if until and until > now:
            if payload:
                return _stamp_stale(payload, now, "日历源限流，用本地缓存")
            return {
                "ok": False,
                "text": "日历源限流，已暂停请求。非农多为每月第一个周五美东 8:30。",
                "data": {"soon": False, "next": None, "next_hours": None, "events": [], "stale": True},
                "error": "日历源限流，已暂停请求",
            }
        if (
            fetched
            and payload
            and (now - fetched).total_seconds() < SUCCESS_TTL
            and not cached.get("backoff_until")
        ):
            return _refresh_hours(payload, now)
    try:
        get = getter or _http_get
        status, body = get(CALENDAR_URL)
    except Exception as exc:  # noqa: BLE001
        return _fail_or_stale(cached, now, path, f"日历请求失败: {exc}"[:180])
    if status == 429:
        _write_cache(path, cached, now, backoff=True, payload=(cached or {}).get("payload"))
        return _fail_or_stale(cached, now, path, "日历源限流，已暂停请求")
    if status >= 400:
        return _fail_or_stale(cached, now, path, f"日历源 HTTP {status}")
    try:
        parsed = parse_calendar_xml(body or "", now=now)
    except Exception as exc:  # noqa: BLE001
        return _fail_or_stale(cached, now, path, f"日历解析失败: {exc}"[:160])
    _write_cache(path, None, now, backoff=False, payload=parsed)
    parsed["data"] = {**(parsed.get("data") or {}), "stale": False}
    return parsed


def _http_get(url: str) -> tuple[int, str]:
    """一次 GET，429 不抛。"""
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Hengzhi/1.0",
        "Accept": "application/xml,text/xml;q=0.9,*/*;q=0.5",
    }
    with httpx.Client(timeout=12.0, follow_redirects=True) as client:
        r = client.get(url, headers=headers)
        return r.status_code, r.text or ""


def _fail_or_stale(cached: dict | None, now: datetime, path: Path, err: str) -> dict:
    """有旧数据就继续用。"""
    payload = (cached or {}).get("payload") if cached else None
    if isinstance(payload, dict) and (payload.get("data") or {}).get("events") is not None:
        _write_cache(path, cached, now, backoff=True, payload=payload)
        return _stamp_stale(payload, now, err)
    _write_cache(path, cached, now, backoff=True, payload=None)
    return {
        "ok": False,
        "text": err + "。非农多为每月第一个周五美东 8:30。",
        "data": {"soon": False, "next": None, "next_hours": None, "events": [], "stale": True},
        "error": err,
    }


def _stamp_stale(payload: dict, now: datetime, note: str) -> dict:
    """旧事件按当前时间重算倒计时。"""
    refreshed = _refresh_hours(payload, now)
    text = refreshed.get("text") or ""
    if note and "缓存" not in text and "限流" not in text:
        refreshed["text"] = (text + "（" + note + "）")[:240]
    refreshed["ok"] = True
    refreshed["error"] = note
    refreshed.setdefault("data", {})["stale"] = True
    return refreshed


def _refresh_hours(payload: dict, now: datetime) -> dict:
    """缓存里的 hours 会过期，用 ts 重算。"""
    data = dict(payload.get("data") or {})
    events = []
    for raw in data.get("events") or []:
        if not isinstance(raw, dict):
            continue
        ev = dict(raw)
        ts = _parse_iso(ev.get("ts"))
        if ts:
            hours = (ts - now).total_seconds() / 3600.0
            ev["hours"] = round(hours, 2)
            if hours < -12:
                continue
        events.append(ev)
    events.sort(key=lambda x: x.get("ts") or "")
    packed = _pack(events, now)
    packed["error"] = payload.get("error")
    return packed


def _pack(events: list[dict], now: datetime) -> dict:
    """统一打包。"""
    upcoming = [e for e in events if e.get("hours") is None or e["hours"] >= -1]
    soon = [e for e in upcoming if e.get("hours") is not None and 0 <= e["hours"] <= 24]
    text = _format(upcoming[:5], soon)
    return {
        "ok": True,
        "text": text,
        "data": {
            "soon": bool(soon),
            "next": (upcoming[0]["title_cn"] if upcoming else None),
            "next_hours": upcoming[0].get("hours") if upcoming else None,
            "events": upcoming[:8],
        },
        "error": None,
    }


def _read_cache(path: Path) -> dict | None:
    """读磁盘缓存。"""
    try:
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _write_cache(path: Path, old: dict | None, now: datetime, *, backoff: bool, payload: dict | None) -> None:
    """写磁盘。backoff 时保留旧 payload。"""
    fetched = now.isoformat()
    if old and old.get("fetched_at") and payload and backoff:
        fetched = old.get("fetched_at") or fetched
    body = {
        "fetched_at": fetched,
        "backoff_until": (now + timedelta(seconds=BACKOFF)).isoformat() if backoff else None,
        "payload": payload if payload is not None else (old or {}).get("payload"),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    except OSError:
        return


def _parse_iso(raw) -> datetime | None:
    """ISO 时间。"""
    if not raw:
        return None
    try:
        ts = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts



def _one(el, now: datetime) -> dict | None:
    """单条。"""
    title = (el.findtext("title") or "").strip()
    country = (el.findtext("country") or "").strip().upper()
    impact = (el.findtext("impact") or "").strip()
    if country != "USD":
        return None
    low = title.lower()
    hit = any(k in low for k in _KEYS)
    if impact == "High":
        pass
    elif impact == "Medium" and hit:
        pass
    else:
        return None
    ts = _parse_when(el.findtext("date") or "", el.findtext("time") or "")
    hours = None
    if ts:
        hours = (ts - now).total_seconds() / 3600.0
        if hours < -12:
            return None
    cn = _cn_title(title)
    return {
        "title": title,
        "title_cn": cn,
        "country": country,
        "impact": impact,
        "ts": ts.isoformat() if ts else None,
        "hours": round(hours, 2) if hours is not None else None,
        "forecast": (el.findtext("forecast") or "").strip() or None,
        "previous": (el.findtext("previous") or "").strip() or None,
        "url": (el.findtext("url") or "").strip() or None,
    }


def _parse_when(date_s: str, time_s: str) -> datetime | None:
    """FF 日期+时间按美东。"""
    date_s = (date_s or "").strip()
    time_s = (time_s or "").strip()
    if not date_s:
        return None
    try:
        d = datetime.strptime(date_s, "%m-%d-%Y")
    except ValueError:
        return None
    tl = time_s.lower().replace(" ", "")
    if not tl or tl in {"tentative", "allday", "all-day"}:
        return datetime(d.year, d.month, d.day, 0, 0, tzinfo=_ET).astimezone(timezone.utc)
    try:
        t = datetime.strptime(tl, "%I:%M%p")
    except ValueError:
        return datetime(d.year, d.month, d.day, 0, 0, tzinfo=_ET).astimezone(timezone.utc)
    local = datetime(d.year, d.month, d.day, t.hour, t.minute, tzinfo=_ET)
    return local.astimezone(timezone.utc)


def _cn_title(title: str) -> str:
    """英文标题缩成中文标签。"""
    low = title.lower()
    for en, cn in _TITLE_CN:
        if en in low:
            return cn
    return title


def _format(upcoming: list[dict], soon: list[dict]) -> str:
    """压成一行给 BRIEF / 看板。"""
    if not upcoming:
        return "本周无高影响 USD 数据"
    bits = []
    if soon:
        e = soon[0]
        h = e.get("hours")
        when = f"{h:.0f}h" if h is not None else ""
        bits.append(f"即将{when} {e['title_cn']}")
        bits.append(_stamp(e))
        extra = _nums(e)
        if extra:
            bits.append(extra)
    else:
        e = upcoming[0]
        bits.append(f"下一项 {e['title_cn']}")
        bits.append(_stamp(e))
        extra = _nums(e)
        if extra:
            bits.append(extra)
    rest = [x["title_cn"] for x in upcoming[1:3]]
    if rest:
        bits.append("本周还有 " + "、".join(rest))
    return " ".join(bits)


def _stamp(e: dict) -> str:
    """UTC / 北京。"""
    raw = e.get("ts")
    if not raw:
        return ""
    try:
        ts = datetime.fromisoformat(raw)
    except ValueError:
        return ""
    utc = ts.astimezone(timezone.utc).strftime("%m-%d %H:%M UTC")
    bj = ts.astimezone(_CN).strftime("%m-%d %H:%M 北京")
    return f"{utc} / {bj}"


def _nums(e: dict) -> str:
    """预期/前值。"""
    parts = []
    if e.get("forecast"):
        parts.append(f"预期{e['forecast']}")
    if e.get("previous"):
        parts.append(f"前值{e['previous']}")
    return " ".join(parts)
