"""辅助决策数据：情绪、多空、主动买卖、市值占比、宏观日历。失败不阻断交易。"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Any

import httpx

from app.universe import active_symbols, fetch_workers

# 情绪/持仓结构取自主网公开接口，与测试网账户无关。
# 部分地区直连 fapi.binance.com 返回 451，优先走 www.binance.com。
FAPI_HOSTS = ("https://www.binance.com", "https://fapi.binance.com")
_TTL = 60.0
_CACHE: dict[str, tuple[float, dict]] = {}
_UA = {"User-Agent": "Hengzhi/1.0"}

_FNG_CN = {
    "Extreme Fear": "极度恐慌",
    "Fear": "恐慌",
    "Neutral": "中性",
    "Greed": "贪婪",
    "Extreme Greed": "极度贪婪",
}


def _cache_get(key: str) -> dict | None:
    """读短缓存。"""
    item = _CACHE.get(key)
    if not item:
        return None
    ts, val = item
    if time.time() - ts > _TTL:
        _CACHE.pop(key, None)
        return None
    return val


def _cache_set(key: str, val: dict) -> dict:
    """写短缓存。"""
    _CACHE[key] = (time.time(), val)
    return val


def _get_json(url: str, params: dict | None = None, timeout: float = 8.0) -> Any:
    """GET JSON。"""
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        r = client.get(url, params=params or {}, headers=_UA)
        r.raise_for_status()
        return r.json()


def _fapi_json(path: str, params: dict | None = None, timeout: float = 8.0) -> Any:
    """期货公开接口，451/403 时换备用域名。"""
    last: Exception | None = None
    for base in FAPI_HOSTS:
        try:
            return _get_json(base + path, params, timeout=timeout)
        except httpx.HTTPStatusError as exc:
            last = exc
            code = exc.response.status_code if exc.response is not None else 0
            if code in {403, 451}:
                continue
            raise
        except httpx.HTTPError as exc:
            last = exc
            continue
    if last:
        raise last
    raise RuntimeError("无可用期货公开域名")


def _n(v: object, digits: int = 4) -> str:
    """数字预览。"""
    try:
        n = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "n/a"
    return f"{n:.{digits}g}"


def format_fng(payload: dict) -> tuple[str, dict]:
    """把 Alternative.me 响应压成一行。"""
    data = (payload or {}).get("data") or []
    if not data:
        raise ValueError("empty fng")
    cur = data[0]
    raw = str(cur.get("value_classification") or "")
    label = _FNG_CN.get(raw, raw)
    text = f"{cur.get('value')}（{label}）"
    if len(data) > 1:
        prev = data[1]
        text += f" 前回={prev.get('value')}"
    meta = {
        "value": _to_float(cur.get("value")),
        "class": label,
        "class_en": raw,
    }
    return text, meta


def format_global_mcap(payload: dict) -> tuple[str, dict]:
    """CoinGecko global → BTC.D / USDT.D。"""
    d = (payload or {}).get("data") or payload or {}
    pct = d.get("market_cap_percentage") or {}
    btc = _to_float(pct.get("btc"))
    usdt = _to_float(pct.get("usdt"))
    chg = _to_float(d.get("market_cap_change_percentage_24h_usd"))
    parts = []
    if btc is not None:
        parts.append(f"BTC.D={btc:.2f}%")
    if usdt is not None:
        parts.append(f"USDT.D={usdt:.2f}%")
    if chg is not None:
        parts.append(f"总市值24h={chg:+.2f}%")
    if not parts:
        raise ValueError("empty global")
    return " ".join(parts), {"btc_d": btc, "usdt_d": usdt, "mcap_24h": chg}


def _to_float(v: object) -> float | None:
    """宽松转浮点。"""
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def fetch_fng() -> dict:
    """恐慌贪婪。"""
    hit = _cache_get("aux_fng")
    if hit:
        return hit
    payload = _get_json("https://api.alternative.me/fng/?limit=2")
    text, meta = format_fng(payload)
    return _cache_set("aux_fng", {"ok": True, "text": text, "data": meta, "error": None})


def fetch_mktcap() -> dict:
    """BTC/USDT 市值占比。"""
    hit = _cache_get("aux_mktcap")
    if hit:
        return hit
    payload = _get_json("https://api.coingecko.com/api/v3/global")
    text, meta = format_global_mcap(payload)
    return _cache_set("aux_mktcap", {"ok": True, "text": text, "data": meta, "error": None})


def fetch_ticker24() -> dict:
    """启用品种 24h 涨跌成交额，并附带未启用的高成交额候选。"""
    hit = _cache_get("aux_ticker24")
    if hit:
        return hit
    raw = _fapi_json("/fapi/v1/ticker/24hr")
    want = set(active_symbols())
    picked = {}
    parts = []
    others: list[tuple[float, str, float | None, float | None]] = []
    if isinstance(raw, dict):
        raw = [raw]
    for row in raw or []:
        sym = row.get("symbol")
        if not str(sym or "").endswith("USDT"):
            continue
        chg = _to_float(row.get("priceChangePercent"))
        qv = _to_float(row.get("quoteVolume"))
        if sym in want:
            picked[sym] = {"chg": chg, "quote_vol": qv}
            short = str(sym).replace("USDT", "")
            chg_s = f"{chg:+.2f}%" if chg is not None else "n/a"
            vol_s = f"{qv:.3g}" if qv is not None else "n/a"
            parts.append(f"{short} {chg_s} vol={vol_s}")
        else:
            others.append((float(qv or 0), str(sym), chg, qv))
    others.sort(key=lambda x: -x[0])
    picked["_hot"] = [{"id": s, "chg": c, "quote_vol": v} for _qv, s, c, v in others[:16]]
    if not parts:
        raise ValueError("ticker empty")
    text = " ".join(parts)
    return _cache_set("aux_ticker24", {"ok": True, "text": text, "data": picked, "error": None})


def _ratio_one(path: str, field: str, symbol: str) -> tuple[str, float | None]:
    """单币某比率。"""
    raw = _fapi_json(path, {"symbol": symbol, "period": "1h", "limit": 1})
    row = raw[-1] if isinstance(raw, list) and raw else (raw if isinstance(raw, dict) else {})
    val = _to_float(row.get(field))
    return symbol, val


def fetch_ratio(source_id: str, path: str, field: str) -> dict:
    """启用品种的多空/主动比。"""
    hit = _cache_get(source_id)
    if hit:
        return hit
    data: dict[str, float | None] = {}
    syms = list(active_symbols())
    with ThreadPoolExecutor(max_workers=fetch_workers(len(syms))) as pool:
        futs = [pool.submit(_ratio_one, path, field, sym) for sym in syms]
        for fut in futs:
            sym, val = fut.result()
            data[sym] = val
    parts = [f"{s.replace('USDT', '')}={_n(v)}" for s, v in data.items() if v is not None]
    if not parts:
        raise ValueError("ratio empty")
    return _cache_set(source_id, {"ok": True, "text": " ".join(parts), "data": data, "error": None})


def fetch_oi_hist() -> dict:
    """近几小时持仓量变化。"""
    hit = _cache_get("aux_oi_hist")
    if hit:
        return hit

    def one(sym: str) -> tuple[str, float | None]:
        raw = _fapi_json(
            "/futures/data/openInterestHist",
            {"symbol": sym, "period": "1h", "limit": 3},
        )
        if not isinstance(raw, list) or len(raw) < 2:
            return sym, None
        a = _to_float(raw[-1].get("sumOpenInterestValue") or raw[-1].get("sumOpenInterest"))
        b = _to_float(raw[0].get("sumOpenInterestValue") or raw[0].get("sumOpenInterest"))
        if a is None or b is None or not b:
            return sym, None
        return sym, (a - b) / b

    data: dict[str, float | None] = {}
    syms = list(active_symbols())
    with ThreadPoolExecutor(max_workers=fetch_workers(len(syms))) as pool:
        for fut in [pool.submit(one, s) for s in syms]:
            sym, val = fut.result()
            data[sym] = val
    parts = []
    for s, v in data.items():
        if v is None:
            continue
        parts.append(f"{s.replace('USDT', '')}={v:+.2%}")
    if not parts:
        raise ValueError("oi hist empty")
    return _cache_set("aux_oi_hist", {"ok": True, "text": " ".join(parts), "data": data, "error": None})


def fetch_depth() -> dict:
    """前 20 档买量占比。"""
    hit = _cache_get("aux_depth")
    if hit:
        return hit

    def one(sym: str) -> tuple[str, float | None]:
        raw = _fapi_json("/fapi/v1/depth", {"symbol": sym, "limit": 20})
        bids = sum(float(x[1]) for x in (raw.get("bids") or [])[:20])
        asks = sum(float(x[1]) for x in (raw.get("asks") or [])[:20])
        tot = bids + asks
        if tot <= 0:
            return sym, None
        return sym, bids / tot

    data: dict[str, float | None] = {}
    syms = list(active_symbols())
    with ThreadPoolExecutor(max_workers=fetch_workers(len(syms))) as pool:
        for fut in [pool.submit(one, s) for s in syms]:
            sym, val = fut.result()
            data[sym] = val
    parts = []
    for s, v in data.items():
        if v is None:
            continue
        tag = "买压" if v >= 0.55 else ("卖压" if v <= 0.45 else "均衡")
        parts.append(f"{s.replace('USDT', '')}={v:.2f}{tag}")
    if not parts:
        raise ValueError("depth empty")
    return _cache_set("aux_depth", {"ok": True, "text": " ".join(parts), "data": data, "error": None})


def fetch_calendar() -> dict:
    """本周 USD 高影响宏观。磁盘缓存 + 429 冷却，失败不连打。"""
    from app.calendar import load_calendar

    parsed = load_calendar()
    if parsed.get("ok"):
        return parsed
    raise ValueError(parsed.get("error") or parsed.get("text") or "calendar empty")


_HANDLERS = {
    "aux_fng": fetch_fng,
    "aux_mktcap": fetch_mktcap,
    "aux_ticker24": fetch_ticker24,
    "aux_ls_global": lambda: fetch_ratio(
        "aux_ls_global", "/futures/data/globalLongShortAccountRatio", "longShortRatio"
    ),
    "aux_ls_top_account": lambda: fetch_ratio(
        "aux_ls_top_account", "/futures/data/topLongShortAccountRatio", "longShortRatio"
    ),
    "aux_ls_top_position": lambda: fetch_ratio(
        "aux_ls_top_position", "/futures/data/topLongShortPositionRatio", "longShortRatio"
    ),
    "aux_taker": lambda: fetch_ratio(
        "aux_taker", "/futures/data/takerlongshortRatio", "buySellRatio"
    ),
    "aux_oi_hist": fetch_oi_hist,
    "aux_depth": fetch_depth,
    "aux_calendar": fetch_calendar,
}


def fetch_one(src: dict) -> dict:
    """拉一条辅助源，包一层 id/name。"""
    sid = src.get("id") or ""
    name = src.get("name") or sid
    fn = _HANDLERS.get(sid)
    try:
        if fn:
            out = dict(fn())
        elif src.get("url"):
            payload = _get_json(src["url"])
            out = {"ok": True, "text": str(payload)[:180], "data": payload if isinstance(payload, dict) else {}, "error": None}
        else:
            out = {"ok": False, "text": "", "data": {}, "error": "无抓取器"}
    except Exception as exc:  # noqa: BLE001
        out = {"ok": False, "text": "", "data": {}, "error": str(exc)[:200]}
    out["id"] = sid
    out["name"] = name
    return out


def probe_aux(src: dict) -> dict:
    """探活辅助源。"""
    item = fetch_one(src)
    return {
        "id": src.get("id"),
        "ok": bool(item.get("ok")),
        "status": 200 if item.get("ok") else 0,
        "bytes": len(str(item.get("text") or "")),
        "error": item.get("error"),
        "value": item.get("text") or None,
    }


def snapshot(enabled_only: bool = True) -> dict:
    """给弹窗和提示词用的辅助数据快照。"""
    from app.sources import enabled_sources, load_catalog

    rows = enabled_sources("aux") if enabled_only else [s for s in load_catalog() if (s.get("group") or "") == "aux"]
    items: list[dict] = []
    if not rows:
        return {"items": [], "ok_count": 0}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(fetch_one, s) for s in rows]
        done, not_done = wait(futs, timeout=14)
        for fut in done:
            try:
                items.append(fut.result())
            except Exception as exc:  # noqa: BLE001
                items.append({"ok": False, "error": str(exc)[:200], "text": "", "data": {}})
        for fut in not_done:
            items.append({"ok": False, "error": "超时", "text": "", "data": {}})
    # 保持目录顺序
    by_id = {it.get("id"): it for it in items if it.get("id")}
    ordered = []
    for s in rows:
        it = by_id.get(s.get("id"))
        if it:
            ordered.append(it)
    ok_count = sum(1 for x in ordered if x.get("ok"))
    return {"items": ordered, "ok_count": ok_count}


def inject_text() -> str:
    """压进决策提示的 AUX 块。"""
    snap = snapshot(enabled_only=True)
    lines = []
    for it in snap.get("items") or []:
        if it.get("ok") and it.get("text"):
            lines.append(f"- {it.get('name')}: {it.get('text')}")
        elif it.get("error"):
            lines.append(f"- {it.get('name')}: 失败 {it.get('error')}")
    return "\n".join(lines[:14])
