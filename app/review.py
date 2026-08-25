"""复盘：平仓必有记录；无模型 key 时用规则模板，证据链不断。"""

from __future__ import annotations

import json

from sqlalchemy.orm import Session

from app.llm import LLMError, complete, parse_output
from app.memory import apply_ops, crystallize_lesson
from app.models import Position, Review, utcnow



def review_trade(db: Session, trader_id: int, pos: Position, extra_market: str = "") -> Review | None:
    """幂等生成交易复盘。"""
    exist = (
        db.query(Review)
        .filter(Review.trader_id == trader_id, Review.kind == "trade", Review.position_id == pos.id)
        .first()
    )
    if exist:
        return exist
    r_mult = None
    entry = float(getattr(pos, "entry_price", None) or getattr(pos, "entry", 0) or 0)
    if pos.stop_loss and abs(entry - pos.stop_loss) > 0 and pos.qty:
        r = abs(entry - pos.stop_loss) * pos.qty
        r_mult = pos.realized_pnl / r if r else None
    payload = {
        "symbol": pos.symbol,
        "side": pos.side,
        "entry": entry,
        "exit": pos.exit_price,
        "reason": pos.exit_reason,
        "thesis": pos.thesis,
        "bear_case": pos.bear_case,
        "invalidation": pos.invalidation,
        "sl": pos.stop_loss,
        "tp": pos.take_profit,
        "pnl": pos.realized_pnl,
        "fees": pos.fees,
        "mfe": pos.mfe,
        "mae": pos.mae,
        "r_multiple": r_mult,
        "market": extra_market,
    }
    parsed = None
    try:
        raw, _ms = complete(
            "You write post-trade reviews in Chinese JSON only: "
            '{"grade":"A-F","thesis_valid":true,"title":"...","what_happened":"...","what_worked":"...","what_failed":"...","rule":"...","memory_ops":[]}',
            json.dumps(payload, ensure_ascii=False),
        )
        parsed = parse_output(raw)
        # parse_output 要 actions；复盘 JSON 不同，再手拆
        data = json.loads(raw) if raw.strip().startswith("{") else {}
    except (LLMError, json.JSONDecodeError):
        data = _rule_template(pos, r_mult)
    if not isinstance(data, dict) or "grade" not in data:
        data = _rule_template(pos, r_mult)
    body = (
        f"## {data.get('title') or pos.symbol}\n\n"
        f"- 出场：{pos.exit_reason} @ {pos.exit_price}\n"
        f"- 盈亏：{pos.realized_pnl:.4f}  手续费 {pos.fees:.4f}\n"
        f"- MFE/MAE：{pos.mfe:.6g} / {pos.mae:.6g}\n"
        f"- R：{r_mult if r_mult is not None else 'n/a'}\n"
        f"- 论点：{pos.thesis}\n"
        f"- 空方：{pos.bear_case}\n\n"
        f"**发生了什么** {data.get('what_happened','')}\n\n"
        f"**有效** {data.get('what_worked','')}\n\n"
        f"**失效** {data.get('what_failed','')}\n\n"
        f"**纪律** {data.get('rule','')}\n"
    )
    row = Review(
        trader_id=trader_id,
        kind="trade",
        position_id=pos.id,
        title=str(data.get("title") or f"{pos.symbol} {pos.exit_reason}"),
        body=body,
        grade=str(data.get("grade") or "")[:8] or None,
        thesis_valid=1 if data.get("thesis_valid") else 0 if "thesis_valid" in data else None,
    )
    db.add(row)
    db.flush()
    crystallize_lesson(db, trader_id, pos, data)
    ops = data.get("memory_ops") or (parsed.memory_ops if parsed else [])
    apply_ops(db, trader_id, ops, source=f"review:{row.id}")
    db.commit()
    db.refresh(row)
    return row


def _rule_template(pos: Position, r_mult: float | None) -> dict:
    """无 LLM 时的规则复盘。"""
    reason = pos.exit_reason or ""
    if reason == "liquidation":
        grade, title, failed = "F", "强平", "杠杆或止损不够，被交易所清掉。"
        valid = False
    elif reason == "stop_loss":
        grade, title, failed = "C", "止损执行", "价格路径打到计划止损。"
        valid = True
    elif reason == "take_profit":
        grade, title, failed = "B", "止盈", ""
        valid = True
    elif reason == "giveback":
        grade, title, failed = "C", "回吐平仓", "利润从峰值吐回超过阈值。"
        valid = True
    elif reason == "panic":
        grade, title, failed = "C", "紧急全平", "人工或安全阀。"
        valid = None
    else:
        grade, title, failed = "C", "平仓", ""
        valid = None
    return {
        "grade": grade,
        "thesis_valid": valid,
        "title": f"{pos.symbol} {title}",
        "what_happened": f"{pos.side} {pos.symbol} 以 {pos.exit_reason} 结束，净盈亏 {pos.realized_pnl:.4f}。",
        "what_worked": "止损按计划" if reason == "stop_loss" else "有完整论点与出场",
        "what_failed": failed,
        "rule": "没有失效条件不开仓；止损交给交易所。",
        "memory_ops": [],
    }


def session_review(db: Session, trader_id: int, closed: list[Position], equity_start: float, equity_end: float, mdd: float) -> Review:
    """会话复盘：统计代码算，模型只写行为。"""
    n = len(closed)
    wins = [p for p in closed if p.realized_pnl > 0]
    losses = [p for p in closed if p.realized_pnl < 0]
    gp = sum(p.realized_pnl for p in wins)
    gl = abs(sum(p.realized_pnl for p in losses))
    pf = (gp / gl) if gl > 0 else None
    stats = {
        "n": n,
        "win_rate": (len(wins) / n) if n else 0,
        "avg_pnl": (sum(p.realized_pnl for p in closed) / n) if n else 0,
        "profit_factor": pf,
        "max_win": max((p.realized_pnl for p in closed), default=0),
        "max_loss": min((p.realized_pnl for p in closed), default=0),
        "by_reason": {},
        "equity_start": equity_start,
        "equity_end": equity_end,
        "mdd": mdd,
    }
    for p in closed:
        k = p.exit_reason or "?"
        stats["by_reason"][k] = stats["by_reason"].get(k, 0) + 1
    comment = ""
    try:
        raw, _ = complete(
            "评论交易行为，用中文 JSON：{\"title\":\"...\",\"body\":\"...\"}。"
            "禁止改写统计数字，数字已经算好。",
            json.dumps(stats, ensure_ascii=False),
        )
        data = json.loads(raw)
        comment = str(data.get("body") or "")
        title = str(data.get("title") or "会话复盘")
    except Exception:
        title = "会话复盘"
        comment = "模型不可用，仅保留统计。"
    body = (
        f"- 笔数 {n}  胜率 {stats['win_rate']:.1%}\n"
        f"- 平均盈亏 {stats['avg_pnl']:.4f}  PF {stats['profit_factor']}\n"
        f"- 权益 {equity_start:.2f} → {equity_end:.2f}  回撤 {mdd:.2%}\n"
        f"- 出场 {stats['by_reason']}\n\n{comment}"
    )
    row = Review(trader_id=trader_id, kind="session", title=title, body=body)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row
