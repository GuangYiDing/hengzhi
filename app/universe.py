"""交易品种目录：自选 + AI 推荐/自由发挥。只允许币安 USDT-M。"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from app.config import DATA_DIR, settings

CATALOG = DATA_DIR / "universe.json"
MODES = ("locked", "recommend", "free")
# 每轮 AI 可加入的新币；启用总数不设 12 个上限。
MAX_AI_PER_CYCLE = 12
# 股票/贵金属永续不当加密货币自动候选；人工仍可从名单加入。
SKIP_THEMES = {
    "XAU",
    "XAG",
    "XPT",
    "XPD",
    "TSLA",
    "NVDA",
    "AAPL",
    "MSFT",
    "AMZN",
    "GOOG",
    "META",
    "COIN",
    "MSTR",
    "SKHYNIX",
    "SNDK",
    "INTC",
    "AMD",
    "BABA",
    "HOOD",
}
CORE = [
    {"id": "BTCUSDT", "name": "BTC", "enabled": True, "builtin": True, "source": "builtin", "reason": "市场锚，流动性最好，资金费和 BTC.D 的参照"},
    {"id": "ETHUSDT", "name": "ETH", "enabled": True, "builtin": True, "source": "builtin", "reason": "第二大币，和 BTC 相关但常有独立叙事"},
    {"id": "SOLUSDT", "name": "SOL", "enabled": True, "builtin": True, "source": "builtin", "reason": "高波动公链，成交活跃，适合做波段"},
    {"id": "BNBUSDT", "name": "BNB", "enabled": True, "builtin": True, "source": "builtin", "reason": "币安生态币，和交易所风险绑定"},
    {"id": "DOGEUSDT", "name": "DOGE", "enabled": True, "builtin": True, "source": "builtin", "reason": "迷因代表，情绪放大，波动大"},
    {"id": "XRPUSDT", "name": "XRP", "enabled": True, "builtin": True, "source": "builtin", "reason": "支付叙事，常跟监管消息走"},
]

_INFO_CACHE: tuple[float, set[str]] | None = None
_INFO_TTL = 600.0


def _empty_state() -> dict:
    """默认：内置六币起步，AI 推荐需确认。"""
    return {
        "mode": "recommend",
        "symbols": [dict(x) for x in CORE],
        "pending": [],
    }


def theme_blocked(symbol: str) -> bool:
    """黄金、个股永续不自动进交易名单。"""
    sid = normalize(symbol)
    if not sid:
        return False
    return sid.replace("USDT", "") in SKIP_THEMES


def fetch_workers(n: int | None = None) -> int:
    """按启用品种数开拉取线程，不再写死 6。"""
    k = int(n if n is not None else len(active_symbols()))
    return min(16, max(6, k))


def load_state() -> dict:
    """读目录。"""
    if CATALOG.exists():
        try:
            data = json.loads(CATALOG.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("symbols"):
                data.setdefault("mode", "recommend")
                data.setdefault("pending", [])
                changed = False
                if "max_symbols" in data:
                    data.pop("max_symbols", None)
                    changed = True
                if data["mode"] not in MODES:
                    data["mode"] = "recommend"
                by_core = {c["id"]: c for c in CORE}
                for s in data["symbols"]:
                    c = by_core.get(s.get("id"))
                    if not c:
                        continue
                    if not s.get("reason"):
                        s["reason"] = c["reason"]
                        changed = True
                    if s.get("builtin") and s.get("source") == "user":
                        s["source"] = "builtin"
                        changed = True
                kept_pending = []
                for p in data.get("pending") or []:
                    if not isinstance(p, dict):
                        continue
                    if theme_blocked(str(p.get("id") or "")):
                        changed = True
                        continue
                    kept_pending.append(p)
                if kept_pending != (data.get("pending") or []):
                    data["pending"] = kept_pending
                    changed = True
                if changed:
                    save_state(data)
                return data
        except json.JSONDecodeError:
            pass
    st = _empty_state()
    save_state(st)
    return st


def save_state(state: dict) -> None:
    """落盘。"""
    DATA_DIR.mkdir(exist_ok=True)
    CATALOG.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def active_symbols() -> tuple[str, ...]:
    """当前允许交易（已启用）的品种。"""
    st = load_state()
    out = [s["id"] for s in st.get("symbols") or [] if s.get("enabled") and s.get("id")]
    return tuple(out) if out else tuple(settings.universe)


def known_symbols() -> set[str]:
    """目录里出现过的，含关掉的和待确认的。"""
    st = load_state()
    ids = {s["id"] for s in st.get("symbols") or [] if s.get("id")}
    ids |= {p["id"] for p in st.get("pending") or [] if p.get("id")}
    return ids


def normalize(raw: str) -> str:
    """ADA / ada-usdt → ADAUSDT。"""
    s = re.sub(r"[^A-Za-z0-9]", "", raw or "").upper()
    if s.endswith("PERP"):
        s = s[:-4]
    if not s:
        return ""
    if not s.endswith("USDT"):
        s += "USDT"
    base = s[: -4]
    if not re.fullmatch(r"[A-Z0-9]{2,15}", base):
        return ""
    return s


def listed_perps() -> set[str]:
    """币安 USDT-M 永续名单，短缓存。"""
    global _INFO_CACHE
    now = time.time()
    if _INFO_CACHE and now - _INFO_CACHE[0] < _INFO_TTL:
        return _INFO_CACHE[1]
    from app.binance_client import BinanceClient

    try:
        info = BinanceClient().public("GET", "/fapi/v1/exchangeInfo")
    except Exception:
        if _INFO_CACHE:
            return _INFO_CACHE[1]
        return set(active_symbols())
    want = set()
    for row in info.get("symbols") or []:
        if row.get("contractType") == "PERPETUAL" and row.get("quoteAsset") == "USDT" and row.get("status") == "TRADING":
            want.add(str(row.get("symbol") or ""))
        elif row.get("quoteAsset") == "USDT" and str(row.get("symbol") or "").endswith("USDT"):
            if row.get("status") in {None, "TRADING"}:
                want.add(str(row["symbol"]))
    want = {x for x in want if x}
    _INFO_CACHE = (now, want)
    return want


def listed_catalog() -> list[dict]:
    """从币安拉可交易 USDT 永续，按 24h 成交额排序，给设置页挑选。"""
    listed = listed_perps()
    tickers: dict[str, dict] = {}
    try:
        from app.binance_client import BinanceClient

        raw = BinanceClient().public("GET", "/fapi/v1/ticker/24hr")
        if isinstance(raw, dict):
            raw = [raw]
        for row in raw or []:
            if not isinstance(row, dict):
                continue
            sym = row.get("symbol")
            if sym not in listed:
                continue
            tickers[sym] = {
                "chg": float(row.get("priceChangePercent") or 0),
                "quote_vol": float(row.get("quoteVolume") or 0),
                "last": float(row.get("lastPrice") or 0),
            }
    except Exception:
        tickers = {}
    rows = []
    for s in listed:
        t = tickers.get(s) or {}
        rows.append(
            {
                "id": s,
                "name": s.replace("USDT", ""),
                "chg": t.get("chg"),
                "quote_vol": t.get("quote_vol"),
                "last": t.get("last"),
            }
        )
    rows.sort(key=lambda x: float(x.get("quote_vol") or 0), reverse=True)
    return rows


def verify_perp(symbol: str) -> bool:
    """是否可交易的 USDT 永续。"""
    sym = normalize(symbol)
    if not sym:
        return False
    listed = listed_perps()
    if not listed:
        return True
    return sym in listed


def set_mode(mode: str) -> dict:
    """三种权限。"""
    st = load_state()
    if mode not in MODES:
        raise ValueError("mode 必须是 locked / recommend / free")
    st["mode"] = mode
    save_state(st)
    return st


def set_enabled(symbol: str, enabled: bool) -> dict:
    """开关自选。"""
    st = load_state()
    sid = normalize(symbol)
    for s in st["symbols"]:
        if s.get("id") == sid:
            s["enabled"] = bool(enabled)
    save_state(st)
    return st


def add_symbol(raw: str, source: str = "user", reason: str = "") -> dict:
    """人工加入。校验永续。"""
    sid = normalize(raw)
    if not sid:
        raise ValueError("品种代码无效")
    if not verify_perp(sid):
        raise ValueError(f"{sid} 不是可交易的 USDT 永续")
    st = load_state()
    if source == "ai" and theme_blocked(sid):
        raise ValueError(f"{sid} 是股票/贵金属永续，不自动加入")
    for s in st["symbols"]:
        if s.get("id") == sid:
            s["enabled"] = True
            save_state(st)
            return st
    st["symbols"].append(
        {
            "id": sid,
            "name": sid.replace("USDT", ""),
            "enabled": True,
            "builtin": False,
            "source": source,
            "reason": reason[:120],
        }
    )
    st["pending"] = [p for p in st.get("pending") or [] if p.get("id") != sid]
    save_state(st)
    return st


def remove_symbol(symbol: str) -> dict:
    """从目录拿掉（内置只关闭）。"""
    st = load_state()
    sid = normalize(symbol)
    keep = []
    for s in st["symbols"]:
        if s.get("id") != sid:
            keep.append(s)
        elif s.get("builtin"):
            s["enabled"] = False
            keep.append(s)
    st["symbols"] = keep
    save_state(st)
    return st


def accept_pending(symbol: str) -> dict:
    """采纳 AI 推荐。"""
    st = load_state()
    sid = normalize(symbol)
    item = next((p for p in st.get("pending") or [] if p.get("id") == sid), None)
    if not item:
        raise ValueError("没有这条推荐")
    return add_symbol(sid, source="ai", reason=str(item.get("reason") or ""))


def reject_pending(symbol: str) -> dict:
    """忽略推荐。"""
    st = load_state()
    sid = normalize(symbol)
    st["pending"] = [p for p in st.get("pending") or [] if p.get("id") != sid]
    save_state(st)
    return st


def accept_all_pending() -> dict:
    """把待确认推荐全部加入自选。"""
    st = load_state()
    ids = [p.get("id") for p in st.get("pending") or [] if p.get("id")]
    for sid in ids:
        try:
            accept_pending(sid)
        except ValueError:
            reject_pending(sid)
    return load_state()


def ai_pick() -> dict:
    """用户点「AI 帮我选」：根据成交额和新闻挑币，写入待确认。"""
    catalog = listed_catalog()[:80]
    enabled = list(active_symbols())
    news: list[dict] = []
    try:
        from app.db import SessionLocal
        from app.news import recent_for_api

        db = SessionLocal()
        try:
            news = [{"source": n.source, "title": n.title} for n in recent_for_api(db, 12)]
        finally:
            db.close()
    except Exception:
        news = []
    from app.llm import LLMError, complete_json

    try:
        data = complete_json(
            "You pick liquid Binance USDT-M perps for a small personal futures desk. "
            "Return JSON only: "
            '{"picks":[{"symbol":"XXXUSDT","reason":"中文短理由"}],"note":"..."} '
            "Pick 6 to 12 symbols from CANDIDATES only. Do not repeat ENABLED. "
            "Crypto perps only — no gold, silver, or single-stock tokens. "
            "Prefer high quote_vol, avoid illiquid names.",
            json.dumps({"enabled": enabled, "candidates": catalog, "news": news}, ensure_ascii=False)[:14000],
        )
    except LLMError as exc:
        raise ValueError(f"模型选币失败: {exc}") from exc
    applied = []
    for p in data.get("picks") or []:
        if not isinstance(p, dict):
            continue
        sid = normalize(str(p.get("symbol") or ""))
        reason = str(p.get("reason") or "")[:120]
        if not sid or sid in enabled:
            continue
        if theme_blocked(sid):
            continue
        if not verify_perp(sid):
            continue
        st = load_state()
        pending = st.setdefault("pending", [])
        if not any(x.get("id") == sid for x in pending):
            pending.append({"id": sid, "name": sid.replace("USDT", ""), "reason": reason, "source": "ai"})
            save_state(st)
        applied.append({"id": sid, "reason": reason})
    if not applied:
        raise ValueError(str(data.get("note") or "模型没有给出新的可加品种"))
    return {"catalog": load_state(), "picks": applied, "note": str(data.get("note") or "")}


def apply_ai_ops(ops: list[dict]) -> list[dict]:
    """消化模型的 universe_ops。按当前权限落地。"""
    st = load_state()
    mode = st.get("mode") or "locked"
    applied: list[dict] = []
    if mode == "locked":
        return [{"op": "ignored", "reason": "仅自选，AI 不能加币"}] if ops else []
    n = 0
    for op in ops or []:
        if n >= MAX_AI_PER_CYCLE:
            break
        if not isinstance(op, dict):
            continue
        kind = str(op.get("op") or "suggest")
        sid = normalize(str(op.get("symbol") or ""))
        reason = str(op.get("reason") or "")[:120]
        if not sid:
            continue
        if sid in {s.get("id") for s in st.get("symbols") or []}:
            continue
        if theme_blocked(sid):
            applied.append({"op": "reject", "id": sid, "reason": "股票/贵金属不自动加入"})
            continue
        if not verify_perp(sid):
            applied.append({"op": "reject", "id": sid, "reason": "非 USDT 永续或不存在"})
            continue
        n += 1
        if mode == "free" and kind in {"add", "suggest"}:
            try:
                add_symbol(sid, source="ai", reason=reason)
                applied.append({"op": "add", "id": sid, "reason": reason})
            except ValueError as exc:
                applied.append({"op": "reject", "id": sid, "reason": str(exc)})
        else:
            pending = st.setdefault("pending", [])
            if not any(p.get("id") == sid for p in pending):
                pending.append({"id": sid, "name": sid.replace("USDT", ""), "reason": reason, "source": "ai"})
                save_state(st)
            applied.append({"op": "pending", "id": sid, "reason": reason})
        st = load_state()
    return applied
