"""数据源目录：新闻 + 因子 + 辅助决策。内置可用源、开关、探活、AI 巡检。"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

from app.config import DATA_DIR
from app.llm import LLMError, complete_json

CATALOG = DATA_DIR / "data_sources.json"
LEGACY = DATA_DIR / "news_sources.json"

def _src(sid: str, name: str, url: str, kind: str, group: str, enabled: bool, desc: str) -> dict:
    """一条内置源。"""
    return {
        "id": sid,
        "name": name,
        "url": url,
        "kind": kind,
        "group": group,
        "enabled": enabled,
        "builtin": True,
        "desc": desc,
    }


# Hyper-Alpha-Arena 里已确认失效、合并时丢掉或改址。
DEAD_NEWS_URLS = {
    "https://www.odaily.news/rss/news",
    "https://www.theblockbeats.info/rss/newsflash",
    "https://www.panewslab.com/zh/rss/index.xml",
    "https://www.panewslab.com/zh/rss/ydxw.xml",
    "https://wallstreetcn.com/rss",
    "https://36kr.com/feed",
}

# 内置源：衡知原有 + Hyper-Alpha-Arena 仍可用的公开源。group = news | factor | aux。
BUILTIN: list[dict] = [
    _src(
        "binance_ann",
        "币安公告",
        "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query?type=1&pageNo=1&pageSize=20&catalogId=48",
        "json",
        "news",
        True,
        "上币、维护、合约规则变更",
    ),
    _src(
        "blockbeats",
        "律动 BlockBeats",
        "https://api.theblockbeats.news/v1/open-api/open-flash?size=20&page=1&type=push",
        "json",
        "news",
        False,
        "官方开放接口已空，默认关，等新地址再开",
    ),
    _src(
        "coindesk",
        "CoinDesk",
        "https://www.coindesk.com/arc/outboundfeeds/rss/",
        "rss",
        "news",
        True,
        "英文主流媒体",
    ),
    _src(
        "cointelegraph",
        "Cointelegraph",
        "https://cointelegraph.com/rss",
        "rss",
        "news",
        True,
        "英文快讯与深度",
    ),
    _src(
        "decrypt",
        "Decrypt",
        "https://decrypt.co/feed",
        "rss",
        "news",
        True,
        "英文行业新闻",
    ),
    _src(
        "theblock",
        "The Block",
        "https://www.theblock.co/rss.xml",
        "rss",
        "news",
        False,
        "研究向英文媒体，默认关",
    ),
    _src(
        "panews",
        "PANews",
        "https://www.panewslab.com/rss.xml",
        "rss",
        "news",
        True,
        "中文行业新闻。旧址 /zh/rss/ydxw.xml 已 404，已改 rss.xml",
    ),
    _src(
        "cryptoslate",
        "CryptoSlate",
        "https://cryptoslate.com/feed/",
        "rss",
        "news",
        True,
        "英文行业新闻",
    ),
    _src(
        "bitcoinmagazine",
        "Bitcoin Magazine",
        "https://bitcoinmagazine.com/feed",
        "rss",
        "news",
        False,
        "比特币专题，源站有时拦爬虫",
    ),
    _src(
        "crypto_news",
        "Crypto.News",
        "https://crypto.news/feed",
        "rss",
        "news",
        True,
        "复用 Hyper-Alpha-Arena",
    ),
    _src(
        "bitcoin_com",
        "Bitcoin.com",
        "https://news.bitcoin.com/feed",
        "rss",
        "news",
        True,
        "复用 Hyper-Alpha-Arena",
    ),
    _src(
        "coinjournal",
        "CoinJournal",
        "https://coinjournal.net/news/feed/",
        "rss",
        "news",
        True,
        "复用 Hyper-Alpha-Arena 默认新闻流",
    ),
    _src(
        "wu_blockchain",
        "Wu Blockchain",
        "https://wublockchain.substack.com/feed",
        "rss",
        "news",
        True,
        "中文圈快讯，Substack RSS",
    ),
    _src(
        "wallstreetcn",
        "华尔街见闻快讯",
        "https://api-one-wscn.awtmt.com/apiv1/content/lives?channel=global-channel&limit=20",
        "json",
        "news",
        True,
        "旧 RSS 已失效，改抓快讯 JSON，只保留宏观/加密相关",
    ),
    _src(
        "kr36",
        "36氪",
        "https://www.36kr.com/feed",
        "rss",
        "news",
        False,
        "旧 36kr.com/feed 返回网页。www.36kr.com/feed 可用，默认关",
    ),
    _src(
        "bbc_business",
        "BBC Business",
        "https://feeds.bbci.co.uk/news/business/rss.xml",
        "rss",
        "news",
        False,
        "复用 Hyper-Alpha-Arena，宏观，默认关",
    ),
    _src(
        "nyt_business",
        "NYT Business",
        "https://rss.nytimes.com/services/xml/rss/nyt/Business.xml",
        "rss",
        "news",
        False,
        "复用 Hyper-Alpha-Arena，宏观，默认关",
    ),
    _src(
        "cnbc",
        "CNBC",
        "https://www.cnbc.com/id/100003114/device/rss/rss.html",
        "rss",
        "news",
        False,
        "复用 Hyper-Alpha-Arena，宏观，默认关",
    ),
    _src(
        "hacker_news",
        "The Hacker News",
        "https://feeds.feedburner.com/TheHackersNews",
        "rss",
        "news",
        False,
        "复用 Hyper-Alpha-Arena，安全向，默认关",
    ),
    _src(
        "wired_ai",
        "Wired AI",
        "https://www.wired.com/feed/tag/ai/latest/rss",
        "rss",
        "news",
        False,
        "复用 Hyper-Alpha-Arena，AI 专题，默认关",
    ),
    _src("factor_rsi", "RSI(14)", "", "computed", "factor", True, "相对强弱。>70 超买，<30 超卖"),
    _src("factor_rsi7", "RSI(7)", "", "computed", "factor", True, "更短周期强弱，复用 HAA RSI7"),
    _src("factor_macd", "MACD 柱", "", "computed", "factor", True, "动能转折"),
    _src("factor_macd_signal", "MACD 信号线", "", "computed", "factor", False, "和柱高度相关，默认关"),
    _src("factor_ema20", "EMA20", "", "computed", "factor", True, "短趋势均线"),
    _src("factor_ema50", "EMA50", "", "computed", "factor", True, "中趋势均线"),
    _src("factor_sma20", "SMA20", "", "computed", "factor", False, "简单均线，和 EMA20 略重复，默认关"),
    _src("factor_atr", "ATR(14)", "", "computed", "factor", True, "波动，用来想止损宽度"),
    _src("factor_roc10", "ROC(10)", "", "computed", "factor", True, "10 根涨跌幅%，复用 HAA"),
    _src("factor_stoch", "随机指标 %K", "", "computed", "factor", True, "14 周期 Stochastic %K，复用 HAA"),
    _src("factor_boll_width", "布林带宽度", "", "computed", "factor", True, "(上-下)/中轨，波动扩张"),
    _src("factor_boll_pctb", "布林带 %B", "", "computed", "factor", True, "价格在布林带中的位置，>1 上轨外"),
    _src("factor_vol_ratio", "量比", "", "computed", "factor", True, "当前量 / 20 周期均量"),
    _src("factor_vwap", "VWAP 偏离", "", "computed", "factor", True, "(收盘-VWAP)/VWAP，复用 HAA"),
    _src("factor_obv", "OBV", "", "computed", "factor", False, "能量潮绝对值大，默认关"),
    _src("factor_funding", "资金费率", "", "computed", "factor", True, "正费率=多头拥挤，负费率=空头拥挤"),
    _src("factor_oi", "持仓量 OI", "", "computed", "factor", True, "合约拥挤度"),
    _src("factor_ls", "全局多空比", "", "computed", "factor", True, "账户多/空人数比，偏散户情绪"),
    _src("factor_basis", "基差", "", "computed", "factor", True, "(标记价-指数价)/指数价，升贴水"),
    {
        "id": "aux_fng",
        "name": "恐慌贪婪指数",
        "url": "https://api.alternative.me/fng/?limit=2",
        "kind": "json",
        "group": "aux",
        "enabled": True,
        "builtin": True,
        "desc": "0–100 市场情绪，Alternative.me",
    },
    {
        "id": "aux_mktcap",
        "name": "BTC/USDT 市值占比",
        "url": "https://api.coingecko.com/api/v3/global",
        "kind": "json",
        "group": "aux",
        "enabled": True,
        "builtin": True,
        "desc": "BTC.D 与稳定币占比，风险偏好",
    },
    {
        "id": "aux_ticker24",
        "name": "24小时涨跌与成交额",
        "url": "https://www.binance.com/fapi/v1/ticker/24hr",
        "kind": "binance",
        "group": "aux",
        "enabled": True,
        "builtin": True,
        "desc": "主网公开行情，与测试网账户无关",
    },
    {
        "id": "aux_ls_global",
        "name": "全局多空人数比",
        "url": "https://www.binance.com/futures/data/globalLongShortAccountRatio",
        "kind": "binance",
        "group": "aux",
        "enabled": True,
        "builtin": True,
        "desc": "全市场多/空账户数。>1 偏多",
    },
    {
        "id": "aux_ls_top_account",
        "name": "大户账户多空比",
        "url": "https://www.binance.com/futures/data/topLongShortAccountRatio",
        "kind": "binance",
        "group": "aux",
        "enabled": True,
        "builtin": True,
        "desc": "头部账户数多空，常与散户反向",
    },
    {
        "id": "aux_ls_top_position",
        "name": "大户持仓多空比",
        "url": "https://www.binance.com/futures/data/topLongShortPositionRatio",
        "kind": "binance",
        "group": "aux",
        "enabled": False,
        "builtin": True,
        "desc": "头部持仓量多空，和账户比略重复",
    },
    {
        "id": "aux_taker",
        "name": "主动买卖比",
        "url": "https://www.binance.com/futures/data/takerlongshortRatio",
        "kind": "binance",
        "group": "aux",
        "enabled": True,
        "builtin": True,
        "desc": "taker 买入/卖出。>1 主动买",
    },
    {
        "id": "aux_oi_hist",
        "name": "持仓量变化",
        "url": "https://www.binance.com/futures/data/openInterestHist",
        "kind": "binance",
        "group": "aux",
        "enabled": False,
        "builtin": True,
        "desc": "近几小时 OI 增减，默认关",
    },
    {
        "id": "aux_depth",
        "name": "盘口买卖压力",
        "url": "https://www.binance.com/fapi/v1/depth",
        "kind": "binance",
        "group": "aux",
        "enabled": False,
        "builtin": True,
        "desc": "前 20 档买量占比，噪声大，默认关",
    },
    {
        "id": "aux_calendar",
        "name": "宏观日历",
        "url": "https://nfs.faireconomy.media/ff_calendar_thisweek.xml",
        "kind": "xml",
        "group": "aux",
        "enabled": True,
        "builtin": True,
        "desc": "本周 USD 高影响：FOMC / CPI / 非农 / PCE。源站易限流，失败用本地缓存",
    },
]


def _empty_row(item: dict) -> dict:
    """补齐运行时字段。"""
    return {
        **item,
        "group": item.get("group") or "news",
        "desc": item.get("desc") or "",
        "last_ok": item.get("last_ok"),
        "last_error": item.get("last_error"),
        "last_count": item.get("last_count") or 0,
        "last_value": item.get("last_value"),
    }


def _catalog_file() -> Path:
    """优先新文件，否则读旧新闻目录。"""
    if CATALOG.exists():
        return CATALOG
    if LEGACY.exists():
        return LEGACY
    return CATALOG


def _norm_url(url: str) -> str:
    """比较用。"""
    return (url or "").rstrip("/").lower()


def _merge_builtin(data: list[dict]) -> tuple[list[dict], bool]:
    """把内置源补进已有目录；失效地址改掉或剔除。"""
    changed = False
    dead = {_norm_url(u) for u in DEAD_NEWS_URLS}
    kept: list[dict] = []
    for row in data:
        url = _norm_url(str(row.get("url") or ""))
        if url in dead and not row.get("builtin"):
            changed = True
            continue
        kept.append(row)
    data = kept
    by_id = {x.get("id"): x for x in data if x.get("id")}
    for b in BUILTIN:
        if b["id"] not in by_id:
            data.append(_empty_row(b))
            changed = True
            continue
        cur = by_id[b["id"]]
        if not cur.get("group"):
            cur["group"] = b.get("group") or "news"
            changed = True
        if b.get("desc") and cur.get("desc") != b.get("desc"):
            cur["desc"] = b.get("desc") or ""
            changed = True
        if b.get("kind") and cur.get("kind") != b.get("kind"):
            cur["kind"] = b.get("kind")
            changed = True
        if b.get("name") and cur.get("name") != b.get("name"):
            cur["name"] = b["name"]
            changed = True
        old_url = str(cur.get("url") or "")
        new_url = str(b.get("url") or "")
        if cur.get("builtin") and new_url and old_url != new_url:
            cur["url"] = new_url
            cur["last_ok"] = None
            cur["last_error"] = None
            if _norm_url(old_url) in dead and b.get("enabled"):
                cur["enabled"] = True
            changed = True
        if "last_value" not in cur:
            cur["last_value"] = None
            changed = True
    for row in data:
        if not row.get("group"):
            row["group"] = "news"
            changed = True
        url = _norm_url(str(row.get("url") or ""))
        if url in dead and row.get("enabled"):
            row["enabled"] = False
            changed = True
    return data, changed


def load_catalog() -> list[dict]:
    """读目录；没有文件则种内置源。"""
    path = _catalog_file()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                data, changed = _merge_builtin(data)
                if changed:
                    save_catalog(data)
                return data
        except json.JSONDecodeError:
            pass
    rows = [_empty_row(b) for b in BUILTIN]
    save_catalog(rows)
    return rows


def save_catalog(rows: list[dict]) -> None:
    """落盘到新目录文件。"""
    DATA_DIR.mkdir(exist_ok=True)
    CATALOG.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


def enabled_sources(group: str | None = None) -> list[dict]:
    """当前打开的源，可按分组过滤。"""
    rows = [s for s in load_catalog() if s.get("enabled")]
    if group:
        rows = [s for s in rows if (s.get("group") or "news") == group]
    return rows


def enabled_ids(group: str) -> set[str]:
    """某分组已启用的 id。"""
    return {s["id"] for s in enabled_sources(group) if s.get("id")}


def set_enabled(source_id: str, enabled: bool) -> list[dict]:
    """开关。"""
    rows = load_catalog()
    for s in rows:
        if s.get("id") == source_id:
            s["enabled"] = bool(enabled)
    save_catalog(rows)
    return rows


def add_source(name: str, url: str, kind: str = "rss", group: str = "news") -> list[dict]:
    """人工或 AI 追加源。"""
    rows = load_catalog()
    sid = name.lower().replace(" ", "_")[:32]
    if any(s.get("id") == sid for s in rows):
        sid = sid + "_x"
    kind = kind if kind in {"rss", "json", "computed", "binance"} else "rss"
    group = group if group in {"news", "factor", "aux"} else "news"
    rows.append(
        _empty_row(
            {
                "id": sid,
                "name": name,
                "url": url,
                "kind": kind,
                "group": group,
                "enabled": True,
                "builtin": False,
                "desc": "手动添加",
            }
        )
    )
    save_catalog(rows)
    return rows


def probe_source(src: dict) -> dict:
    """探活 HTTP 源：能拉到正文就算通。"""
    url = src.get("url") or ""
    if not url:
        return {
            "id": src.get("id"),
            "ok": False,
            "status": 0,
            "bytes": 0,
            "error": "无 URL",
            "value": None,
        }
    try:
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            r = client.get(url, headers={"User-Agent": "Hengzhi/1.0"})
            r.raise_for_status()
            body = r.text or ""
        ok = len(body) > 40
        return {
            "id": src.get("id"),
            "ok": ok,
            "status": r.status_code,
            "bytes": len(body),
            "error": None if ok else "正文过短",
            "value": f"HTTP {r.status_code} · {len(body)}B",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "id": src.get("id"),
            "ok": False,
            "status": 0,
            "bytes": 0,
            "error": str(exc)[:200],
            "value": None,
        }


def _probe_one(src: dict, factor_map: dict | None, factor_err: str | None) -> dict:
    """按分组分派探活。"""
    try:
        return _probe_one_inner(src, factor_map, factor_err)
    except Exception as exc:  # noqa: BLE001
        return {
            "id": src.get("id"),
            "ok": False,
            "status": 0,
            "bytes": 0,
            "error": str(exc)[:200],
            "value": None,
        }


def _probe_one_inner(src: dict, factor_map: dict | None, factor_err: str | None) -> dict:
    """探活实现。"""
    group = src.get("group") or "news"
    if group == "factor":
        fid = src.get("id")
        if factor_err and not factor_map:
            return {
                "id": fid,
                "ok": False,
                "status": 0,
                "bytes": 0,
                "error": factor_err,
                "value": None,
            }
        sample = (factor_map or {}).get(fid) or {}
        parts = []
        if isinstance(sample, dict):
            for sym, val in sample.items():
                if val is None:
                    continue
                short = str(sym).replace("USDT", "")
                parts.append(f"{short}={_short_num(val)}")
        text = " ".join(parts[:6])
        ok = bool(parts)
        return {
            "id": fid,
            "ok": ok,
            "status": 200 if ok else 0,
            "bytes": 0,
            "error": None if ok else "无数据",
            "value": text or None,
        }
    if group == "aux":
        from app.aux import probe_aux

        return probe_aux(src)
    return probe_source(src)


def _short_num(v: object) -> str:
    """预览数字。"""
    try:
        n = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return str(v)
    if abs(n) >= 1000:
        return f"{n:.4g}"
    return f"{n:.4f}".rstrip("0").rstrip(".")


def probe_all() -> list[dict]:
    """探全部源并写回 last_ok / last_value。"""
    rows = load_catalog()
    factor_map: dict = {}
    factor_err: str | None = None
    if any((s.get("group") == "factor") for s in rows):
        try:
            from app.market import factor_probe_values

            factor_map = factor_probe_values()
        except Exception as exc:  # noqa: BLE001
            factor_err = str(exc)[:200]

    reports: list[dict] = [{} for _ in rows]
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {pool.submit(_probe_one, s, factor_map, factor_err): i for i, s in enumerate(rows)}
        for fut in as_completed(futs):
            reports[futs[fut]] = fut.result()

    for s, rep in zip(rows, reports):
        s["last_ok"] = bool(rep.get("ok"))
        s["last_error"] = None if rep.get("ok") else rep.get("error")
        s["last_count"] = int(rep.get("bytes") or 0)
        if rep.get("value") is not None:
            s["last_value"] = str(rep.get("value"))[:240]
    save_catalog(rows)
    return reports


def ai_maintain() -> dict:
    """AI 根据探活结果决定保持/关闭，必要时建议补源。"""
    reports = probe_all()
    rows = load_catalog()
    applied: list[dict] = []
    suggestion = ""
    try:
        data = complete_json(
            "You maintain a catalog for an AI crypto futures desk. Groups: news, factor, aux. "
            "Return JSON only: "
            '{"disable":["id"],"keep":["id"],"add":[{"name":"...","url":"https://...rss","group":"news","reason":"..."}],"note":"..."} '
            "Only disable news/aux that clearly failed probe. Never disable computed factors unless they have no data. "
            "Add at most 2 well-known public crypto RSS (group=news). Do not invent login-walled URLs.",
            json.dumps({"catalog": rows, "probes": reports}, ensure_ascii=False)[:12000],
        )
        suggestion = str(data.get("note") or "")
        for sid in data.get("disable") or []:
            for s in rows:
                if s.get("id") == sid and s.get("last_ok") is False:
                    if s.get("group") == "factor" and s.get("builtin"):
                        continue
                    s["enabled"] = False
                    applied.append({"id": sid, "op": "disable"})
        for item in data.get("add") or []:
            url = str(item.get("url") or "")
            name = str(item.get("name") or "extra")
            if url.startswith("http") and url not in {s.get("url") for s in rows}:
                probe = probe_source({"id": name, "url": url})
                if probe.get("ok"):
                    add_source(name, url, "rss", "news")
                    applied.append({"id": name, "op": "add", "url": url})
                    rows = load_catalog()
        save_catalog(rows)
    except LLMError as exc:
        suggestion = f"探活已完成，AI 巡检跳过：{exc}"
        for s in rows:
            if s.get("last_ok") is False and s.get("enabled") and s.get("group") != "factor":
                s["enabled"] = False
                applied.append({"id": s.get("id"), "op": "disable", "reason": "probe_failed"})
        save_catalog(rows)
    return {"probes": reports, "applied": applied, "note": suggestion, "catalog": load_catalog()}
