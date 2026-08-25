"""决策前简报：把库里的纪律、剧本、盘面压成一段中文，不给模型工具。"""

from __future__ import annotations

import json
from datetime import timedelta

from sqlalchemy.orm import Session

from app.circuit import day_anchor_equity, metrics
from app.memory import upsert
from app.models import AuxSnap, Decision, FactorSnap, Memory, Observation, Position, Trader, utcnow
from app.schemas import Action
from app.universe import SKIP_THEMES, active_symbols

MAX_BRIEF = 2400
SESSION_MAX = 1800


def build_brief(db: Session, trader: Trader, snap, trigger: str = "sched", markets=None) -> str:
    """拼 BRIEF。扫描用本轮行情；新闻走 NEWS 块，这里不重复。"""
    parts: list[str] = []
    disc = _lines_kind(db, trader.id, {"goal", "rule"}, pinned_first=True, limit=6)
    if disc:
        parts.append("纪律")
        parts.extend(disc)
    mix = _book_mix(snap)
    if mix:
        parts.append("持仓方向")
        parts.extend(mix)
    scan = _scan_lines(db, trader.id, markets)
    if scan:
        parts.append("本轮扫描（按异动排序，优先这些币，不要默认 BTC）")
        parts.extend(scan)
    extra = _hot_outside(db, trader.id)
    if extra:
        parts.append("可加（成交额前列、尚未启用；free 可用 universe_ops add，同轮可开）")
        parts.extend(extra)
    parts.append("盘面")
    parts.extend(_regime_lines(db, trader, snap, trigger))
    watch = _watch_lines(db, trader.id)
    if watch:
        parts.append("异动")
        parts.extend(watch)
    text = "\n".join(parts).strip()
    return text[:MAX_BRIEF] if text else "(收集中)"


def build_session(db: Session, trader: Trader, snap) -> str:
    """已知近况：上轮论点、持仓、刚平、计划。不贴旧 thought 长文。"""
    parts: list[str] = []
    last = (
        db.query(Decision)
        .filter(Decision.trader_id == trader.id)
        .order_by(Decision.id.desc())
        .first()
    )
    if last:
        kind = getattr(last, "kind", None) or "trade"
        parts.append("上轮")
        parts.append(f"- #{last.cycle} {kind} 已记入下列论点，勿重写综述")
        rows = _last_book_lines(last)
        if _book_all_skip(last):
            parts.append("- 上轮全 skip。禁止原样抄远价回踩。按现价重写 trigger，贴近就开。")
        n_flat = _flat_streak(db, trader.id)
        if n_flat >= 2:
            parts.append(f"- 已连续 {n_flat} 轮空仓。本轮按现价至少开一笔；画不出止损的币才 skip。")
        if rows:
            parts.append("上轮论点（已知，只核对触发是否到达；过远的触发本轮重写）")
            parts.extend(rows)
    pos = list(getattr(snap, "positions", None) or [])
    if pos:
        parts.append("持仓论点")
        for p in pos:
            name = str(getattr(p, "symbol", "") or "").replace("USDT", "")
            th = (getattr(p, "thesis", None) or "")[:72]
            inv = (getattr(p, "invalidation", None) or "")[:56]
            parts.append(f"- {name} {getattr(p, 'side', '?')} 论点:{th or '—'} 失效:{inv or '—'}")
    cutoff = utcnow() - timedelta(hours=2)
    closed = (
        db.query(Position)
        .filter(
            Position.trader_id == trader.id,
            Position.status == "closed",
            Position.closed_at.isnot(None),
            Position.closed_at >= cutoff,
        )
        .order_by(Position.closed_at.desc())
        .limit(3)
        .all()
    )
    if closed:
        parts.append("刚平（两小时内；同向要该币新触发，不是永久禁开）")
        for p in closed:
            name = (p.symbol or "").replace("USDT", "")
            pnl = float(p.realized_pnl or 0)
            parts.append(f"- {name} {p.side} pnl={pnl:.2f} {p.exit_reason or ''}")
    verified = _book_lines(db, trader.id, "verified", 4)
    if verified:
        parts.append("已验证出场（仓位是当时风险预算，不要照抄 size）")
        parts.extend(verified)
    working = _book_lines(db, trader.id, "working", 3)
    if working:
        parts.append("本轮计划（未成交，勿当事实）")
        for line in working:
            if "空仓等待" in line and len(line) > 80:
                parts.append("- 空仓等待。计划见上轮论点，勿复述综述。")
            else:
                parts.append(line[:120])
    lessons = _lines_kind(db, trader.id, {"lesson"}, pinned_first=True, limit=1)
    if lessons:
        parts.append("教训（历史参考，不是本轮禁开）")
        parts.extend(lessons)
    text = "\n".join(parts).strip()
    return text[:SESSION_MAX] if text else ""


def save_playbooks(
    db: Session,
    trader_id: int,
    thought: str,
    actions: list[Action],
    accepted: list | None = None,
) -> int:
    """未成交写入本轮计划；真实成交才钉已验证剧本。"""
    accepted_opens: dict[str, dict] = {}
    for item in accepted or []:
        if not isinstance(item, dict):
            continue
        raw = item.get("action") or {}
        if raw.get("type") == "open" and raw.get("symbol"):
            accepted_opens[str(raw["symbol"]).upper()] = raw
    accepted_syms = set(accepted_opens)
    db.query(Memory).filter(
        Memory.trader_id == trader_id,
        Memory.kind == "playbook",
        Memory.source == "working",
    ).delete(synchronize_session=False)
    db.flush()
    n = 0
    used: set[str] = set()
    for act in actions or []:
        if act.type not in {"hold", "open"}:
            continue
        plan = _plan_text(act, thought)
        sym = (act.symbol or "").upper()
        filled = act.type == "open" and bool(sym) and sym in accepted_syms
        if not filled and not plan:
            continue
        if filled:
            got = accepted_opens.get(sym) or {}
            size = got.get("size_pct", act.size_pct)
            sl = got.get("stop_loss", act.stop_loss)
            tp = got.get("take_profit", act.take_profit)
            side = got.get("side") or act.side or "?"
            content = (
                f"{side} 已成交 风险裁后size={size if size is not None else '?'}% "
                f"SL={sl} TP={tp} 失效:{act.invalidation or plan or thought or ''} 勿照抄仓位"
            )
            upsert(
                db,
                trader_id,
                kind="playbook",
                content=content[:280],
                symbol=sym,
                source="verified",
                pin=1,
            )
            used.add(sym)
            n += 1
            continue
        if act.type == "open":
            content = (
                f"计划 {act.side or '?'} size={act.size_pct or '?'}% 未成交 "
                f"失效:{act.invalidation or plan}"
            )
        else:
            content = f"空仓等待：{plan}"
        upsert(
            db,
            trader_id,
            kind="playbook",
            content=content[:280],
            symbol=sym or None,
            source="working",
            pin=0,
        )
        used.add(sym or "_")
        n += 1
    if thought and not used:
        upsert(
            db,
            trader_id,
            kind="playbook",
            content="空仓等待。计划见上轮论点，勿复述综述。",
            symbol=None,
            source="working",
            pin=0,
        )
        n += 1
    return n


def _plan_text(act: Action, thought: str) -> str:
    """优先用 invalidation，其次论点，再 thought。"""
    for raw in (act.invalidation, act.thesis, thought):
        text = (raw or "").strip()
        if len(text) >= 8:
            return text[:240]
    return ""


def _book_lines(db: Session, trader_id: int, source: str, limit: int) -> list[str]:
    """按来源取剧本：verified 已成交，working 未成交。"""
    rows = (
        db.query(Memory)
        .filter(
            Memory.trader_id == trader_id,
            Memory.kind == "playbook",
            Memory.source == source,
        )
        .order_by(Memory.pin.desc(), Memory.updated_at.desc())
        .limit(limit)
        .all()
    )
    return [f"- [{m.symbol or '-'}] {m.content}" for m in rows]


def _lines_kind(db: Session, trader_id: int, kinds: set[str], pinned_first: bool, limit: int) -> list[str]:
    """某几类记忆。"""
    q = db.query(Memory).filter(Memory.trader_id == trader_id, Memory.kind.in_(kinds))
    if pinned_first:
        q = q.order_by(Memory.pin.desc(), Memory.updated_at.desc())
    else:
        q = q.order_by(Memory.updated_at.desc())
    lines = []
    for m in q.limit(limit):
        lines.append(f"- [{m.kind}] {m.content}")
    return lines


def _scan_lines(db: Session, trader_id: int, markets=None) -> list[str]:
    """按 RSI/资金费/24h/新闻给本轮候选排序。有本轮行情时用实时值。"""
    from app.news import recent_for_api, tag_symbols

    news_hits: dict[str, int] = {}
    for n in recent_for_api(db, 16):
        for sym in tag_symbols(n.title or ""):
            news_hits[sym] = news_hits.get(sym, 0) + 1
    tick = _ticker24(db, trader_id)
    ranked: list[tuple[float, str]] = []
    details: dict[str, str] = {}
    for sym in active_symbols():
        fs = (
            db.query(FactorSnap)
            .filter(FactorSnap.trader_id == trader_id, FactorSnap.symbol == sym)
            .order_by(FactorSnap.id.desc())
            .first()
        )
        score = 0.0
        why: list[str] = []
        mark = None
        rsi = fs.rsi if fs else None
        funding = fs.funding if fs else None
        if fs:
            mark = fs.mark
        live = markets.get(sym) if isinstance(markets, dict) else None
        if live is not None:
            mark = getattr(live, "mark", mark)
            funding = getattr(live, "funding", funding)
            i15 = (getattr(live, "by_interval", None) or {}).get("15m")
            if i15 is not None and getattr(i15, "rsi", None) is not None:
                rsi = i15.rsi
        if rsi is not None:
            if rsi >= 70:
                score += 3
                why.append(f"RSI{rsi:.0f}偏高")
            elif rsi <= 30:
                score += 3
                why.append(f"RSI{rsi:.0f}偏低")
            else:
                score += abs(rsi - 50) / 25
        if funding is not None and abs(funding) >= 0.00025:
            score += 2
            why.append(f"资金费{funding:.4g}")
        row = tick.get(sym) if isinstance(tick.get(sym), dict) else {}
        try:
            chg = float((row or {}).get("chg"))
        except (TypeError, ValueError):
            chg = None
        if chg is not None and abs(chg) >= 3:
            score += min(abs(chg) / 3.0, 3.0)
            why.append(f"24h{chg:+.1f}%")
        n_hit = news_hits.get(sym) or 0
        if n_hit:
            score += min(n_hit, 3)
            why.append(f"新闻{n_hit}")
        name = sym.replace("USDT", "")
        mark_s = f"{mark:.6g}" if mark else "—"
        details[sym] = f"- {name} 分={score:.1f} mark={mark_s} " + ("；".join(why[:4]) or "中性")
        ranked.append((score, sym))
    ranked.sort(key=lambda x: -x[0])
    return [details[sym] for _sc, sym in ranked[:8]]


def _ticker24(db: Session, trader_id: int) -> dict:
    """最近一次 24h 涨跌成交。"""
    row = (
        db.query(AuxSnap)
        .filter(AuxSnap.trader_id == trader_id, AuxSnap.feed_id == "aux_ticker24")
        .order_by(AuxSnap.id.desc())
        .first()
    )
    if not row or not row.payload:
        return {}
    try:
        data = json.loads(row.payload)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _hot_outside(db: Session, trader_id: int) -> list[str]:
    """成交额前列但未启用的品种，给 universe_ops 用。"""
    tick = _ticker24(db, trader_id)
    hot = tick.get("_hot") if isinstance(tick.get("_hot"), list) else []
    enabled = set(active_symbols())
    lines = []
    for it in hot:
        if not isinstance(it, dict):
            continue
        sid = str(it.get("id") or "")
        if not sid.endswith("USDT") or sid in enabled:
            continue
        name = sid.replace("USDT", "")
        if name in SKIP_THEMES:
            continue
        try:
            chg = float(it.get("chg")) if it.get("chg") is not None else None
        except (TypeError, ValueError):
            chg = None
        try:
            vol = float(it.get("quote_vol")) if it.get("quote_vol") is not None else None
        except (TypeError, ValueError):
            vol = None
        chg_s = f"{chg:+.1f}%" if chg is not None else "—"
        vol_s = f"{vol:.3g}" if vol is not None else "—"
        lines.append(f"- {name} 24h={chg_s} vol={vol_s}")
        if len(lines) >= 6:
            break
    return lines


def _book_mix(snap) -> list[str]:
    """现有多空篮子，提醒不要再同向跟风。"""
    pos = list(getattr(snap, "positions", None) or [])
    if not pos:
        return []
    longs = [str(p.symbol).replace("USDT", "") for p in pos if getattr(p, "side", "") == "long"]
    shorts = [str(p.symbol).replace("USDT", "") for p in pos if getattr(p, "side", "") == "short"]
    lines = [
        f"- 现有仓 多{len(longs)}空{len(shorts)} 多=[{','.join(longs) or '无'}] 空=[{','.join(shorts) or '无'}]"
    ]
    if len(longs) >= 2 and not shorts:
        lines.append("- 已是同向多头篮子：再开多必须是该币独立结构，禁止用大盘风险偏好当理由")
    elif len(shorts) >= 2 and not longs:
        lines.append("- 已是同向空头篮子：再开空必须是该币独立结构，禁止用大盘风险偏好当理由")
    return lines


def _regime_lines(db: Session, trader: Trader, snap, trigger: str) -> list[str]:
    """情绪、回撤、采集摘要。"""
    lines = [f"- 触发={trigger}"]
    if snap is not None:
        if getattr(snap, "circuit", False):
            lines.append(f"- 熔断中暂停开仓：{snap.circuit_reason}")
        day_start = day_anchor_equity(db, trader)
        m = metrics(float(getattr(snap, "equity", 0) or 0), trader.peak_equity, day_start)
        if m.get("day_pnl") is not None:
            lines.append(
                f"- 当日盈亏={m['day_pnl']:.2f} 回撤={m['drawdown']:.2%} 峰值={trader.peak_equity or snap.equity}"
            )
    for fid, name in (
        ("aux_fng", "恐慌贪婪"),
        ("aux_mktcap", "市值占比"),
        ("aux_taker", "主动买卖"),
        ("aux_ls_global", "全局多空"),
        ("aux_ls_top_account", "大户账户"),
        ("aux_ls_top_position", "大户持仓"),
        ("aux_depth", "盘口"),
        ("aux_oi_hist", "OI变化"),
        ("aux_ticker24", "24h涨跌"),
        ("aux_calendar", "宏观日历"),
    ):
        row = (
            db.query(AuxSnap)
            .filter(AuxSnap.trader_id == trader.id, AuxSnap.feed_id == fid)
            .order_by(AuxSnap.id.desc())
            .first()
        )
        if row and row.text:
            lines.append(f"- {name}：{row.text[:160]}")
    return lines


def _watch_lines(db: Session, trader_id: int) -> list[str]:
    """最近一次结构异动。"""
    from app.ingest import watch_label

    row = (
        db.query(Observation)
        .filter(Observation.trader_id == trader_id, Observation.kind == "watch")
        .order_by(Observation.id.desc())
        .first()
    )
    if not row or not row.content:
        return []
    labels = [watch_label(x) for x in str(row.content).split(",") if x]
    if not labels:
        return []
    return ["- " + "；".join(labels[:6])]


def _book_all_skip(d: Decision) -> bool:
    """上一轮逐币表是否全是 skip。"""
    from app.book import book_from_decision

    rows = book_from_decision(d)
    return bool(rows) and all((r.get("stance") or "skip") == "skip" for r in rows)


def _flat_streak(db: Session, trader_id: int) -> int:
    """最近连续多少轮没有 open。"""
    rows = (
        db.query(Decision)
        .filter(Decision.trader_id == trader_id)
        .order_by(Decision.id.desc())
        .limit(8)
        .all()
    )
    n = 0
    for d in rows:
        try:
            acts = json.loads(d.actions_json or "[]")
        except json.JSONDecodeError:
            acts = []
        if any(isinstance(a, dict) and a.get("type") == "open" for a in acts):
            break
        n += 1
    return n


def _last_book_lines(d: Decision) -> list[str]:
    """上一轮逐币表压成短行。"""
    from app.book import book_from_decision

    rows = book_from_decision(d)
    out: list[str] = []
    for r in rows[:16]:
        name = str(r.get("symbol") or "").replace("USDT", "")
        stance = r.get("stance") or "skip"
        why = (r.get("why") or "").replace("\n", " ").strip()[:40]
        trig = (r.get("trigger") or "").replace("\n", " ").strip()[:28]
        bit = f"- {name} {stance}"
        if why:
            bit += f" {why}"
        if trig:
            bit += f" 触发:{trig}"
        out.append(bit)
    return out
