"""行情与指标。K 线必须与当前网络（测试网/正式网）同一 host。"""

from __future__ import annotations

import math
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed

from app.binance_client import BinanceClient, BinanceError
from app.config import settings
from app.universe import active_symbols, fetch_workers, known_symbols, verify_perp
from app.schemas import Bar, IndicatorSet, SymbolMarket

# 进程内短缓存，避免一轮里重复打 18 次。
_CACHE: OrderedDict[str, tuple[float, object]] = OrderedDict()
_TTL = 25.0


def _cache_get(key: str):
    """读缓存。"""
    item = _CACHE.get(key)
    if not item:
        return None
    ts, val = item
    if time.time() - ts > _TTL:
        _CACHE.pop(key, None)
        return None
    return val


def _cache_set(key: str, val: object) -> None:
    """写缓存。"""
    _CACHE[key] = (time.time(), val)
    while len(_CACHE) > 64:
        _CACHE.popitem(last=False)


def ema(values: list[float], period: int) -> list[float]:
    """指数均线。"""
    if not values:
        return []
    k = 2 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def rsi(values: list[float], period: int = 14) -> float | None:
    """Wilder RSI。序列不够返回 None。"""
    if len(values) < period + 1:
        return None
    gains = []
    losses = []
    for i in range(1, len(values)):
        d = values[i] - values[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
    if avg_l == 0:
        return 100.0
    rs = avg_g / avg_l
    return 100 - (100 / (1 + rs))


def macd_parts(values: list[float]) -> tuple[float | None, float | None]:
    """MACD 柱与信号线（12/26/9）。"""
    if len(values) < 26:
        return None, None
    ema12 = ema(values, 12)
    ema26 = ema(values, 26)
    dif = [a - b for a, b in zip(ema12, ema26)]
    dea = ema(dif, 9)
    return dif[-1] - dea[-1], dea[-1]


def macd_hist(values: list[float]) -> float | None:
    """MACD 柱（12/26/9）。"""
    hist, _sig = macd_parts(values)
    return hist


def atr(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> float | None:
    """ATR。"""
    if len(closes) < period + 1:
        return None
    trs = []
    for i in range(1, len(closes)):
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        trs.append(tr)
    if len(trs) < period:
        return None
    val = sum(trs[:period]) / period
    for x in trs[period:]:
        val = (val * (period - 1) + x) / period
    return val


def sma(values: list[float], period: int) -> float | None:
    """简单均线。"""
    if len(values) < period or period <= 0:
        return None
    return sum(values[-period:]) / period


def roc(values: list[float], period: int = 10) -> float | None:
    """变动率 %。"""
    if len(values) < period + 1:
        return None
    base = values[-1 - period]
    if not base:
        return None
    return (values[-1] - base) / base * 100.0


def stoch_k(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> float | None:
    """随机指标 %K。"""
    if len(closes) < period:
        return None
    hh = max(highs[-period:])
    ll = min(lows[-period:])
    if hh == ll:
        return 50.0
    return (closes[-1] - ll) / (hh - ll) * 100.0


def bollinger(values: list[float], period: int = 20, k: float = 2.0) -> tuple[float | None, float | None]:
    """布林带宽度与 %B。"""
    if len(values) < period:
        return None, None
    window = values[-period:]
    mid = sum(window) / period
    var = sum((x - mid) ** 2 for x in window) / period
    std = math.sqrt(var)
    width = (2 * k * std) / mid if mid else None
    upper = mid + k * std
    lower = mid - k * std
    if upper == lower:
        pctb = 0.5
    else:
        pctb = (values[-1] - lower) / (upper - lower)
    return width, pctb


def obv(closes: list[float], volumes: list[float]) -> float | None:
    """能量潮。"""
    if len(closes) < 2 or len(closes) != len(volumes):
        return None
    val = 0.0
    for i in range(1, len(closes)):
        if closes[i] > closes[i - 1]:
            val += volumes[i]
        elif closes[i] < closes[i - 1]:
            val -= volumes[i]
    return val


def vol_ratio(volumes: list[float], period: int = 20) -> float | None:
    """当前量 / 均量。"""
    if len(volumes) < period:
        return None
    avg = sum(volumes[-period:]) / period
    if not avg:
        return None
    return volumes[-1] / avg


def vwap_dev(highs: list[float], lows: list[float], closes: list[float], volumes: list[float]) -> float | None:
    """收盘相对 VWAP 的偏离。"""
    if not closes or len(closes) != len(volumes):
        return None
    num = 0.0
    den = 0.0
    for h, l, c, v in zip(highs, lows, closes, volumes):
        num += ((h + l + c) / 3.0) * v
        den += v
    if not den:
        return None
    vw = num / den
    if not vw:
        return None
    return (closes[-1] - vw) / vw


# 复用 Hyper-Alpha-Arena 因子库、用本地 K 线算的部分。
EXTRA_FIELDS = {
    "factor_rsi7": "rsi7",
    "factor_sma20": "sma20",
    "factor_roc10": "roc10",
    "factor_stoch": "stoch_k",
    "factor_macd_signal": "macd_signal",
    "factor_boll_width": "boll_width",
    "factor_boll_pctb": "boll_pctb",
    "factor_obv": "obv",
    "factor_vol_ratio": "vol_ratio",
    "factor_vwap": "vwap_dev",
}


def extra_map(ind: IndicatorSet | None) -> dict[str, float | None]:
    """HAA 复用因子 → 字段。"""
    if not ind:
        return {v: None for v in EXTRA_FIELDS.values()}
    return {field: getattr(ind, field) for field in EXTRA_FIELDS.values()}


def _klines_to_series(
    raw: list[list],
) -> tuple[list[float], list[float], list[float], list[float], list[float], list[Bar]]:
    """拆 OHLCV。"""
    opens, highs, lows, closes, volumes = [], [], [], [], []
    bars: list[Bar] = []
    for row in raw:
        o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
        v = float(row[5]) if len(row) > 5 else 0.0
        opens.append(o)
        highs.append(h)
        lows.append(l)
        closes.append(c)
        volumes.append(v)
        bars.append(
            Bar(
                open=o,
                high=h,
                low=l,
                close=c,
                volume=v,
                open_time=int(row[0]),
            )
        )
    return opens, highs, lows, closes, volumes, bars


def indicators_from_klines(raw: list[list]) -> IndicatorSet:
    """由原始 kline 算一套指标。"""
    _o, highs, lows, closes, volumes, bars = _klines_to_series(raw)
    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    hist, signal = macd_parts(closes)
    width, pctb = bollinger(closes)
    return IndicatorSet(
        ema20=e20[-1] if e20 else None,
        ema50=e50[-1] if e50 else None,
        rsi=rsi(closes, 14),
        macd_hist=hist,
        atr=atr(highs, lows, closes, 14),
        rsi7=rsi(closes, 7),
        sma20=sma(closes, 20),
        roc10=roc(closes, 10),
        stoch_k=stoch_k(highs, lows, closes, 14),
        macd_signal=signal,
        boll_width=width,
        boll_pctb=pctb,
        obv=obv(closes, volumes),
        vol_ratio=vol_ratio(volumes, 20),
        vwap_dev=vwap_dev(highs, lows, closes, volumes),
        bar=bars[-1] if bars else None,
    )


def fetch_chart(symbol: str, interval: str = "15m", limit: int = 80) -> dict:
    """单币 K 线 + 因子，给图表用。"""
    symbol = symbol.upper()
    if symbol not in known_symbols() and not verify_perp(symbol):
        raise BinanceError(f"不在交易品种: {symbol}")
    if interval not in {"5m", "15m", "1h", "4h", "1d"}:
        interval = "15m"
    client = BinanceClient()
    raw = client.klines(symbol, interval, limit)
    ind = indicators_from_klines(raw)
    bars = []
    for row in raw:
        bars.append(
            {
                "time": int(row[0]) // 1000,
                "open": float(row[1]),
                "high": float(row[2]),
                "low": float(row[3]),
                "close": float(row[4]),
                "volume": float(row[5]),
            }
        )
    prem = {}
    try:
        prem = client.premium(symbol) or {}
    except Exception:
        prem = {}
    oi = None
    try:
        oi = float((client.open_interest(symbol) or {}).get("openInterest") or 0)
    except Exception:
        oi = None
    rsi_v = ind.rsi
    fund = float(prem["lastFundingRate"]) if prem.get("lastFundingRate") is not None else None
    return {
        "symbol": symbol,
        "interval": interval,
        "bars": bars,
        "factors": [
            {"name": "RSI(14)", "value": rsi_v, "hint": _rsi_hint(rsi_v)},
            {"name": "RSI(7)", "value": ind.rsi7, "hint": _rsi_hint(ind.rsi7)},
            {"name": "MACD柱", "value": ind.macd_hist, "hint": "动能方向"},
            {"name": "EMA20", "value": ind.ema20, "hint": "短趋势"},
            {"name": "EMA50", "value": ind.ema50, "hint": "中趋势"},
            {"name": "ATR(14)", "value": ind.atr, "hint": "波动"},
            {"name": "ROC(10)", "value": ind.roc10, "hint": "10根涨跌%"},
            {"name": "Stoch %K", "value": ind.stoch_k, "hint": _rsi_hint(ind.stoch_k)},
            {"name": "布林 %B", "value": ind.boll_pctb, "hint": _pctb_hint(ind.boll_pctb)},
            {"name": "布林宽度", "value": ind.boll_width, "hint": "波动扩张"},
            {"name": "量比", "value": ind.vol_ratio, "hint": "量能"},
            {"name": "VWAP偏离", "value": ind.vwap_dev, "hint": "相对均价"},
            {"name": "资金费率", "value": fund, "hint": _fund_hint(fund)},
            {"name": "持仓量 OI", "value": oi, "hint": "拥挤度"},
            {"name": "标记价", "value": float(prem.get("markPrice") or (bars[-1]["close"] if bars else 0)), "hint": "成交参考"},
        ],
    }


def _rsi_hint(v: float | None) -> str:
    """RSI 解读。"""
    if v is None:
        return "n/a"
    if v >= 70:
        return "超买"
    if v <= 30:
        return "超卖"
    return "中性"


def _fund_hint(v: float | None) -> str:
    """资金费解读。"""
    if v is None:
        return "n/a"
    if v >= 0.0003:
        return "多头拥挤"
    if v <= -0.0003:
        return "空头拥挤"
    return "正常"


def _pctb_hint(v: float | None) -> str:
    """布林 %B 解读。"""
    if v is None:
        return "n/a"
    if v >= 1:
        return "上轨外"
    if v <= 0:
        return "下轨外"
    return "带内"


def factor_matrix() -> list[dict]:
    """全市场因子表。"""
    markets = fetch_universe()
    rows = []
    for sym, m in markets.items():
        i15 = m.by_interval.get("15m")
        rsi_v = i15.rsi if i15 else None
        rows.append(
            {
                "symbol": sym,
                "mark": m.mark,
                "rsi": rsi_v,
                "rsi_hint": _rsi_hint(rsi_v),
                "macd": i15.macd_hist if i15 else None,
                "ema20": i15.ema20 if i15 else None,
                "ema50": i15.ema50 if i15 else None,
                "atr": i15.atr if i15 else None,
                "funding": m.funding,
                "funding_hint": _fund_hint(m.funding),
                "oi": m.oi,
                "long_short": m.long_short,
                "index": m.index,
                "basis": (m.mark - m.index) / m.index if m.mark and m.index else None,
                **extra_map(i15),
            }
        )
    return rows


def fetch_strip() -> dict[str, dict]:
    """总览用轻量行情：标记价 + 15m RSI，并行拉取。"""
    client = BinanceClient()
    ck = f"strip:{client.base}"
    hit = _cache_get(ck)
    if isinstance(hit, dict) and hit:
        return hit
    prem_map: dict[str, dict] = {}
    try:
        raw = client.premium(None)
        rows = raw if isinstance(raw, list) else [raw]
        want = set(active_symbols())
        for row in rows:
            if isinstance(row, dict) and row.get("symbol") in want:
                prem_map[row["symbol"]] = row
    except Exception:
        prem_map = {}

    def one(sym: str) -> tuple[str, dict]:
        prem = prem_map.get(sym)
        if not prem:
            prem = client.premium(sym) or {}
        mark = float(prem.get("markPrice") or prem.get("price") or 0)
        fund = float(prem["lastFundingRate"]) if prem.get("lastFundingRate") is not None else None
        rsi_v = None
        ema20 = None
        macd = None
        extras: dict[str, float | None] = {}
        try:
            kl = client.klines(sym, "15m", settings.kline_limit)
            ind = indicators_from_klines(kl)
            rsi_v = ind.rsi
            ema20 = ind.ema20
            macd = ind.macd_hist
            extras = extra_map(ind)
            extras["ema50"] = ind.ema50
            extras["atr"] = ind.atr
        except Exception:
            extras = {}
        idx = float(prem["indexPrice"]) if prem.get("indexPrice") else None
        basis = (mark - idx) / idx if mark and idx else None
        return sym, {
            "mark": mark,
            "funding": fund,
            "oi": None,
            "rsi15": rsi_v,
            "rsi": rsi_v,
            "rsi_hint": _rsi_hint(rsi_v),
            "macd": macd,
            "ema20": ema20,
            "rsi1h": None,
            "index": idx,
            "basis": basis,
            "long_short": None,
            **extras,
        }

    out: dict[str, dict] = {}
    errors: list[str] = []
    syms = list(active_symbols())
    with ThreadPoolExecutor(max_workers=fetch_workers(len(syms))) as pool:
        futs = {pool.submit(one, s): s for s in syms}
        for fut in as_completed(futs):
            sym = futs[fut]
            try:
                name, row = fut.result()
                if row.get("mark"):
                    out[name] = row
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{sym}: {exc}")
    if not out:
        raise BinanceError("行情不足：" + "; ".join(errors[:4] or ["无标记价"]))
    ordered = {s: out[s] for s in active_symbols() if s in out}
    _cache_set(ck, ordered)
    return ordered


def fetch_universe(client: BinanceClient | None = None) -> dict[str, SymbolMarket]:
    """拉齐当前启用品种行情。个别失败不挡其余。"""
    client = client or BinanceClient()
    out: dict[str, SymbolMarket] = {}
    errors: list[str] = []
    syms = list(active_symbols())
    with ThreadPoolExecutor(max_workers=fetch_workers(len(syms))) as pool:
        futs = {pool.submit(_fetch_one, client, s): s for s in syms}
        for fut in as_completed(futs):
            sym = futs[fut]
            try:
                out[sym] = fut.result()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{sym}: {exc}")
    if not out:
        raise BinanceError("行情不足：" + "; ".join(errors[:4] or ["无标记价"]))
    return {s: out[s] for s in syms if s in out}


def _fetch_one(client: BinanceClient, symbol: str) -> SymbolMarket:
    """单币：premium + 三周期 K 线 + 可选 OI。"""
    ck = f"{client.base}:{symbol}"
    hit = _cache_get(ck)
    if isinstance(hit, SymbolMarket):
        return hit
    prem = client.premium(symbol)
    mark = float(prem.get("markPrice") or prem.get("price") or 0)
    idx = float(prem["indexPrice"]) if prem.get("indexPrice") else None
    funding = float(prem["lastFundingRate"]) if prem.get("lastFundingRate") is not None else None
    nxt = int(prem["nextFundingTime"]) if prem.get("nextFundingTime") else None
    by_i: dict[str, IndicatorSet] = {}
    closes_15: list[float] = []
    for interval in settings.intervals:
        raw = client.klines(symbol, interval, settings.kline_limit)
        ind = indicators_from_klines(raw)
        by_i[interval] = ind
        if interval == "15m":
            closes_15 = [float(r[4]) for r in raw[-12:]]
    oi = None
    ls = None
    try:
        oi_raw = client.open_interest(symbol)
        oi = float(oi_raw.get("openInterest") or 0)
    except Exception:
        oi = None
    try:
        ls_raw = client.long_short(symbol)
        if isinstance(ls_raw, list) and ls_raw:
            ls = float(ls_raw[-1].get("longShortRatio") or 0)
    except Exception:
        ls = None
    sm = SymbolMarket(
        symbol=symbol,
        mark=mark,
        index=idx,
        funding=funding,
        next_funding=nxt,
        oi=oi,
        long_short=ls,
        by_interval=by_i,
        closes_15m=closes_15,
    )
    _cache_set(ck, sm)
    return sm


def factor_probe_values() -> dict[str, dict[str, float | None]]:
    """探活用：每个因子在启用品种上的 15m 快照。"""
    markets = fetch_universe()
    keys = (
        "factor_rsi",
        "factor_macd",
        "factor_ema20",
        "factor_ema50",
        "factor_atr",
        "factor_funding",
        "factor_oi",
        "factor_ls",
        "factor_basis",
        *EXTRA_FIELDS.keys(),
    )
    out: dict[str, dict[str, float | None]] = {k: {} for k in keys}
    for sym, m in markets.items():
        i15 = m.by_interval.get("15m")
        out["factor_rsi"][sym] = i15.rsi if i15 else None
        out["factor_macd"][sym] = i15.macd_hist if i15 else None
        out["factor_ema20"][sym] = i15.ema20 if i15 else None
        out["factor_ema50"][sym] = i15.ema50 if i15 else None
        out["factor_atr"][sym] = i15.atr if i15 else None
        out["factor_funding"][sym] = m.funding
        out["factor_oi"][sym] = m.oi
        out["factor_ls"][sym] = m.long_short
        basis = None
        if m.mark and m.index:
            basis = (m.mark - m.index) / m.index
        out["factor_basis"][sym] = basis
        for fid, field in EXTRA_FIELDS.items():
            out[fid][sym] = getattr(i15, field) if i15 else None
    return out


def _enabled_factors() -> set[str] | None:
    """已启用因子 id；None 表示目录异常时全开。"""
    try:
        from app.sources import enabled_ids, load_catalog

        rows = load_catalog()
        if not any((s.get("group") == "factor") for s in rows):
            return None
        return enabled_ids("factor")
    except Exception:
        return None


def fmt_market_block(
    markets: dict[str, SymbolMarket],
    extra_header: str = "",
    *,
    compact: bool = False,
    extra_top: int = 8,
) -> str:
    """压成提示词行情块。关掉的因子不写入。默认去掉收盘价数组，辅因子只给最热的几个币。"""
    on = _enabled_factors()

    def use(fid: str) -> bool:
        return on is None or fid in on

    extra_top = 0 if compact else max(0, int(extra_top))
    lines = [extra_header] if extra_header else []
    lines.append("顺序按本轮异动，不是固定 BTC 第一")
    for idx, sym in enumerate(_order_by_interest(markets)):
        m = markets.get(sym)
        if not m:
            continue
        i15 = m.by_interval.get("15m")
        i1h = m.by_interval.get("1h")
        i4h = m.by_interval.get("4h")
        want_extra = idx < extra_top

        def pack(tag: str, ind: IndicatorSet | None, extra: bool) -> str:
            if not ind or not ind.bar:
                return f"  {tag} n/a"
            b = ind.bar
            bits = [f"  {tag} O={b.open:.4g} H={b.high:.4g} L={b.low:.4g} C={b.close:.4g}"]
            if use("factor_ema20"):
                bits.append(f"EMA20={_n(ind.ema20)}")
            if use("factor_ema50"):
                bits.append(f"EMA50={_n(ind.ema50)}")
            if use("factor_rsi"):
                bits.append(f"RSI={_n(ind.rsi)}")
            if use("factor_macd"):
                bits.append(f"MACD_h={_n(ind.macd_hist)}")
            if use("factor_atr"):
                bits.append(f"ATR={_n(ind.atr)}")
            if extra and tag == "15m":
                if use("factor_rsi7"):
                    bits.append(f"RSI7={_n(ind.rsi7)}")
                if use("factor_stoch"):
                    bits.append(f"STOCH={_n(ind.stoch_k)}")
                if use("factor_roc10"):
                    bits.append(f"ROC10={_n(ind.roc10)}")
                if use("factor_boll_pctb"):
                    bits.append(f"%B={_n(ind.boll_pctb)}")
                if use("factor_boll_width"):
                    bits.append(f"BBw={_n(ind.boll_width)}")
                if use("factor_vol_ratio"):
                    bits.append(f"VOL={_n(ind.vol_ratio)}")
                if use("factor_vwap"):
                    bits.append(f"VWAP={_n(ind.vwap_dev)}")
                if use("factor_sma20"):
                    bits.append(f"SMA20={_n(ind.sma20)}")
                if use("factor_macd_signal"):
                    bits.append(f"MACD_s={_n(ind.macd_signal)}")
                if use("factor_obv"):
                    bits.append(f"OBV={_n(ind.obv)}")
            return " ".join(bits)

        head = f"{sym} mark={m.mark:.6g}"
        if use("factor_funding"):
            head += f" funding={_n(m.funding)}"
            if m.next_funding:
                eta_h = (m.next_funding / 1000.0 - time.time()) / 3600.0
                if 0 < eta_h < 8:
                    head += f" fund_in={eta_h:.1f}h"
        if not compact:
            if use("factor_basis"):
                head += f" index={_n(m.index)}"
                if m.mark and m.index:
                    head += f" basis={(m.mark - m.index) / m.index:.4g}"
            if use("factor_oi"):
                head += f" OI={_n(m.oi)}"
            if use("factor_ls"):
                head += f" LS={_n(m.long_short)}"
        lines.append(head)
        lines.append(pack("15m", i15, want_extra))
        lines.append(pack("1h", i1h, False))
        lines.append(pack("4h", i4h, False))
    return "\n".join(lines)


def _order_by_interest(markets: dict[str, SymbolMarket]) -> list[str]:
    """把本轮更极端的品种排前面，减轻总是先看 BTC 的偏差。"""
    syms = list(active_symbols())
    return sorted(syms, key=lambda s: -_interest(markets.get(s)))


def _interest(m: SymbolMarket | None) -> float:
    """RSI 偏离、资金费、成交量放大、MACD 相对 ATR。"""
    if m is None:
        return 0.0
    i15 = m.by_interval.get("15m")
    score = 0.0
    if i15 and i15.rsi is not None:
        score += abs(i15.rsi - 50.0)
    if m.funding is not None:
        score += abs(m.funding) * 20000.0
    if i15 and i15.vol_ratio is not None:
        score += max(float(i15.vol_ratio) - 1.0, 0.0) * 8.0
    if i15 and i15.macd_hist is not None and i15.atr:
        score += min(abs(i15.macd_hist) / max(i15.atr, 1e-9), 3.0) * 4.0
    return score


def _n(v: float | None) -> str:
    """空值写成 n/a。"""
    if v is None:
        return "n/a"
    return f"{v:.4g}"
