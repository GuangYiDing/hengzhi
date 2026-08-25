"""逐币论点：开仓必须有同向理由和触发，不能只写一篇综述。"""

from __future__ import annotations

import json
from typing import Any

from app.schemas import Action, SymbolBook

STANCES = {"skip", "hold", "open_long", "open_short", "close"}


def parse_book(raw) -> list[SymbolBook]:
    """从模型 JSON 抽出逐币表。"""
    if not isinstance(raw, list):
        return []
    out: list[SymbolBook] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        sym = str(item.get("symbol") or "").upper().strip()
        if not sym:
            continue
        if not sym.endswith("USDT"):
            if sym.endswith("PERP"):
                sym = sym[:-4]
            if not sym.endswith("USDT"):
                sym += "USDT"
        if sym in seen:
            continue
        stance = str(item.get("stance") or "skip").strip().lower()
        if stance not in STANCES:
            stance = "skip"
        out.append(
            SymbolBook(
                symbol=sym,
                stance=stance,  # type: ignore[arg-type]
                why=str(item.get("why") or "").strip()[:240],
                trigger=str(item.get("trigger") or "").strip()[:160],
                invalidation=str(item.get("invalidation") or "").strip()[:160],
            )
        )
        seen.add(sym)
    return out


def book_dump(rows: list[SymbolBook]) -> list[dict[str, Any]]:
    """给库和前端。"""
    return [r.model_dump() for r in rows]


def book_from_decision(d) -> list[dict[str, Any]]:
    """读已存逐币表。"""
    raw = getattr(d, "book_json", None) or ""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def reject_opens_without_book(
    actions: list[Action],
    book: list[SymbolBook],
) -> tuple[list[Action], list[dict[str, Any]]]:
    """开仓必须有同向论点、理由、触发或失效。"""
    idx = {row.symbol: row for row in book}
    keep: list[Action] = []
    rejected: list[dict[str, Any]] = []
    for act in actions:
        if act.type != "open":
            keep.append(act)
            continue
        sid = (act.symbol or "").upper()
        row = idx.get(sid)
        if row is None:
            rejected.append({"action": act.model_dump(), "reason": "缺少该币逐币论点"})
            continue
        want = "open_long" if act.side == "long" else "open_short"
        if row.stance != want:
            rejected.append({"action": act.model_dump(), "reason": "逐币表方向与开仓不一致"})
            continue
        if len(row.why) < 6:
            rejected.append({"action": act.model_dump(), "reason": "该币没有开仓理由"})
            continue
        if not row.trigger and not row.invalidation:
            rejected.append({"action": act.model_dump(), "reason": "该币没有触发或失效条件"})
            continue
        if not (act.thesis or "").strip():
            act.thesis = row.why[:200]
        if not (act.invalidation or "").strip():
            act.invalidation = (row.invalidation or row.trigger)[:200]
        keep.append(act)
    return keep, rejected
