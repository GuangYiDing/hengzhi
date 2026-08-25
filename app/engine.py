"""交易循环：先对账币安，再问模型，再风控，再真下单。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.binance_client import BinanceClient, BinanceError
from app.config import settings
from app.db import SessionLocal
from app.llm import LLMError, complete, parse_output, ping as llm_ping
from app.market import _fetch_one, fetch_universe, fmt_market_block
from app.book import book_dump, reject_opens_without_book
from app.brief import build_brief, build_session, save_playbooks
from app.memory import apply_ops, ensure_standing
from app.models import Decision, EquitySnap, Fill, Position, Review, Trader, utcnow
from app.delta import format_changed, format_news_delta, last_book_rows, last_decision
from app.news import refresh as news_refresh
from app.circuit import apply_circuit
from app.notify import event as notify
from app.alloc import alloc_usdt, budget_left, equity_target, network_name, used_margin, working_equity
from app.prompts import PROMPT_VERSION, build_user_prompt, system_prompt
from app.review import review_trade
from app.risk import evaluate, sort_actions
from app.schemas import Action, FillEvent, OpenOrder, PositionView
from app.venue import BinanceVenue, estimate_taker_fee

# 单飞锁，禁止两轮重叠。
_lock = asyncio.Lock()
_busy = False


def busy() -> bool:
    """前端 busy 位。"""
    return _busy


def get_or_create_trader(db: Session, network: str | None = None) -> Trader:
    """每个网络一行交易员，测试网和正式网互不覆盖。"""
    net = network_name(network)
    t = db.query(Trader).filter(Trader.network == net).first()
    if t:
        t.model = settings.llm_model
        t.prompt_version = PROMPT_VERSION
        ensure_standing(db, t.id)
        db.commit()
        return t
    t = Trader(
        name=f"desk-{net}",
        model=settings.llm_model,
        network=net,
        prompt_version=PROMPT_VERSION,
    )
    db.add(t)
    db.commit()
    db.refresh(t)
    ensure_standing(db, t.id)
    db.commit()
    return t


def running_traders(db: Session) -> list[Trader]:
    """正在自动交易的各网交易员。"""
    return db.query(Trader).filter(Trader.running == 1).all()


def is_predicting(trader: Trader) -> bool:
    """仅预测、不下单。"""
    return bool(getattr(trader, "predicting", 0))


def is_scheduled(trader: Trader) -> bool:
    """例行循环是否该跑：交易或仅预测。"""
    return bool(trader.running or is_predicting(trader))


def scheduled_traders(db: Session) -> list[Trader]:
    """交易或仅预测已打开的各网交易员。"""
    return db.query(Trader).filter(or_(Trader.running == 1, Trader.predicting == 1)).all()


def scheduled_since(trader: Trader):
    """本轮自动从何时算起。"""
    if trader.running:
        return getattr(trader, "running_since", None)
    if is_predicting(trader):
        return getattr(trader, "predicting_since", None)
    return None


def clear_automation(trader: Trader) -> None:
    """停掉交易和仅预测。"""
    trader.running = 0
    trader.running_since = None
    trader.predicting = 0
    trader.predicting_since = None


def overlays(db: Session, trader: Trader) -> list[PositionView]:
    """本地开仓覆盖层。"""
    rows = db.query(Position).filter(Position.trader_id == trader.id, Position.status == "open").all()
    out = []
    for p in rows:
        ago = 0
        if trader.cycle_count and p.decision_id:
            ago = max(0, 1)
        protect = "ok"
        if p.stop_loss and not (p.sl_order_id or "").strip():
            protect = "no_sl"
        elif not p.stop_loss:
            protect = "bare"
        out.append(
            PositionView(
                symbol=p.symbol,
                side=p.side,
                qty=p.qty,
                entry=p.entry_price,
                leverage=p.leverage,
                margin=p.margin,
                upnl=0,
                mark=0,
                stop_loss=p.stop_loss,
                take_profit=p.take_profit,
                thesis=p.thesis,
                bear_case=p.bear_case,
                invalidation=p.invalidation,
                opened_cycle_ago=ago,
                protect=protect,
            )
        )
    return out


def account_target_hit(equity: float, network: str | None = None) -> bool:
    """权益是否已达设定目标。"""
    t = equity_target(network)
    return t > 0 and float(equity or 0) >= t


def apply_account_target(db: Session, trader: Trader, venue, snap) -> bool:
    """达到权益目标则先平仓，再停止自动。"""
    if not trader.running:
        return False
    sleeve = working_equity(snap, trader.network)
    if not account_target_hit(sleeve, trader.network):
        return False
    tgt = equity_target(trader.network)
    fails: list[str] = []
    for p in list(snap.positions or []):
        try:
            ev = venue.close(p.symbol, p.qty, p.side, "target")
            _record_close(db, trader, ev, "target")
        except Exception as exc:  # noqa: BLE001
            fails.append(p.symbol)
            notify("目标平仓失败", f"{p.symbol} {exc}")
    trader.running = 0
    msg = f"权益 {sleeve:.2f} 达到目标 {tgt:.0f}，已全平停手"
    if fails:
        msg += f"；待补平 {','.join(fails)}"
    trader.stop_reason = msg
    db.commit()
    notify("目标达成", msg)
    return True


def retry_target_flatten(db: Session, trader: Trader, venue, snap) -> int:
    """目标停手后若还有仓，补平。"""
    if trader.running or not (trader.stop_reason or "").startswith("权益"):
        return 0
    n = 0
    for p in list(snap.positions or []):
        try:
            ev = venue.close(p.symbol, p.qty, p.side, "target")
            _record_close(db, trader, ev, "target")
            n += 1
        except Exception as exc:  # noqa: BLE001
            notify("目标补平失败", f"{p.symbol} {exc}")
    if n:
        trader.stop_reason = (trader.stop_reason or "已达目标") + f"；补平 {n} 个"
        db.commit()
    return n


_WAIT_TRIGGERS = {"start", "boot", "manual"}


async def run_cycle(trigger: str = "manual", network: str | None = None, intent: str | None = None) -> dict:
    """跑一轮。例行撞锁就跳过；启动/预测会等锁，避免第一轮被悄悄丢掉。intent=predict 时只记录观点、不下单。"""
    global _busy
    if _lock.locked() and trigger not in _WAIT_TRIGGERS:
        return {"ok": False, "error": "skipped_overlap"}
    async with _lock:
        _busy = True
        try:
            return await asyncio.to_thread(_run_cycle_sync, trigger, network, intent)
        finally:
            _busy = False


def _run_cycle_sync(trigger: str, network: str | None = None, intent: str | None = None) -> dict:
    """同步循环体，供 to_thread。"""
    db = SessionLocal()
    try:
        trader = get_or_create_trader(db, network)
        venue = BinanceVenue(network=trader.network)
        client = venue.client
        try:
            markets = fetch_universe(client)
        except Exception as exc:
            trader.last_error = f"行情失败: {exc}"
            db.commit()
            return {"ok": False, "error": trader.last_error}

        try:
            news_refresh(db)
        except Exception:
            pass

        try:
            snap = venue.snapshot(overlays(db, trader))
        except Exception as exc:
            trader.last_error = f"账户失败: {exc}"
            db.commit()
            return {"ok": False, "error": trader.last_error}

        from app.account import sync_venue_account

        sync_venue_account(db, trader, live_equity=snap.equity)
        if trader.starting_equity is None and snap.equity > 0:
            cap = alloc_usdt(trader.network)
            trader.starting_equity = min(cap, snap.equity) if cap > 0 else snap.equity

        do_trade = bool(trader.running) and intent != "predict"
        if do_trade and apply_account_target(db, trader, venue, snap):
            return {"ok": True, "stopped": "target", "equity": working_equity(snap, trader.network)}

        circ = apply_circuit(db, trader, working_equity(snap, trader.network), notify_change=do_trade)
        snap.circuit = bool(circ.get("tripped"))
        snap.circuit_reason = circ.get("reason")

        closed_now = _reconcile(db, trader, venue, snap, markets)
        if closed_now:
            snap = venue.snapshot(overlays(db, trader))
        if do_trade:
            try:
                _repair_protect(db, trader, venue, snap)
            except Exception:
                pass
        _update_mfe(db, trader, snap, markets)
        gb = _maybe_giveback(db, trader, venue, snap, markets) if do_trade else None
        if gb and gb.get("closed"):
            snap = venue.snapshot(overlays(db, trader))
        snap.circuit = bool(trader.circuit_reason)
        snap.circuit_reason = trader.circuit_reason

        for p in closed_now:
            try:
                review_trade(db, trader.id, p)
            except Exception:
                pass

        sys = system_prompt(trader.network)
        user = _compose_user(db, trader, snap, markets, trigger)
        compact_user = _compose_user(db, trader, snap, markets, trigger, compact=True)
        fallback = compact_user if compact_user and len(compact_user) < len(user) else None
        raw = ""
        thought = ""
        parsed_actions: list[Action] = []
        mem_ops: list[dict] = []
        latency = None
        parse_fail = False
        book_rejects: list = []
        book_rows: list = []
        db.commit()
        if trader.last_error:
            trader.last_error = None
            db.commit()
        try:
            cyc_effort = "medium" if trigger == "protect" else None
            raw, latency = complete(sys, user, effort=cyc_effort, fallback_input=fallback)
            out = parse_output(raw)
            thought = out.thought
            parsed_actions, book_rejects = reject_opens_without_book(out.actions, out.book)
            book_rows = book_dump(out.book)
            mem_ops = out.memory_ops
            if do_trade:
                try:
                    from app.universe import apply_ai_ops

                    uni_notes = apply_ai_ops(out.universe_ops)
                    if uni_notes:
                        thought = (thought + "\n" if thought else "") + "品种：" + "；".join(
                            f"{x.get('op')} {x.get('id') or ''} {x.get('reason') or ''}".strip() for x in uni_notes
                        )
                except Exception:
                    pass
            for act in parsed_actions:
                sid = (act.symbol or "").upper()
                if act.type == "open" and sid and sid not in markets:
                    try:
                        markets[sid] = _fetch_one(client, sid)
                    except Exception:
                        pass
            trader.consecutive_llm_fail = 0
        except LLMError as exc:
            trader.consecutive_llm_fail += 1
            trader.last_error = str(exc)
            raw = str(exc)
            parse_fail = True
            notify("模型失败", trader.last_error)

        snap.safe_mode = trader.consecutive_llm_fail >= 3
        snap.circuit = bool(trader.circuit_reason)
        snap.circuit_reason = trader.circuit_reason
        snap.cycle = trader.cycle_count
        accepted = []
        rejected = list(book_rejects) if not parse_fail else []
        if do_trade:
            trader.last_cycle_at = utcnow()
        trader.last_equity = snap.equity
        trader.last_cash = snap.cash
        trader.last_unrealized = snap.unrealized
        if parse_fail:
            db.commit()
            return {
                "ok": False,
                "error": trader.last_error,
                "kind": "fail",
                "executed": False,
            }
        trader.cycle_count += 1
        trader.last_error = None
        dec = Decision(
            trader_id=trader.id,
            cycle=trader.cycle_count,
            prompt_version=PROMPT_VERSION,
            user_prompt=user,
            thought=thought,
            raw_response=raw,
            actions_json=json.dumps([a.model_dump() for a in parsed_actions], ensure_ascii=False),
            accepted_json="[]",
            rejected_json="[]",
            kind="trade" if do_trade else "predict",
            book_json=json.dumps(book_rows, ensure_ascii=False) if not parse_fail else "[]",
            latency_ms=latency,
        )
        db.add(dec)
        db.flush()
        if not parse_fail:
            ordered = sort_actions(parsed_actions)
            from app.universe import add_symbol, active_symbols, load_state

            for act in ordered:
                if act.type == "hold":
                    continue
                if act.type == "open" and act.symbol:
                    if (
                        do_trade
                        and act.symbol.upper() not in set(active_symbols())
                        and load_state().get("mode") == "free"
                    ):
                        try:
                            add_symbol(act.symbol, source="ai", reason=(act.thesis or "模型开仓")[:120])
                        except Exception:
                            pass
                    if act.symbol.upper() not in markets:
                        try:
                            markets[act.symbol.upper()] = _fetch_one(client, act.symbol.upper())
                        except Exception:
                            pass
                sid = (act.symbol or "").upper()
                mkt = markets.get(sid)
                mark = mkt.mark if mkt else None
                atr = None
                if mkt and mkt.by_interval.get("15m"):
                    atr = mkt.by_interval["15m"].atr
                verd = evaluate(
                    snap,
                    act,
                    mark=mark,
                    atr=atr,
                    limits={
                        "alloc_usdt": alloc_usdt(trader.network),
                        "used_margin": used_margin(snap),
                        "risk_pct": settings.risk_pct,
                        "max_leverage": settings.max_leverage,
                        "max_positions": settings.max_positions,
                        "max_margin_pct": settings.max_margin_pct,
                        "max_total_margin_pct": settings.max_total_margin_pct,
                        "max_total_risk_pct": settings.max_total_risk_pct,
                    },
                )
                if verd.status == "reject":
                    rejected.append({"action": verd.action.model_dump(), "reason": verd.reason})
                    continue
                if not do_trade:
                    accepted.append(
                        {
                            "action": verd.action.model_dump(),
                            "reason": (verd.reason or "过风控") + " · 预测未下单",
                        }
                    )
                    continue
                try:
                    _execute(db, trader, venue, verd.action, markets, dec.id)
                    accepted.append({"action": verd.action.model_dump(), "reason": verd.reason})
                    snap = venue.snapshot(overlays(db, trader))
                    snap.safe_mode = trader.consecutive_llm_fail >= 3
                    snap.circuit = bool(trader.circuit_reason)
                    snap.circuit_reason = trader.circuit_reason
                except Exception as exc:
                    rejected.append({"action": verd.action.model_dump(), "reason": f"执行失败: {exc}"})

        if do_trade:
            apply_ops(db, trader.id, mem_ops, source="cycle")
            if not parse_fail:
                try:
                    save_playbooks(db, trader.id, thought, parsed_actions, accepted=accepted)
                except Exception:
                    pass
        dec.accepted_json = json.dumps(accepted, ensure_ascii=False)
        dec.rejected_json = json.dumps(rejected, ensure_ascii=False)
        db.add(
            EquitySnap(
                trader_id=trader.id,
                equity=snap.equity,
                cash=snap.cash,
                unrealized=snap.unrealized,
                btc_mark=markets.get("BTCUSDT").mark if markets.get("BTCUSDT") else None,
            )
        )
        db.commit()
        if do_trade:
            try:
                from app.runtime import drop_snap

                drop_snap(trader.network)
            except Exception:
                pass
        if accepted:
            if do_trade:
                kinds = {
                    str((row.get("action") or {}).get("type") or "")
                    for row in accepted
                    if isinstance(row, dict)
                }
                title = (
                    f"第 {trader.cycle_count} 轮成交"
                    if kinds & {"open", "close"}
                    else f"第 {trader.cycle_count} 轮已改挂单"
                )
                notify(title, f"通过 {len(accepted)} 驳回 {len(rejected)}")
            else:
                notify(
                    f"第 {trader.cycle_count} 轮预测",
                    f"过风控 {len(accepted)} 驳回 {len(rejected)}，未下单",
                )
        return {
            "ok": True,
            "cycle": trader.cycle_count,
            "thought": thought,
            "accepted": accepted,
            "rejected": rejected,
            "trigger": trigger,
            "kind": "trade" if do_trade else "predict",
            "executed": do_trade,
            "decision_id": dec.id,
            "latency_ms": latency,
            "book": book_rows,
        }
    finally:
        db.close()


def _compose_user(
    db: Session, trader: Trader, snap, markets, trigger: str = "sched", compact: bool = False
) -> str:
    """拼 user 提示。"""
    fee_bps = settings.taker_fee * 10000
    circ = f" circuit=tripped reason={snap.circuit_reason}" if snap.circuit else " circuit=off"
    blackout = "off"
    try:
        from app.calendar import nearby_macro

        hit, why = nearby_macro()
        if hit:
            blackout = why or "on"
    except Exception:
        pass
    from app.stats import closed_attribution

    st = closed_attribution(db, trader.id)
    start = trader.starting_equity or snap.equity
    sleeve = working_equity(snap, trader.network)
    sess = (sleeve - start) if start else 0.0
    wr = f"{st.get('wins') or 0}/{st.get('n') or 0}"
    cap = alloc_usdt(trader.network)
    tgt = equity_target(trader.network)
    acc = (
        f"account_equity={snap.equity:.4f} available={snap.cash:.4f} uPnL={snap.unrealized:.4f} "
        f"ai_budget={cap:.4f} working_equity={sleeve:.4f} used_margin={used_margin(snap):.4f} "
        f"budget_left={budget_left(snap, trader.network):.4f} "
        f"start={float(start):.4f} session_pnl={sess:.4f} peak={float(trader.peak_equity or sleeve):.4f} "
        f"closed={wr} closed_pnl={float(st.get('pnl') or 0):.2f} closed_fees={float(st.get('fees') or 0):.2f} "
        f"safe_mode={snap.safe_mode}{circ} trigger={trigger} "
        f"positions={len(snap.positions)} longs={sum(1 for p in snap.positions if p.side=='long')} "
        f"shorts={sum(1 for p in snap.positions if p.side=='short')} blackout={blackout} "
        f"taker_fee={fee_bps:.1f}bps round_trip≈{fee_bps * 2:.1f}bps "
        f"risk_pct={settings.risk_pct:.2%} max_leverage={settings.max_leverage} "
        f"max_positions={settings.max_positions} 开仓必须带价格止损；代码按止损把仓位裁到约该风险，只缩小不放大。"
        + (f" equity_target={tgt:.0f} remain={tgt - sleeve:.2f}" if tgt > 0 else "")
        + (" 只允许用 ai_budget 做保证金，账户其余资金不许动。" if cap > 0 else "")
    )
    pos_lines = []
    for p in snap.positions:
        liq_s = "n/a"
        if p.liq_price:
            liq_s = f"{p.liq_price:.6g}"
        dist_s = "n/a"
        near = ""
        if p.liq_dist_pct is not None:
            dist_s = f"{p.liq_dist_pct:.2%}"
            if p.liq_dist_pct <= settings.liq_warn_pct:
                near = " NEAR_LIQ"
        pos_lines.append(
            f"{p.symbol} {p.side} qty={p.qty} entry={p.entry} lev={p.leverage} "
            f"uPnL={p.upnl:.4f} SL={p.stop_loss} TP={p.take_profit} "
            f"liq={liq_s} dist={dist_s}{near} protect={p.protect or 'n/a'} "
            f"thesis={(p.thesis or '')[:48]} "
            f"invalidation={(p.invalidation or '')[:48]} "
            f"bear={(p.bear_case or '')[:40]}"
        )
    closed = (
        db.query(Position)
        .filter(Position.trader_id == trader.id, Position.status == "closed")
        .order_by(Position.closed_at.desc())
        .limit(5)
        .all()
    )
    closed_bits = []
    for p in closed:
        grade = ""
        rev = (
            db.query(Review)
            .filter(Review.trader_id == trader.id, Review.kind == "trade", Review.position_id == p.id)
            .first()
        )
        if rev and rev.grade:
            grade = f" grade={rev.grade}"
        closed_bits.append(
            f"{p.symbol} {p.side} pnl={p.realized_pnl:.4f} reason={p.exit_reason} "
            f"thesis={(p.thesis or '')[:40]}{grade}"
        )
    closed_txt = "\n".join(closed_bits)
    scout = ""
    if trigger == "protect":
        from app.protect import last_scout_text

        scout = last_scout_text()
    from app.universe import active_symbols

    holds = [p.symbol for p in snap.positions]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    brief = ""
    try:
        brief = build_brief(db, trader, snap, trigger, markets=markets)
    except Exception:
        brief = ""
    session = ""
    try:
        session = build_session(db, trader, snap)
    except Exception:
        session = ""
    prev = last_decision(db, trader.id)
    prev_prompt = (prev.user_prompt if prev else "") or ""
    header = f"base={settings.fapi_base}"
    market_text = fmt_market_block(markets, extra_header=header, compact=compact)
    kwargs = dict(
        now_iso=now,
        cycle=trader.cycle_count,
        network=trader.network,
        account_text=acc,
        positions_text="\n".join(pos_lines),
        brief_text=brief,
        market_text=market_text,
        news_text=format_news_delta(db, holds, list(active_symbols()), prev_prompt),
        closed_text=closed_txt,
        trigger=trigger,
        scout_text=scout,
        session_text=session,
        change_text=format_changed(markets, prev_prompt, last_book_rows(prev)),
    )
    user = build_user_prompt(**kwargs)
    if not compact and len(user) > settings.user_prompt_budget():
        kwargs["market_text"] = fmt_market_block(markets, extra_header=header, compact=True)
        user = build_user_prompt(**kwargs)
    return user


def _ensure_fee(ev: FillEvent) -> float:
    """成交事件必须带手续费，缺了就按 taker 估。"""
    fee = float(ev.fee or 0)
    if fee <= 0:
        fee = estimate_taker_fee(ev.qty, ev.price)
        ev.fee = fee
    return fee


def _record_close(db: Session, trader: Trader, ev: FillEvent, reason: str, do_review: bool = True) -> Position | None:
    """平仓当场写入价格、手续费、订单号，并结算本地仓位。"""
    fee = _ensure_fee(ev)
    row = (
        db.query(Position)
        .filter(Position.trader_id == trader.id, Position.symbol == ev.symbol, Position.status == "open")
        .first()
    )
    if row:
        sign = 1 if row.side == "long" else -1
        row.status = "closed"
        row.closed_at = utcnow()
        row.exit_price = ev.price
        row.exit_reason = reason
        row.fees = (row.fees or 0) + fee
        row.realized_pnl = (ev.price - row.entry_price) * row.qty * sign - row.fees
        if do_review:
            try:
                review_trade(db, trader.id, row)
            except Exception:
                pass
    db.add(
        Fill(
            trader_id=trader.id,
            position_id=row.id if row else None,
            symbol=ev.symbol,
            side=ev.side,
            action="close",
            qty=ev.qty,
            price=ev.price,
            fee=fee,
            reason=reason,
            order_id=ev.order_id or None,
            client_order_id=_client_oid(ev),
        )
    )
    db.commit()
    return row


def _client_oid(ev: FillEvent) -> str | None:
    """成交上的 clientOrderId。"""
    cid = ""
    if ev.extra:
        cid = str(ev.extra.get("client_order_id") or "")
    return cid or None


def _reconcile(db: Session, trader: Trader, venue: BinanceVenue, snap, markets) -> list[Position]:
    """本地与交易所对账：失踪平仓、交易所多出来的仓补档。"""
    live = {p.symbol: p for p in snap.positions}
    closed_rows: list[Position] = []
    locals_open = db.query(Position).filter(Position.trader_id == trader.id, Position.status == "open").all()
    for p in locals_open:
        if p.symbol in live:
            # 同步数量与保证金
            ex = live[p.symbol]
            p.qty = ex.qty
            p.entry_price = ex.entry
            p.leverage = ex.leverage
            p.margin = ex.margin
            if p.side != ex.side:
                p.side = ex.side
                notify("对账改向", f"{p.symbol} 本地与交易所方向不一致，已按交易所改为 {ex.side}")
            continue
        ev: FillEvent | None = None
        try:
            ev = venue.last_exit_fill(p.symbol, qty=p.qty, pos_side=p.side)
        except Exception:
            ev = None
        mark = markets.get(p.symbol).mark if markets.get(p.symbol) else p.entry_price
        if ev is None or ev.price <= 0:
            px = (ev.price if ev else 0) or mark
            fee = (ev.fee if ev and ev.fee > 0 else estimate_taker_fee(p.qty, px))
            ev = FillEvent(
                symbol=p.symbol,
                side=p.side,
                action="close",
                qty=p.qty,
                price=px,
                fee=fee,
                order_id=(ev.order_id if ev else ""),
            )
        ev.side = p.side
        if ev.qty <= 0:
            ev.qty = p.qty
        reason = _guess_reason(p, ev.price)
        ev.reason = reason
        _record_close(db, trader, ev, reason, do_review=False)
        closed_rows.append(p)
        if reason in {"stop_loss", "liquidation"}:
            notify(
                "止损" if reason == "stop_loss" else "强平",
                f"{p.symbol} {p.side} @ {ev.price} pnl={p.realized_pnl:.4f}",
            )
    known = {p.symbol for p in locals_open if p.symbol in live}
    for ex in snap.positions:
        if ex.symbol in known:
            continue
        pos = Position(
            trader_id=trader.id,
            symbol=ex.symbol,
            side=ex.side,
            qty=ex.qty,
            entry_price=ex.entry,
            leverage=ex.leverage,
            margin=ex.margin,
            stop_loss=ex.stop_loss,
            take_profit=ex.take_profit,
            thesis="对账补档：交易所已有仓，本地无论点",
            status="open",
        )
        db.add(pos)
        notify("对账补档", f"{ex.symbol} {ex.side} qty={ex.qty}", trader_id=trader.id, symbol=ex.symbol)
    db.commit()
    return closed_rows


def _guess_reason(p: Position, exit_px: float) -> str:
    """用价格靠近 SL/TP 猜测出场原因。穿止损较深记强平。"""
    entry = max(p.entry_price or 0, 1e-9)
    if p.stop_loss:
        sign = 1 if p.side == "long" else -1
        if sign * (p.stop_loss - exit_px) / entry > 0.015:
            return "liquidation"
        if abs(exit_px - p.stop_loss) / entry < 0.004:
            return "stop_loss"
        if (p.side == "long" and exit_px <= p.stop_loss) or (p.side == "short" and exit_px >= p.stop_loss):
            return "stop_loss"
    if p.take_profit and abs(exit_px - p.take_profit) / entry < 0.004:
        return "take_profit"
    return "reconcile"


def _update_mfe(db: Session, trader: Trader, snap, markets) -> None:
    """用 15m high/low 更新 MFE/MAE。"""
    rows = {p.symbol: p for p in db.query(Position).filter(Position.trader_id == trader.id, Position.status == "open")}
    for vp in snap.positions:
        p = rows.get(vp.symbol)
        if not p:
            continue
        mkt = markets.get(vp.symbol)
        bar = mkt.by_interval.get("15m").bar if mkt and mkt.by_interval.get("15m") else None
        prices = [vp.mark]
        if bar:
            prices.extend([bar.high, bar.low])
        sign = 1 if p.side == "long" else -1
        for price in prices:
            fav = (price - p.entry_price) * sign
            adv = (p.entry_price - price) * sign
            p.mfe = max(p.mfe, max(fav, 0))
            p.mae = max(p.mae, max(adv, 0))
    db.commit()


def _maybe_giveback(db: Session, trader: Trader, venue: BinanceVenue, snap, markets) -> dict:
    """仓内保本/回吐，不等例行决策。"""
    from app.protect import apply_code_protect

    return apply_code_protect(db, trader, venue, snap)


def _execute(db: Session, trader: Trader, venue: BinanceVenue, action: Action, markets, decision_id) -> None:
    """执行一条已过风控的动作。"""
    mark = markets[action.symbol].mark
    if action.type == "close":
        snap = venue.snapshot(overlays(db, trader))
        pos = next((x for x in snap.positions if x.symbol == action.symbol), None)
        if not pos:
            return
        ev = venue.close(pos.symbol, pos.qty, pos.side, "model_close")
        _record_close(db, trader, ev, "model_close")
        return
    if action.type == "update_exits":
        snap = venue.snapshot(overlays(db, trader))
        pos = next((x for x in snap.positions if x.symbol == action.symbol), None)
        if not pos:
            return
        ids = venue.update_exits(pos.symbol, pos.side, action.stop_loss, action.take_profit)
        row = (
            db.query(Position)
            .filter(Position.trader_id == trader.id, Position.symbol == pos.symbol, Position.status == "open")
            .first()
        )
        if row:
            if action.stop_loss:
                row.stop_loss = action.stop_loss
            if action.take_profit is not None:
                row.take_profit = action.take_profit
            row.sl_order_id = ids.get("sl_order_id")
            row.tp_order_id = ids.get("tp_order_id")
        db.commit()
        return
    if action.type == "open":
        existing = (
            db.query(Position)
            .filter(
                Position.trader_id == trader.id,
                Position.symbol == action.symbol,
                Position.status == "open",
            )
            .first()
        )
        sl = action.stop_loss if action.stop_loss is not None else (existing.stop_loss if existing else None)
        tp = action.take_profit if action.take_profit is not None else (existing.take_profit if existing else None)
        live_eq = venue.snapshot(overlays(db, trader))
        cap = alloc_usdt(trader.network)
        equity = cap if cap > 0 else live_eq.equity
        equity = min(equity, live_eq.equity)
        margin = equity * (float(action.size_pct) / 100.0)
        qty = margin * int(action.leverage or 1) / mark
        ev = venue.open(
            OpenOrder(
                symbol=action.symbol,
                side=action.side or "long",
                qty=qty,
                leverage=int(action.leverage or 1),
                stop_loss=sl,
                take_profit=tp,
                thesis=action.thesis,
                bear_case=action.bear_case,
                invalidation=action.invalidation,
                confidence=action.confidence,
                decision_id=decision_id,
            )
        )
        _ensure_fee(ev)
        if ev.extra.get("aborted"):
            db.add(
                Fill(
                    trader_id=trader.id,
                    symbol=ev.symbol,
                    side=ev.side,
                    action="open",
                    qty=ev.qty,
                    price=ev.price,
                    fee=ev.fee,
                    reason="sl_abort",
                    order_id=ev.order_id or None,
                    client_order_id=_client_oid(ev),
                )
            )
            abort = ev.extra.get("abort_fill")
            if abort:
                _record_close(db, trader, abort, "sl_abort")
            notify("止损挂不上已撤仓", f"{action.symbol} {ev.extra.get('sl_error')}", trader_id=trader.id, symbol=action.symbol)
            raise BinanceError("止损挂不上已撤仓")
        if ev.extra.get("naked_close_error"):
            notify("裸仓", f"{action.symbol} 止损挂不上且撤仓失败：{ev.extra.get('naked_close_error')}", trader_id=trader.id, symbol=action.symbol)
        live = venue.snapshot(overlays(db, trader))
        ex = next((x for x in live.positions if x.symbol == action.symbol), None)
        pos = existing
        added = bool(existing) and existing.side == (action.side or "long")
        if ex is None:
            if pos:
                sign = 1 if pos.side == "long" else -1
                pos.status = "closed"
                pos.closed_at = utcnow()
                pos.exit_price = ev.price
                pos.exit_reason = "model_reverse"
                pos.fees = (pos.fees or 0) + ev.fee
                pos.realized_pnl = (ev.price - pos.entry_price) * pos.qty * sign - pos.fees
                try:
                    review_trade(db, trader.id, pos)
                except Exception:
                    pass
                pos = None
        else:
            if pos and pos.side != ex.side:
                sign = 1 if pos.side == "long" else -1
                pos.status = "closed"
                pos.closed_at = utcnow()
                pos.exit_price = ev.price
                pos.exit_reason = "model_reverse"
                pos.fees = (pos.fees or 0) + ev.fee
                pos.realized_pnl = (ev.price - pos.entry_price) * pos.qty * sign - pos.fees
                try:
                    review_trade(db, trader.id, pos)
                except Exception:
                    pass
                pos = None
            if pos is None:
                pos = Position(
                    trader_id=trader.id,
                    symbol=action.symbol,
                    side=ex.side,
                    qty=ex.qty,
                    entry_price=ex.entry,
                    leverage=ex.leverage,
                    margin=ex.margin,
                    stop_loss=sl,
                    take_profit=tp,
                    invalidation=action.invalidation,
                    thesis=action.thesis,
                    bear_case=action.bear_case,
                    confidence=action.confidence,
                    status="open",
                    fees=ev.fee,
                    decision_id=decision_id,
                    sl_order_id=str(ev.extra.get("sl_order_id") or ""),
                    tp_order_id=str(ev.extra.get("tp_order_id") or ""),
                )
                db.add(pos)
                db.flush()
            else:
                pos.qty = ex.qty
                pos.entry_price = ex.entry
                pos.leverage = ex.leverage
                pos.margin = ex.margin
                pos.fees = (pos.fees or 0) + ev.fee
                if sl is not None:
                    pos.stop_loss = sl
                if tp is not None:
                    pos.take_profit = tp
                if action.thesis:
                    prev = (pos.thesis or "").strip()
                    pos.thesis = (prev + " | " + action.thesis)[:400] if prev else action.thesis
                if action.invalidation:
                    pos.invalidation = action.invalidation
                if action.bear_case:
                    pos.bear_case = action.bear_case
                pos.sl_order_id = str(ev.extra.get("sl_order_id") or pos.sl_order_id or "")
                pos.tp_order_id = str(ev.extra.get("tp_order_id") or pos.tp_order_id or "")
                db.flush()
        db.add(
            Fill(
                trader_id=trader.id,
                position_id=pos.id if pos else (existing.id if existing else None),
                symbol=ev.symbol,
                side=ev.side,
                action="open",
                qty=ev.qty,
                price=ev.price,
                fee=ev.fee,
                reason="model_add" if added else "model_open",
                order_id=ev.order_id,
                client_order_id=_client_oid(ev),
            )
        )
        db.commit()
        notify(
            ("加仓 " if added else "开仓 ") + action.symbol,
            f"{action.side} qty={ev.qty} {trader.network}",
        )
        if ev.extra.get("sl_error"):
            notify("止损单失败", f"{action.symbol} {ev.extra.get('sl_error')}", trader_id=trader.id, symbol=action.symbol)
        if ev.extra.get("tp_error"):
            notify("止盈单失败", f"{action.symbol} {ev.extra.get('tp_error')}")


def _repair_protect(db: Session, trader: Trader, venue: BinanceVenue, snap) -> None:
    """本地有止损但交易所没有保护单时补挂。看板轮询不走这里。"""
    rows = {
        p.symbol: p
        for p in db.query(Position).filter(Position.trader_id == trader.id, Position.status == "open")
    }
    if not rows:
        return
    try:
        venue.ensure_filters()
        open_orders = venue.client.open_orders()
    except Exception:
        return
    by_sym: dict[str, list] = {}
    for o in open_orders or []:
        if not isinstance(o, dict):
            continue
        by_sym.setdefault(str(o.get("symbol") or ""), []).append(o)
    for vp in snap.positions:
        p = rows.get(vp.symbol)
        if not p or not p.stop_loss:
            continue
        kinds = {str(o.get("type") or "") for o in by_sym.get(vp.symbol, [])}
        has_sl = "STOP_MARKET" in kinds or "STOP" in kinds
        if has_sl:
            continue
        try:
            sl_id = venue._protect(vp.symbol, vp.side, "STOP_MARKET", p.stop_loss)
            p.sl_order_id = sl_id
            notify("补挂止损", f"{vp.symbol} stop={p.stop_loss} id={sl_id}")
        except Exception as exc:  # noqa: BLE001
            notify("止损单缺失", f"{vp.symbol} {exc}")
    db.commit()


def preflight(network: str | None = None) -> dict:
    """启动前自检。正式网未解锁则失败。"""
    net = network_name(network)
    is_main = net == "mainnet"
    result = {
        "network": net,
        "fapi_base": settings.binance_mainnet_base if is_main else settings.binance_testnet_base,
        "binance_ping": False,
        "binance_account": False,
        "llm": False,
        "db": False,
        "mainnet_ok": (not is_main) or settings.mainnet_unlocked,
        "errors": [],
    }
    try:
        if is_main and not settings.mainnet_unlocked:
            result["errors"].append("正式网需要 I_UNDERSTAND_MAINNET=yes")
        venue = BinanceVenue(network=net)
        c = venue.client
        c.ping()
        result["binance_ping"] = True
        key = (settings.binance_mainnet_api_key if is_main else settings.binance_testnet_api_key) or settings.active_api_key
        if key:
            acc = c.account()
            result["binance_account"] = True
            result["equity"] = float(acc.get("totalMarginBalance") or 0)
        else:
            which = "正式网" if is_main else "测试网"
            result["errors"].append(f"缺少{which} BINANCE API Key")
    except Exception as exc:
        result["errors"].append(f"币安: {exc}")
    try:
        result["llm_reply"] = llm_ping()
        result["llm"] = True
    except Exception as exc:
        result["errors"].append(f"模型: {exc}")
    try:
        SessionLocal()
        result["db"] = True
    except Exception as exc:
        result["errors"].append(f"数据库: {exc}")
    result["ok"] = result["binance_ping"] and result["binance_account"] and result["llm"] and result["mainnet_ok"]
    return result


def close_symbol(symbol: str) -> dict:
    """手动平掉一个品种。"""
    db = SessionLocal()
    try:
        trader = get_or_create_trader(db)
        venue = BinanceVenue(network=trader.network)
        snap = venue.snapshot(overlays(db, trader))
        pos = next((p for p in snap.positions if p.symbol == symbol.upper()), None)
        if not pos:
            raise RuntimeError(f"没有 {symbol} 持仓")
        ev = venue.close(pos.symbol, pos.qty, pos.side, "manual_close")
        _record_close(db, trader, ev, "manual_close")
        notify("手动平仓", f"{ev.symbol} @ {ev.price} fee={ev.fee:.4f}")
        try:
            from app.runtime import drop_snap

            drop_snap(trader.network)
        except Exception:
            pass
        return {"ok": True, "symbol": ev.symbol, "price": ev.price, "fee": ev.fee}
    finally:
        db.close()


def flatten() -> dict:
    """紧急全平并停止自动。只动当前看板这一网。"""
    db = SessionLocal()
    try:
        trader = get_or_create_trader(db)
        clear_automation(trader)
        db.commit()
        try:
            from app.runtime import drop_snap

            drop_snap(trader.network)
        except Exception:
            pass
        venue = BinanceVenue(network=trader.network)
        snap = venue.snapshot(overlays(db, trader))
        fills, errors = venue.flatten_all(snap)
        for ev in fills:
            _record_close(db, trader, ev, ev.reason or "panic")
        failed = [e.get("symbol") for e in errors]
        if errors:
            detail = "；".join(f"{e.get('symbol')}: {e.get('error')}" for e in errors)
            notify("一键全平部分失败", detail, trader_id=trader.id)
        else:
            notify("一键全平", "已停止自动决策", trader_id=trader.id)
        try:
            from app.runtime import drop_snap

            drop_snap(trader.network)
        except Exception:
            pass
        return {
            "ok": not errors,
            "closed": [f.symbol for f in fills],
            "failed": errors,
            "note": "未平品种请重试或到币安手动平" if failed else "",
        }
    finally:
        db.close()
