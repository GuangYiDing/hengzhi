"""结构化长期记忆：限额、去重、注入切片、采集结晶。"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models import Memory, utcnow

MAX_STORE = 80
MAX_INJECT = 16
MAX_LEN = 280
KINDS = {"rule", "symbol_note", "lesson", "regime", "goal", "digest", "playbook"}
# 模型只能写已验证经验；盘面/未成交计划由代码分层处理。
MODEL_KINDS = {"rule", "symbol_note", "lesson"}
VOLATILE_KINDS = {"digest", "regime"}
PIN_SOURCES = {"standing", "verified"}

# 旧版 standing 前缀，启动时换成 desk-v7 口径，避免「永远空仓」还钉在库里。
_OLD_STANDING = (
    "目标是风险调整后的权益，不是交易次数",
    "目标是风险调整后的权益。允许 3%–8% 只是参考不是上限。高风险高收益，敢开大仓高杠杆",
    "目标是风险调整后的权益。允许 3%–8% 只是参考不是上限。敢开大仓",
    "目标是风险调整后的权益。允许 3%–8% 只是参考不是上限。方向和开平",
    "开平各约4bps taker，来回约8bps",
    "止损必须挂在交易所，进程挂了也要能止住",
    "每个币单独下结论。禁止用 BTC/ETF/贪婪指数",
)

# 开机钉住的纪律，模型可参考、用户可取消钉选，但不能被模型 forget。
STANDING: list[dict] = [
    {
        "kind": "goal",
        "content": "目标是风险调整后的权益。方向和开平由你判断。单笔亏损由代码按约 1% 本金封顶，3%–8% 不是单笔目标。每个币独立判断。不要为了热闹把所有币开成同一边。不要默认 BTC。",
        "source": "standing",
    },
    {
        "kind": "rule",
        "content": "开平各约4bps taker，来回约8bps；资金费每8小时。成本自己算进预期。开仓必须写止盈价并挂到交易所，代码不代填。仓位代码只缩小不放大，不改方向和止损价。",
        "source": "standing",
    },
    {
        "kind": "rule",
        "content": "止损必须挂在交易所，进程挂了也要能止住。开仓必须带价格止损和止盈，止盈用来见好就收。有仓先管出场；没有止盈就补挂。不要因为已有多仓就把新币也开多。",
        "source": "standing",
    },
    {
        "kind": "rule",
        "content": "每个币单独下结论。禁止用 BTC、ETF 或大盘情绪给所有币开同一方向。同向第二仓必须写该币自己的价格和失效，不能复用「上升通道未背离」。多空可以同时存在。",
        "source": "standing",
    },
    {
        "kind": "rule",
        "content": "未成交的计划不是事实。盘面和新闻每轮现取，不要写进长期记忆。只有真实成交和复盘才能钉住剧本、写下教训。",
        "source": "standing",
    },
]


def inject_text(db: Session, trader_id: int, now: datetime | None = None) -> str:
    """拼 MEMORY 块，pin 优先。"""
    now = now or utcnow()
    rows = (
        db.query(Memory)
        .filter(Memory.trader_id == trader_id)
        .order_by(Memory.pin.desc(), Memory.updated_at.desc())
        .all()
    )
    lines = []
    for m in rows:
        if m.expires_at and _aware(m.expires_at) < now:
            continue
        if m.kind in VOLATILE_KINDS or m.source == "ingest":
            continue
        pin = "[pin]" if m.pin else ""
        sym = f"[{m.symbol}]" if m.symbol else ""
        lines.append(f"- {pin}[{m.kind}]{sym} {m.content}")
        if len(lines) >= MAX_INJECT:
            break
    return "\n".join(lines)


def apply_ops(db: Session, trader_id: int, ops: list[dict], source: str) -> None:
    """落地模型提案。失败静默跳过单条。"""
    for op in ops or []:
        if not isinstance(op, dict):
            continue
        kind_op = str(op.get("op") or "")
        if kind_op == "forget":
            _forget(db, trader_id, op)
        elif kind_op == "add":
            kind = str(op.get("kind") or "lesson")
            if kind not in MODEL_KINDS:
                continue
            _add(db, trader_id, op, source)


def ensure_standing(db: Session, trader_id: int) -> None:
    """钉住纪律；清掉易变盘面；把旧版未成交剧本降成本轮计划。"""
    _purge_volatile(db, trader_id)
    _demote_unverified_playbooks(db, trader_id)
    _soften_verified_sizes(db, trader_id)
    old = (
        db.query(Memory)
        .filter(Memory.trader_id == trader_id, Memory.source == "standing")
        .all()
    )
    by_prefix = {(item["kind"], item["content"][:24]): item for item in STANDING}
    seen: set[tuple[str, str]] = set()
    for m in old:
        key = (m.kind, m.content[:24])
        item = by_prefix.get(key)
        if item:
            m.content = item["content"][:MAX_LEN]
            m.pin = 1
            m.source = "standing"
            seen.add(key)
            continue
        if any(m.content.startswith(p) for p in _OLD_STANDING):
            db.delete(m)
    db.flush()
    exist = {
        (m.kind, m.content[:24])
        for m in db.query(Memory).filter(Memory.trader_id == trader_id).all()
    }
    for item in STANDING:
        key = (item["kind"], item["content"][:24])
        if key in seen or key in exist:
            continue
        db.add(
            Memory(
                trader_id=trader_id,
                kind=item["kind"],
                symbol=None,
                content=item["content"][:MAX_LEN],
                source=item["source"],
                pin=1,
                confidence=1.0,
            )
        )
    db.flush()


def _purge_volatile(db: Session, trader_id: int) -> None:
    """盘面和新闻摘要每轮现取，不进长期记忆。"""
    rows = db.query(Memory).filter(Memory.trader_id == trader_id).all()
    for m in rows:
        if m.kind in VOLATILE_KINDS:
            db.delete(m)
        elif m.source == "ingest" and m.kind == "symbol_note":
            db.delete(m)
    db.flush()


def _demote_unverified_playbooks(db: Session, trader_id: int) -> None:
    """旧版把 hold 钉成剧本，降级为本轮计划。"""
    rows = (
        db.query(Memory)
        .filter(Memory.trader_id == trader_id, Memory.kind == "playbook")
        .all()
    )
    for m in rows:
        if m.source == "verified":
            continue
        if m.source in {"playbook", "cycle", None, ""}:
            m.source = "working"
            m.pin = 0
    db.flush()


def _soften_verified_sizes(db: Session, trader_id: int) -> None:
    """旧剧本把 20% 保证金写进去，模型会照抄。改成提示勿照抄仓位。"""
    rows = (
        db.query(Memory)
        .filter(Memory.trader_id == trader_id, Memory.kind == "playbook", Memory.source == "verified")
        .all()
    )
    for m in rows:
        text = m.content or ""
        if "勿照抄" in text or "size=" not in text:
            continue
        cleaned = re.sub(r"\s*size=\S+", "", text).strip()
        m.content = f"{cleaned} 仓位已按当时风险预算，勿照抄"[:MAX_LEN]
    db.flush()


def upsert(
    db: Session,
    trader_id: int,
    *,
    kind: str,
    content: str,
    symbol: str | None = None,
    source: str = "ingest",
    pin: int = 0,
) -> None:
    """按 kind+symbol+source 更新一条采集记忆，避免刷屏。"""
    content = (content or "").strip()[:MAX_LEN]
    if not content:
        return
    if kind not in KINDS:
        kind = "lesson"
    if source not in PIN_SOURCES:
        pin = 0
    q = db.query(Memory).filter(
        Memory.trader_id == trader_id,
        Memory.kind == kind,
        Memory.source == source,
    )
    if symbol:
        q = q.filter(Memory.symbol == symbol)
    else:
        q = q.filter(Memory.symbol.is_(None))
    row = q.order_by(Memory.updated_at.desc()).first()
    if row:
        row.content = content
        row.updated_at = utcnow()
        if pin:
            row.pin = 1
        return
    _add(db, trader_id, {"kind": kind, "content": content, "symbol": symbol}, source)
    if pin:
        added = (
            db.query(Memory)
            .filter(Memory.trader_id == trader_id, Memory.kind == kind, Memory.source == source)
            .order_by(Memory.id.desc())
            .first()
        )
        if added:
            added.pin = 1


def crystallize_lesson(db: Session, trader_id: int, pos, data: dict | None = None) -> None:
    """平仓后写教训；盈利则刷新该品种已验证剧本。无成交不调用。"""
    data = data or {}
    pnl = float(getattr(pos, "realized_pnl", 0) or 0)
    symbol = (getattr(pos, "symbol", None) or "").upper() or None
    side = getattr(pos, "side", "") or ""
    reason = getattr(pos, "exit_reason", "") or ""
    grade = str(data.get("grade") or "")
    thesis = (getattr(pos, "thesis", None) or "")[:80]
    extra = str(data.get("what_failed") or data.get("rule") or "").strip()[:80]
    tag = "赚" if pnl > 0 else "亏" if pnl < 0 else "平"
    content = f"{tag} {side} {reason} pnl={pnl:.2f}".strip()
    if grade:
        content += f" {grade}"
    if thesis:
        content += f"：{thesis}"
    if extra:
        content += f" | {extra}"
    _add(
        db,
        trader_id,
        {"kind": "lesson", "content": content[:MAX_LEN], "symbol": symbol, "confidence": 0.7},
        "review",
    )
    plan = (getattr(pos, "invalidation", None) or getattr(pos, "thesis", None) or "").strip()
    if pnl > 0 and plan and symbol:
        upsert(
            db,
            trader_id,
            kind="playbook",
            content=f"{side} 已验证出场赚 {pnl:.2f} 失效:{plan}"[:MAX_LEN],
            symbol=symbol,
            source="verified",
            pin=1,
        )


def _add(db: Session, trader_id: int, op: dict, source: str) -> None:
    """新增或续命近义条。"""
    content = str(op.get("content") or "").strip()[:MAX_LEN]
    if not content:
        return
    kind = str(op.get("kind") or "lesson")
    if kind not in KINDS:
        kind = "lesson"
    symbol = (op.get("symbol") or None) or None
    exist = db.query(Memory).filter(Memory.trader_id == trader_id).all()
    for m in exist:
        if content in m.content or m.content in content:
            m.updated_at = utcnow()
            return
    live = [m for m in exist if m.pin or not m.expires_at or _aware(m.expires_at) > utcnow()]
    if len(live) >= MAX_STORE:
        victim = next((m for m in exist if not m.pin), None)
        if victim is None:
            return
        db.delete(victim)
    db.add(
        Memory(
            trader_id=trader_id,
            kind=kind,
            symbol=symbol,
            content=content,
            source=source,
            pin=0,
            confidence=float(op.get("confidence") or 0.5),
        )
    )
    db.flush()


def _forget(db: Session, trader_id: int, op: dict) -> None:
    """按 id 或子串删一条，pin 不能被模型删。"""
    mid = op.get("id")
    q = db.query(Memory).filter(Memory.trader_id == trader_id, Memory.pin == 0)
    if mid:
        row = q.filter(Memory.id == int(mid)).first()
        if row:
            db.delete(row)
        return
    needle = str(op.get("content") or "")
    if not needle:
        return
    row = q.filter(Memory.content.contains(needle)).first()
    if row:
        db.delete(row)


def list_all(db: Session, trader_id: int) -> list[Memory]:
    """给 API 的全量列表。"""
    return (
        db.query(Memory)
        .filter(Memory.trader_id == trader_id)
        .order_by(Memory.pin.desc(), Memory.updated_at.desc())
        .all()
    )


def delete_one(db: Session, trader_id: int, mem_id: int) -> bool:
    """删除一条记忆。"""
    row = db.query(Memory).filter(Memory.id == mem_id, Memory.trader_id == trader_id).first()
    if not row:
        return False
    db.delete(row)
    return True


def set_pin(db: Session, trader_id: int, mem_id: int, pin: int) -> Memory | None:
    """用户钉选。"""
    row = db.query(Memory).filter(Memory.id == mem_id, Memory.trader_id == trader_id).first()
    if not row:
        return None
    row.pin = 1 if pin else 0
    row.updated_at = utcnow()
    return row


def _aware(dt: datetime) -> datetime:
    """SQLite 取出来可能没 tz。"""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt
