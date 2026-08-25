"""仓内快保护：代码保本/回吐平仓，同模型低推理侦察叫醒主模型。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from sqlalchemy.orm import Session

from app.config import DATA_DIR, settings
from app.models import Position, Trader, utcnow
from app.notify import event as notify
STATE_PATH = DATA_DIR / "protect.json"
GRACE_SEC = 25.0
WAKE_COOLDOWN_SEC = 150.0
CYCLE_GAP_SEC = 60.0
SCOUT_TIMEOUT = 45.0


def r_distance(entry: float, sl: float | None) -> float:
    """一个 R：入场到计划止损的价格距离。"""
    if not sl or entry <= 0:
        return 0.0
    return abs(entry - sl)


def lock_trigger_pct(lev: int) -> float:
    """旧百分比阈值，仅兼容测试；真正锁仓看 lock_r。"""
    if int(lev or 1) >= 10:
        return 0.0035
    if int(lev or 1) >= 5:
        return 0.005
    return 0.008


def giveback_frac(lev: int) -> float:
    """旧回吐比例，仅兼容测试；真正平仓看 giveback_retrace_r。"""
    if int(lev or 1) >= 10:
        return 0.45
    if int(lev or 1) >= 5:
        return 0.50
    return 0.55


def breakeven_price(entry: float, side: str, fee: float | None = None) -> float:
    """保本价：入场加减来回 taker。"""
    f = settings.taker_fee if fee is None else fee
    if (side or "") == "short":
        return entry * (1 - 2 * f)
    return entry * (1 + 2 * f)


def decide_lock(
    *,
    entry: float,
    side: str,
    mark: float,
    sl: float | None,
    lev: int,
    fee: float | None = None,
) -> float | None:
    """浮盈满 1R 才提到保本。只收紧，不放宽，不改模型失效价本身。"""
    if entry <= 0 or mark <= 0:
        return None
    r = r_distance(entry, sl)
    if r <= 0:
        return None
    sign = 1 if side == "long" else -1
    fav = (mark - entry) * sign
    need = settings.lock_r * r
    if fav + 1e-12 < need:
        return None
    be = breakeven_price(entry, side, fee)
    if side == "long":
        if mark <= be:
            return None
        if sl is not None and sl >= be - 1e-12:
            return None
        return be
    if mark >= be:
        return None
    if sl is not None and sl <= be + 1e-12:
        return None
    return be


def sl_hit(side: str, mark: float, sl: float | None) -> bool:
    """标记价已经穿过本地止损。"""
    if sl is None or sl <= 0 or mark <= 0:
        return False
    if side == "long":
        return mark <= sl
    return mark >= sl


def decide_flatten(
    *,
    entry: float,
    side: str,
    mark: float,
    lev: int,
    mfe: float,
    sl: float | None = None,
) -> bool:
    """峰值达到 1.5R 且从峰值回吐超过 0.7R 则平。无止损不按噪声百分比平。"""
    if entry <= 0 or mark <= 0:
        return False
    r = r_distance(entry, sl)
    if r <= 0:
        return False
    sign = 1 if side == "long" else -1
    fav = (mark - entry) * sign
    peak = max(float(mfe or 0), max(fav, 0))
    if peak + 1e-12 < settings.giveback_r * r:
        return False
    retrace = peak - fav
    return retrace + 1e-12 >= settings.giveback_retrace_r * r


def _too_new(opened_at, now=None) -> bool:
    """刚开仓的噪声不做回吐。"""
    if opened_at is None:
        return False
    now = now or utcnow()
    ts = opened_at if opened_at.tzinfo else opened_at.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return (now - ts).total_seconds() < GRACE_SEC


def load_state() -> dict:
    """读保护状态。"""
    try:
        if not STATE_PATH.exists():
            return {}
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(data: dict) -> None:
    """写保护状态。"""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        return


def status() -> dict:
    """给看板。"""
    st = load_state()
    return {
        "last_at": st.get("last_at"),
        "scout": st.get("scout") or {},
        "locked": st.get("locked") or [],
        "closed": st.get("closed") or [],
        "last_wake_at": st.get("last_wake_at"),
        "wake": bool((st.get("scout") or {}).get("wake")),
    }


def last_scout_text() -> str:
    """主模型 protect 轮看到的侦察说明。"""
    st = load_state()
    scout = st.get("scout") or {}
    why = str(scout.get("why") or "").strip()
    syms = ",".join(scout.get("symbols") or [])
    closed = ",".join(st.get("closed") or [])
    locked = ",".join(x.get("symbol") or "" for x in (st.get("locked") or []) if isinstance(x, dict))
    bits = []
    if why:
        bits.append(why)
    if syms:
        bits.append(f"symbols={syms}")
    if locked:
        bits.append(f"代码已保本={locked}")
    if closed:
        bits.append(f"代码已回吐平={closed}")
    return "；".join(bits)


def apply_code_protect(db: Session, trader: Trader, venue, snap) -> dict:
    """有仓就保本或回吐平，不调模型。"""
    from app.engine import _record_close

    try:
        venue.ensure_filters()
    except Exception:
        pass

    rows = {
        p.symbol: p
        for p in db.query(Position).filter(Position.trader_id == trader.id, Position.status == "open")
    }
    locked: list[dict] = []
    closed: list[str] = []
    now = utcnow()
    for vp in snap.positions or []:
        p = rows.get(vp.symbol)
        if not p or not vp.mark or not p.entry_price:
            continue
        sign = 1 if p.side == "long" else -1
        fav = (vp.mark - p.entry_price) * sign
        p.mfe = max(float(p.mfe or 0), max(fav, 0))
        p.mae = max(float(p.mae or 0), max(-fav, 0))
        if sl_hit(p.side, vp.mark, p.stop_loss):
            if (p.sl_order_id or "").strip() and _too_new(p.opened_at, now):
                continue
            try:
                ev = venue.close(vp.symbol, vp.qty, p.side, "stop_loss")
            except Exception as exc:  # noqa: BLE001
                notify("止损市价失败", f"{vp.symbol} {exc}")
                continue
            _record_close(db, trader, ev, "stop_loss")
            closed.append(vp.symbol)
            notify("止损成交", f"{vp.symbol} mark={vp.mark:.6g} sl={p.stop_loss}")
            continue
        if _too_new(p.opened_at, now):
            continue
        if decide_flatten(
            entry=p.entry_price,
            side=p.side,
            mark=vp.mark,
            lev=int(p.leverage or 1),
            mfe=p.mfe,
            sl=p.stop_loss,
        ):
            try:
                ev = venue.close(vp.symbol, vp.qty, p.side, "giveback")
            except Exception as exc:  # noqa: BLE001
                notify("回吐平仓失败", f"{vp.symbol} {exc}")
                continue
            _record_close(db, trader, ev, "giveback")
            closed.append(vp.symbol)
            notify("回吐平仓", f"{vp.symbol} {p.side} mark={vp.mark:.6g} mfe={p.mfe:.6g}")
            continue
        new_sl = decide_lock(
            entry=p.entry_price,
            side=p.side,
            mark=vp.mark,
            sl=p.stop_loss,
            lev=int(p.leverage or 1),
        )
        if not new_sl:
            continue
        try:
            q = venue.client.quantize_price(vp.symbol, new_sl)
        except Exception:
            q = new_sl
        if q <= 0:
            continue
        if p.side == "long" and q >= vp.mark:
            continue
        if p.side == "short" and q <= vp.mark:
            continue
        try:
            ids = venue.update_exits(vp.symbol, p.side, q, p.take_profit)
        except Exception as exc:  # noqa: BLE001
            notify("保本止损失败", f"{vp.symbol} {exc}")
            continue
        p.stop_loss = q
        p.sl_order_id = str(ids.get("sl_order_id") or "")
        if ids.get("tp_order_id"):
            p.tp_order_id = str(ids.get("tp_order_id"))
        locked.append({"symbol": vp.symbol, "sl": q})
        notify("止损提到保本", f"{vp.symbol} sl={q:.6g}")
    try:
        from app.engine import _repair_protect

        _repair_protect(db, trader, venue, snap)
    except Exception:
        pass
    db.commit()
    return {"locked": locked, "closed": closed}


def _age_sec(iso: str | None) -> float:
    """状态时间距现在秒。"""
    if not iso:
        return 1e18
    try:
        ts = datetime.fromisoformat(iso)
    except ValueError:
        return 1e18
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return (utcnow() - ts).total_seconds()


def _should_wake(scout: dict, trader: Trader) -> bool:
    """侦察要叫醒，且不在冷却里。"""
    if not scout.get("wake"):
        return False
    st = load_state()
    if _age_sec(st.get("last_wake_at")) < WAKE_COOLDOWN_SEC:
        return False
    last = trader.last_cycle_at
    if last is not None:
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if (utcnow() - last).total_seconds() < CYCLE_GAP_SEC:
            return False
    return True


def _scout_needed(snap, rows: dict[str, Position]) -> bool:
    """只有回吐或靠近止损才打侦察，避免 20 秒打一次主模型。"""
    for vp in snap.positions or []:
        p = rows.get(vp.symbol)
        if not p or not vp.mark or not p.entry_price:
            continue
        sign = 1 if p.side == "long" else -1
        fav = (vp.mark - p.entry_price) * sign
        peak = max(float(p.mfe or 0), max(fav, 0))
        r = r_distance(p.entry_price, p.stop_loss)
        if r > 0 and peak >= r and peak > 1e-12:
            if (peak - fav) / peak >= 0.25:
                return True
        if r > 0 and abs(vp.mark - (p.stop_loss or 0)) <= 0.2 * r:
            return True
    return False


def _run_scout(snap, rows: dict[str, Position]) -> dict:
    """同模型低推理，只看当前仓。失败则不叫醒。"""
    from app.llm import complete, LLMError

    lines = []
    for vp in snap.positions or []:
        p = rows.get(vp.symbol)
        if not p:
            continue
        sign = 1 if p.side == "long" else -1
        fav = (vp.mark - p.entry_price) * sign if vp.mark and p.entry_price else 0.0
        peak = max(float(p.mfe or 0), max(fav, 0))
        retr = ((peak - fav) / peak) if peak > 1e-12 else 0.0
        lines.append(
            f"{vp.symbol} {p.side} lev={p.leverage} mark={vp.mark:.6g} entry={p.entry_price:.6g} "
            f"sl={p.stop_loss} tp={p.take_profit} upnl={vp.upnl:.4f} mfe={peak:.6g} retrace={retr:.0%} "
            f"inv={(p.invalidation or '')[:48]}"
        )
    if not lines:
        return {"wake": False, "urgency": "low", "symbols": [], "why": "无持仓"}
    from app.prompts import SCOUT_PROMPT

    user = "POSITIONS\n" + "\n".join(lines) + "\n只输出 JSON。"
    try:
        text, ms = complete(SCOUT_PROMPT, user, effort="low", timeout=SCOUT_TIMEOUT)
    except (LLMError, Exception) as exc:  # noqa: BLE001
        return {"wake": False, "urgency": "low", "symbols": [], "why": f"侦察失败: {exc}", "error": str(exc)[:160]}
    try:
        data = json.loads((text or "").strip())
    except json.JSONDecodeError:
        import re

        m = re.search(r"\{.*\}", text or "", re.S)
        try:
            data = json.loads(m.group(0)) if m else {}
        except json.JSONDecodeError:
            data = {}
    if not isinstance(data, dict):
        data = {}
    wake = bool(data.get("wake"))
    syms = [str(x).upper() for x in (data.get("symbols") or []) if x]
    return {
        "wake": wake,
        "urgency": str(data.get("urgency") or ("high" if wake else "low")),
        "symbols": syms,
        "why": str(data.get("why") or "")[:200],
        "ms": ms,
    }


def _protect_one(db: Session, trader) -> dict:
    """保护一个网络的仓。"""
    from app.engine import apply_account_target, overlays, retry_target_flatten
    from app.venue import BinanceVenue

    venue = BinanceVenue(network=trader.network)
    if not trader.running:
        if not (trader.stop_reason or "").startswith("权益"):
            return {"ok": True, "skipped": "stopped", "wake": False, "network": trader.network}
        try:
            snap = venue.snapshot(overlays(db, trader))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc), "wake": False, "skipped": "stopped", "network": trader.network}
        n = retry_target_flatten(db, trader, venue, snap)
        return {"ok": True, "skipped": "stopped", "wake": False, "drained": n, "network": trader.network}
    try:
        snap = venue.snapshot(overlays(db, trader))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "wake": False, "network": trader.network}
    if apply_account_target(db, trader, venue, snap):
        return {"ok": True, "stopped": "target", "wake": False, "equity": snap.equity, "network": trader.network}
    if not snap.positions:
        return {"ok": True, "skipped": "flat", "wake": False, "network": trader.network}
    code = apply_code_protect(db, trader, venue, snap)
    if code.get("closed"):
        try:
            snap = venue.snapshot(overlays(db, trader))
        except Exception:
            pass
    rows = {
        p.symbol: p
        for p in db.query(Position).filter(Position.trader_id == trader.id, Position.status == "open")
    }
    scout = {"wake": False, "urgency": "low", "symbols": [], "why": "无持仓"}
    if snap.positions and (code.get("locked") or code.get("closed") or _scout_needed(snap, rows)):
        scout = _run_scout(snap, rows)
    elif snap.positions:
        scout = {"wake": False, "urgency": "low", "symbols": [], "why": "波动未到侦察阈值"}
    wake = _should_wake(scout, trader) if snap.positions else False
    st = load_state()
    st.update(
        {
            "last_at": utcnow().isoformat(),
            "scout": scout,
            "locked": code.get("locked") or [],
            "closed": code.get("closed") or [],
            "wake": wake,
            "network": trader.network,
        }
    )
    if wake:
        st["last_wake_at"] = utcnow().isoformat()
    save_state(st)
    return {"ok": True, "wake": wake, "scout": scout, "network": trader.network, **code}


def run_protect() -> dict:
    """定时入口：各网有仓就保护，必要时叫醒对应网络的模型。"""
    from app.engine import busy
    from app.db import SessionLocal
    from app.models import Trader

    if busy():
        return {"ok": True, "skipped": "busy", "wake": False, "wakes": []}
    db = SessionLocal()
    try:
        rows = db.query(Trader).all()
        wakes: list[str] = []
        last = {"ok": True, "wake": False, "wakes": []}
        for t in rows:
            if not t.running and not (t.stop_reason or "").startswith("权益"):
                continue
            last = _protect_one(db, t)
            if last.get("wake") and t.network:
                wakes.append(t.network)
        last["wakes"] = wakes
        last["wake"] = bool(wakes)
        if wakes:
            last["network"] = wakes[0]
        return last
    finally:
        db.close()
