"""上轮已知 vs 本轮新到。模型要的是增量，不是每轮重读同一份综述。"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy.orm import Session

from app.book import book_from_decision
from app.models import Decision
from app.news import format_news_line, pick_news
from app.schemas import SymbolMarket
from app.universe import active_symbols

MARK_MOVE = 0.0015
RSI_MOVE = 4.0
RSI_BANDS = (30.0, 50.0, 70.0)
_NEWS_STOP = {"ACCOUNT", "POSITIONS", "SCOUT", "SESSION", "CHANGED", "BRIEF", "MARKET", "RECENT_CLOSED"}
_NUM = re.compile(r"\d+(?:\.\d+)?")


def last_decision(db: Session, trader_id: int) -> Decision | None:
    """最近一轮推理，预测也算已看过。"""
    return (
        db.query(Decision)
        .filter(Decision.trader_id == trader_id)
        .order_by(Decision.id.desc())
        .first()
    )


def news_key(title: str) -> str:
    """标题去空白，用来判断上轮是否见过。"""
    return re.sub(r"\s+", "", (title or "").lower())[:96]


def titles_from_prompt(prompt: str) -> set[str]:
    """从上一轮 user 提示抽出已看过的新闻标题。"""
    keys: set[str] = set()
    in_news = False
    for raw in (prompt or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line == "NEWS":
            in_news = True
            continue
        if in_news and line in _NEWS_STOP:
            break
        if not in_news:
            continue
        if line in {"NEW", "KNOWN"}:
            continue
        if "勿复述：" in line or "勿复述:" in line:
            blob = line.split("勿复述：", 1)[-1] if "勿复述：" in line else line.split("勿复述:", 1)[-1]
            for part in blob.split("；"):
                k = news_key(part)
                if k:
                    keys.add(k)
            continue
        if line.startswith("- "):
            title = line[2:]
            if "]" in title:
                title = title.split("]", 1)[1].strip()
            k = news_key(title)
            if k:
                keys.add(k)
    return keys


def format_news_delta(
    db: Session,
    hold_symbols: list[str],
    watch_symbols: list[str] | None,
    prev_prompt: str,
) -> str:
    """NEWS 块：NEW 是本轮新标题，KNOWN 是上轮已看过的压缩列表。"""
    items = pick_news(db, hold_symbols, watch_symbols)
    seen = titles_from_prompt(prev_prompt)
    first = not seen
    new_items = []
    known_items = []
    for n in items:
        if news_key(n.title or "") in seen:
            known_items.append(n)
        else:
            new_items.append(n)
    parts = ["NEW"]
    if first:
        parts.append("首轮，以下全部当作新到。")
    if new_items:
        parts.extend(format_news_line(n) for n in new_items)
    else:
        parts.append("(无新标题)")
    parts.append("KNOWN")
    if first:
        parts.append("首轮，无已知新闻。")
    elif known_items:
        heads = [(n.title or "").replace("；", " ").strip()[:36] for n in known_items[:8]]
        parts.append(f"仍在 {len(known_items)} 条，勿复述：" + "；".join(h for h in heads if h))
    else:
        parts.append("(无)")
    return "\n".join(parts)


def parse_marks(prompt: str) -> dict[str, dict[str, float]]:
    """从上一轮 MARKET 抽出 mark / 15m 收盘 / RSI / MACD。"""
    out: dict[str, dict[str, float]] = {}
    cur = ""
    in_mkt = False
    for raw in (prompt or "").splitlines():
        line = raw.rstrip()
        if line.strip() == "MARKET":
            in_mkt = True
            continue
        if in_mkt and line.strip() in {"RECENT_CLOSED", "NEWS", "BRIEF", "CHANGED", "SESSION", "ACCOUNT"}:
            break
        if not in_mkt:
            continue
        m = re.match(r"^([A-Z0-9]+USDT)\s+mark=(\S+)", line.strip())
        if m:
            cur = m.group(1)
            mark = _num(m.group(2))
            if mark is not None:
                out[cur] = {"mark": mark}
            continue
        if cur and line.strip().startswith("15m"):
            row = out.setdefault(cur, {})
            c = _field(line, "C")
            rsi = _field(line, "RSI")
            macd = _field(line, "MACD_h")
            if c is not None:
                row["c15"] = c
            if rsi is not None:
                row["rsi"] = rsi
            if macd is not None:
                row["macd"] = macd
    return out


def format_changed(
    markets: dict[str, SymbolMarket],
    prev_prompt: str,
    last_book: list[dict[str, Any]] | None = None,
) -> str:
    """相对上轮的价格、RSI、MACD、触发穿越。"""
    prev = parse_marks(prev_prompt)
    if not prev:
        return "首轮，无上轮对照。以本轮 MARKET 为基准。"
    book_idx = {str(r.get("symbol") or "").upper(): r for r in (last_book or []) if r.get("symbol")}
    lines: list[str] = []
    unchanged = 0
    for sym in active_symbols():
        m = markets.get(sym)
        if not m:
            continue
        i15 = (m.by_interval or {}).get("15m")
        c15 = i15.bar.close if i15 and i15.bar else None
        rsi = i15.rsi if i15 else None
        macd = i15.macd_hist if i15 else None
        old = prev.get(sym) or {}
        bits: list[str] = []
        if old.get("mark") and m.mark:
            pct = (m.mark - old["mark"]) / old["mark"]
            if abs(pct) >= MARK_MOVE:
                bits.append(f"mark {old['mark']:.6g}→{m.mark:.6g} ({pct:+.2%})")
        elif not old:
            bits.append("新进名单")
        if old.get("rsi") is not None and rsi is not None:
            if abs(rsi - old["rsi"]) >= RSI_MOVE or _crossed_band(old["rsi"], rsi):
                bits.append(f"RSI {old['rsi']:.0f}→{rsi:.0f}")
        if old.get("macd") is not None and macd is not None:
            if old["macd"] == 0 or macd == 0 or (old["macd"] > 0) != (macd > 0):
                bits.append("MACD_h 转" + ("正" if macd > 0 else "负"))
        row = book_idx.get(sym)
        if row and c15 is not None:
            hit = _trigger_cross(row.get("trigger") or "", old.get("c15"), c15)
            if not hit:
                hit = _trigger_cross(row.get("invalidation") or "", old.get("c15"), c15)
            if hit:
                bits.append(hit)
            gap = _trigger_gap(row.get("trigger") or "", c15 or m.mark)
            if gap:
                bits.append(gap)
        if bits:
            lines.append(f"- {sym.replace('USDT', '')} " + "；".join(bits[:4]))
        else:
            unchanged += 1
    if last_book and all((r.get("stance") or "skip") == "skip" for r in last_book):
        lines.insert(0, "上轮 book 全 skip。过远触发不要再等，按现价重写；贴近的应开。")
    if not lines:
        return "相对上轮：启用币价格变动不足 0.15%，RSI 未跨档，上轮触发未到。"
    if unchanged:
        lines.append(f"其余 {unchanged} 个币相对上轮无显著变化。")
    return "\n".join(lines[:16])


def last_book_rows(d: Decision | None) -> list[dict[str, Any]]:
    """上一轮逐币表。"""
    return book_from_decision(d) if d is not None else []


def _num(raw: str) -> float | None:
    try:
        if not raw or raw == "n/a":
            return None
        return float(raw)
    except ValueError:
        return None


def _field(line: str, name: str) -> float | None:
    m = re.search(rf"\b{re.escape(name)}=(\S+)", line)
    if not m:
        return None
    return _num(m.group(1))


def _crossed_band(old: float, new: float) -> bool:
    for b in RSI_BANDS:
        if (old - b) * (new - b) < 0:
            return True
    return False


def _trigger_cross(text: str, prev_c: float | None, now_c: float) -> str:
    """上轮收盘与现价夹住触发价，视为可能到达。"""
    if prev_c is None:
        return ""
    for raw in _NUM.findall(text or ""):
        px = float(raw)
        if px <= 0:
            continue
        if (prev_c - px) * (now_c - px) <= 0 and prev_c != now_c:
            return f"疑似触及 {px:g}"
    return ""


def _trigger_px(text: str, ref: float) -> float | None:
    """从触发文案里挑最接近现价的那个数，避开 RSI 档。"""
    if ref <= 0:
        return None
    cands: list[float] = []
    for raw in _NUM.findall(text or ""):
        px = float(raw)
        if px <= 0:
            continue
        if ref >= 200 and px <= 100:
            continue
        if 0.5 * ref <= px <= 1.5 * ref:
            cands.append(px)
    if not cands:
        return None
    return min(cands, key=lambda x: abs(x - ref))


def _trigger_gap(text: str, now: float | None) -> str:
    """贴近就该开，过远就该重写。"""
    if now is None or now <= 0:
        return ""
    px = _trigger_px(text, now)
    if px is None:
        return ""
    dist = (now - px) / px
    if abs(dist) <= 0.004:
        return f"已贴近触发 {px:g} ({dist:+.2%})，应开"
    if abs(dist) >= 0.012:
        return f"距触发 {px:g} 还有 {dist:+.2%}，过远应重写"
    return ""
