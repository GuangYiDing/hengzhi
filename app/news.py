"""多源新闻：币安公告 + 律动 + CoinDesk。源失败不阻断交易。"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import httpx
from sqlalchemy.orm import Session

from app.models import NewsItem, utcnow

# 标题打标。中文别称复用 Hyper-Alpha-Arena。
_TAGS = {
    "BTCUSDT": ["BTC", "BITCOIN", "比特币", "大饼", "减半"],
    "ETHUSDT": ["ETH", "ETHEREUM", "以太坊", "以太", "二层"],
    "SOLUSDT": ["SOL", "SOLANA", "索拉纳"],
    "BNBUSDT": ["BNB", "BINANCE COIN", "币安币"],
    "DOGEUSDT": ["DOGE", "DOGECOIN", "狗狗"],
    "XRPUSDT": ["XRP", "RIPPLE", "瑞波"],
    "ZECUSDT": ["ZEC", "ZCASH", "大零币", "隐私币"],
    "TRUMPUSDT": ["TRUMP", "川普"],
    "HYPEUSDT": ["HYPE", "HYPERLIQUID"],
    "ENAUSDT": ["ENA", "ETHENA"],
    "SUIUSDT": ["SUI"],
    "AAVEUSDT": ["AAVE"],
}

# 华尔街见闻快讯只收宏观/加密，避免政务噪声。
_WSCN_KEEP = (
    "美联储",
    "加息",
    "降息",
    "通胀",
    "非农",
    "关税",
    "比特币",
    "加密",
    "ETF",
    "美元",
    "黄金",
    "原油",
    "纳斯达克",
    "标普",
    "鲍威尔",
    "FOMC",
    "CPI",
    "PCE",
    "BTC",
    "ETH",
    "SEC",
    "稳定币",
    "利率",
    "就业",
    "衰退",
    "制裁",
)

def _active_sources() -> list[tuple[str, str]]:
    """从目录读已开启源。"""
    from app.sources import enabled_sources

    return [(s["id"], s["url"]) for s in enabled_sources("news") if s.get("url")]


def tag_symbols(title: str) -> list[str]:
    """标题命中当前交易品种。"""
    from app.universe import active_symbols

    u = (title or "").upper()
    hit = []
    for sym in active_symbols():
        keys = list(_TAGS.get(sym) or [])
        base = sym.replace("USDT", "")
        if base not in keys:
            keys.append(base)
        if any(k.upper() in u for k in keys):
            hit.append(sym)
    return hit


def refresh(db: Session) -> None:
    """拉取并去重入库，删除 7 天前。"""
    for source, url in _active_sources():
        try:
            _ingest(db, source, url)
        except Exception:
            continue
    cutoff = utcnow() - timedelta(days=7)
    db.query(NewsItem).filter(NewsItem.fetched_at < cutoff).delete()
    db.commit()


def pick_news(
    db: Session,
    hold_symbols: list[str],
    watch_symbols: list[str] | None = None,
    tagged_only: bool = False,
) -> list[NewsItem]:
    """持仓/品种新闻优先，再补最新宏观。"""
    rows = db.query(NewsItem).order_by(NewsItem.published_at.desc().nullslast(), NewsItem.id.desc()).limit(80).all()
    hold = set(hold_symbols or [])
    watch = set(watch_symbols or [])
    scored = []
    for n in rows:
        try:
            syms = json.loads(n.symbols or "[]")
        except json.JSONDecodeError:
            syms = []
        hit = set(syms)
        if hold & hit:
            score = 3
        elif watch & hit:
            score = 2
        elif hit:
            score = 1
        else:
            score = 0
        scored.append((score, n, syms))
    scored.sort(key=lambda x: x[0], reverse=True)
    picked: list[NewsItem] = []
    seen: set[int] = set()
    for _sc, n, _syms in scored:
        if _sc < 1 or n.id in seen:
            continue
        picked.append(n)
        seen.add(n.id)
        if len(picked) >= 16:
            break
    if not tagged_only:
        for n in rows:
            if n.id in seen:
                continue
            picked.append(n)
            seen.add(n.id)
            if len(picked) >= 24:
                break
    return picked


def format_news_line(n: NewsItem) -> str:
    """单条新闻压成提示词一行。"""
    try:
        syms = json.loads(n.symbols or "[]")
    except json.JSONDecodeError:
        syms = []
    ts = n.published_at.strftime("%H:%M") if n.published_at else ""
    tag = ",".join(syms) if syms else "-"
    return f"- {ts} {n.source} [{tag}] {(n.title or '')[:120]}"


def inject_text(
    db: Session,
    hold_symbols: list[str],
    watch_symbols: list[str] | None = None,
    tagged_only: bool = False,
) -> str:
    """持仓/品种新闻优先，再补最新宏观。tagged_only 只要打到这些币的。"""
    return "\n".join(format_news_line(n) for n in pick_news(db, hold_symbols, watch_symbols, tagged_only))


def recent_for_api(db: Session, limit: int = 20) -> list[NewsItem]:
    """API 列表。"""
    return db.query(NewsItem).order_by(NewsItem.id.desc()).limit(limit).all()


def _ingest(db: Session, source: str, url: str) -> None:
    """按源解析。"""
    with httpx.Client(timeout=12.0, follow_redirects=True) as client:
        r = client.get(url, headers={"User-Agent": "Hengzhi/1.0"})
        r.raise_for_status()
        body = r.text
    items: list[tuple[str, str, str | None, datetime | None]] = []
    head = body.lstrip()[:200].lower()
    if head.startswith("<?xml") or "<rss" in head or "<feed" in head:
        items = _parse_rss(body)
    elif source == "binance_ann":
        items = _parse_binance(_as_json(r, body))
    elif source == "wallstreetcn":
        items = _parse_wscn(_as_json(r, body))
    elif source == "blockbeats":
        items = _parse_blockbeats(_as_json(r, body))
    else:
        try:
            payload = _as_json(r, body)
            if isinstance(payload, dict) and ((payload.get("data") or {}).get("items") if isinstance(payload.get("data"), dict) else None):
                items = _parse_wscn(payload)
            elif isinstance(payload, dict) and (((payload.get("data") or {}).get("catalogs")) or ((payload.get("data") or {}).get("articles"))):
                items = _parse_binance(payload)
            else:
                items = _parse_blockbeats(payload)
        except Exception:
            items = _parse_rss(body)
    for ext, title, link, published in items:
        if db.query(NewsItem).filter(NewsItem.external_id == ext).first():
            continue
        db.add(
            NewsItem(
                source=source,
                external_id=ext[:400],
                url=link,
                title=title[:400],
                summary=(title[:280] if title else None),
                symbols=json.dumps(tag_symbols(title), ensure_ascii=False),
                published_at=published,
            )
        )
    db.commit()


def _parse_rss(xml_text: str) -> list[tuple[str, str, str | None, datetime | None]]:
    """RSS/Atom。"""
    root = ET.fromstring(xml_text)
    out = []
    for item in root.findall(".//item") + root.findall(".//{http://www.w3.org/2005/Atom}entry"):
        title = (item.findtext("title") or item.findtext("{http://www.w3.org/2005/Atom}title") or "").strip()
        link = item.findtext("link") or ""
        if not link:
            el = item.find("{http://www.w3.org/2005/Atom}link")
            if el is not None:
                link = el.get("href") or ""
        guid = item.findtext("guid") or link or title
        pub = item.findtext("pubDate") or item.findtext("{http://www.w3.org/2005/Atom}updated")
        dt = None
        if pub:
            try:
                dt = parsedate_to_datetime(pub)
            except Exception:
                try:
                    dt = datetime.fromisoformat(pub.replace("Z", "+00:00"))
                except Exception:
                    dt = None
        if title:
            out.append((guid[:400], title, link or None, dt))
    return out[:20]


def _parse_binance(data: dict) -> list[tuple[str, str, str | None, datetime | None]]:
    """币安 CMS 列表。"""
    out = []
    catalogs = (((data or {}).get("data") or {}).get("catalogs")) or []
    articles = []
    if catalogs:
        for c in catalogs:
            articles.extend(c.get("articles") or [])
    if not articles:
        articles = ((data or {}).get("data") or {}).get("articles") or []
    for a in articles[:20]:
        title = a.get("title") or ""
        code = str(a.get("code") or a.get("id") or title)
        ts = a.get("releaseDate") or a.get("publishDate")
        dt = None
        if ts:
            try:
                dt = datetime.fromtimestamp(int(ts) / (1000 if int(ts) > 10_000_000_000 else 1), tz=timezone.utc)
            except Exception:
                dt = None
        url = f"https://www.binance.com/en/support/announcement/{code}"
        if title:
            out.append((f"bn:{code}", title, url, dt))
    return out


def _as_json(resp: httpx.Response, body: str) -> dict:
    """优先用已解析 JSON。"""
    ctype = (resp.headers.get("content-type") or "").lower()
    if "json" in ctype:
        try:
            data = resp.json()
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    data = json.loads(body)
    return data if isinstance(data, dict) else {}


def _parse_wscn(data: dict) -> list[tuple[str, str, str | None, datetime | None]]:
    """华尔街见闻快讯 JSON。只留宏观/加密。"""
    out = []
    lst = ((data or {}).get("data") or {}).get("items") or []
    for a in lst[:40]:
        title = (a.get("title") or a.get("content_text") or a.get("content") or "")
        title = re.sub(r"<[^>]+>", "", str(title)).strip()[:200]
        if not title:
            continue
        blob = title + " " + str(a.get("content_text") or "")
        if not any(k.lower() in blob.lower() for k in _WSCN_KEEP):
            continue
        eid = str(a.get("id") or title)
        url = a.get("uri") or a.get("global_more_uri")
        dt = None
        ts = a.get("display_time")
        if ts:
            try:
                dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
            except Exception:
                dt = None
        out.append((f"wscn:{eid}", title, url, dt))
    return out[:20]


def _parse_blockbeats(data: dict) -> list[tuple[str, str, str | None, datetime | None]]:
    """律动快讯。"""
    out = []
    lst = ((data or {}).get("data") or {}).get("data") or (data or {}).get("data") or []
    if isinstance(lst, dict):
        lst = lst.get("list") or []
    for a in lst[:20]:
        title = a.get("title") or a.get("content") or ""
        title = re.sub(r"<[^>]+>", "", str(title))[:200]
        eid = str(a.get("id") or title)
        url = a.get("url") or a.get("link")
        dt = None
        if title:
            out.append((f"bb:{eid}", title, url, dt))
    return out
