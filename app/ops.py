"""7x24 保活：决策心跳、SQLite 备份。"""

from __future__ import annotations

import json
import shutil
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.config import DATA_DIR, settings
from app.engine import scheduled_since
from app.models import Fill, Position, Review, Trader, utcnow
from app.notify import event

WATCHDOG_STATE = DATA_DIR / "watchdog.json"
BACKUP_DIR = DATA_DIR / "backups"
KEEP_BACKUPS = 8


def check_cycle_watchdog(db: Session) -> dict:
    """交易或仅预测已启动却长时间没有新决策则告警，同一缺口只告一次。"""
    rows = db.query(Trader).filter(or_(Trader.running == 1, Trader.predicting == 1)).all()
    if not rows:
        return {"ok": True, "stale": False, "alerted": False}
    limit = max(int(settings.watchdog_minutes or 20), settings.live_cycle_minutes() * 2 + 5) * 60
    stale = None
    for t in rows:
        last = t.last_cycle_at
        started = scheduled_since(t)
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if started is not None and started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        # 上一会话的决策时间不能算进本轮心跳，否则刚启动就会误报。
        if started is not None and (last is None or last < started):
            last = started
        if last is None:
            continue
        age = (utcnow() - last).total_seconds()
        if age >= limit:
            stale = (t, last, age)
            break
    if stale is None:
        return {"ok": True, "stale": False, "alerted": False}
    t, last, age = stale
    state = _read_state()
    key = f"{t.network}:{last.isoformat()}"
    if state.get("for_last_cycle") == key and state.get("alerted_at"):
        return {"ok": False, "stale": True, "age_sec": int(age), "alerted": False}
    mins = age / 60
    mode = "交易" if t.running else "仅预测"
    event(
        "值班心跳",
        f"{t.network} {mode}已启动，但已经 {mins:.0f} 分钟没有新决策。请看进程是否还在、模型是否卡住。",
    )
    _write_state({"for_last_cycle": key, "alerted_at": utcnow().isoformat()})
    return {"ok": False, "stale": True, "age_sec": int(age), "alerted": True}


def backup_db(db_path: str | None = None, dest_dir: Path | None = None, keep: int = KEEP_BACKUPS) -> Path | None:
    """热备份 SQLite，只留最近几份。"""
    src = Path(db_path or settings.db_path)
    if not src.exists():
        return None
    out_dir = dest_dir or BACKUP_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    name = datetime.now(timezone.utc).strftime("aibi-%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}.db"
    dst = out_dir / name
    con = sqlite3.connect(str(src))
    try:
        bak = sqlite3.connect(str(dst))
        try:
            con.backup(bak)
        finally:
            bak.close()
    finally:
        con.close()
    files = sorted(out_dir.glob("aibi-*.db"), key=lambda p: p.name, reverse=True)
    for old in files[keep:]:
        try:
            old.unlink()
        except OSError:
            pass
    try:
        from app.audit import record

        record(None, "backup", "热备份", dst.name)
    except Exception:
        pass
    return dst


def verify_backup(path: str | Path) -> dict:
    """只读检查 SQLite 完整性。"""
    p = Path(path)
    if not p.exists():
        return {"ok": False, "error": "文件不存在"}
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        try:
            row = con.execute("PRAGMA integrity_check").fetchone()
            tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        finally:
            con.close()
    except sqlite3.Error as exc:
        return {"ok": False, "error": str(exc)[:200], "path": str(p)}
    ok = bool(row and row[0] == "ok")
    return {
        "ok": ok,
        "integrity": row[0] if row else None,
        "tables": tables,
        "path": str(p),
        "bytes": p.stat().st_size,
        "name": p.name,
    }


def list_backups(dest_dir: Path | None = None) -> list[dict]:
    """最近热备份，新的在前。"""
    out_dir = dest_dir or BACKUP_DIR
    if not out_dir.exists():
        return []
    files = sorted(out_dir.glob("aibi-*.db"), key=lambda x: x.name, reverse=True)
    return [{"name": f.name, "bytes": f.stat().st_size, "path": str(f)} for f in files]


def restore_db(src: str | Path, dest: str | Path | None = None, *, replace_live: bool = False) -> Path:
    """把校验过的备份拷到目标。默认写成 .restored，不覆盖正在用的库。"""
    src_p = Path(src)
    chk = verify_backup(src_p)
    if not chk.get("ok"):
        raise RuntimeError(f"备份损坏: {chk.get('integrity') or chk.get('error')}")
    live = Path(settings.db_path)
    if dest:
        dest_p = Path(dest)
    elif replace_live:
        dest_p = live
    else:
        dest_p = Path(str(live) + ".restored")
    dest_p.parent.mkdir(parents=True, exist_ok=True)
    if dest_p.resolve() == src_p.resolve():
        return dest_p
    tmp = dest_p.with_name(dest_p.name + ".tmp")
    shutil.copy2(src_p, tmp)
    tmp.replace(dest_p)
    return dest_p


def purge_test_positions(db: Session) -> int:
    """删掉单测写进正式库的假平仓（ETH 入场 10、论点「回调空」）。"""
    junk = (
        db.query(Position)
        .filter(Position.symbol == "ETHUSDT", Position.thesis == "回调空", Position.entry_price == 10)
        .all()
    )
    ids = [p.id for p in junk]
    if not ids:
        return 0
    db.query(Review).filter(Review.position_id.in_(ids)).delete(synchronize_session=False)
    db.query(Fill).filter(Fill.position_id.in_(ids)).delete(synchronize_session=False)
    for p in junk:
        db.delete(p)
    db.flush()
    return len(ids)


def repair_fill_prices(db: Session) -> dict:
    """用币安成交明细回填价格/手续费缺失的记录，并重算平仓盈亏。"""
    from app.venue import BinanceVenue, agg_user_trades, estimate_taker_fee, exchange_side, match_user_trades

    n_fill = 0
    n_pos = 0
    venue = BinanceVenue()
    cache: dict[str, list] = {}

    def trades(sym: str) -> list:
        if sym not in cache:
            try:
                cache[sym] = venue.client.user_trades(sym, limit=80) or []
            except Exception:
                cache[sym] = []
        return cache[sym]

    fills = db.query(Fill).all()
    for f in fills:
        need = (f.price or 0) <= 0 or (f.fee or 0) <= 0 or not f.order_id
        if not need:
            continue
        rows = trades(f.symbol)
        hit: list = []
        if f.order_id:
            hit = [t for t in rows if isinstance(t, dict) and str(t.get("orderId") or "") == str(f.order_id)]
        if not hit:
            side = exchange_side(f.action or "open", f.side or "")
            hit = match_user_trades(rows, qty=float(f.qty or 0), side=side)
        if hit:
            q, avg, comm, oid = agg_user_trades(hit)
            if q > 0:
                f.qty = q
                if avg > 0:
                    f.price = avg
            if comm > 0:
                f.fee = comm
            if oid and not f.order_id:
                f.order_id = oid
        if (f.fee or 0) <= 0:
            f.fee = estimate_taker_fee(float(f.qty or 0), float(f.price or 0))
        n_fill += 1

    for p in db.query(Position).all():
        related = db.query(Fill).filter(Fill.position_id == p.id).all()
        if not related:
            continue
        opens = [x for x in related if x.action == "open"]
        closes = [x for x in related if x.action == "close"]
        if opens:
            q = sum(x.qty or 0 for x in opens)
            n = sum((x.price or 0) * (x.qty or 0) for x in opens)
            if q > 0:
                p.entry_price = n / q
                if p.status == "open":
                    p.qty = q
        p.fees = sum(x.fee or 0 for x in related)
        if p.status == "closed" and closes:
            q = sum(x.qty or 0 for x in closes)
            n = sum((x.price or 0) * (x.qty or 0) for x in closes)
            if q > 0:
                p.exit_price = n / q
                p.qty = q
            if p.exit_price and p.entry_price:
                sign = 1 if p.side == "long" else -1
                p.realized_pnl = (p.exit_price - p.entry_price) * p.qty * sign - (p.fees or 0)
            n_pos += 1
            db.query(Review).filter(Review.kind == "trade", Review.position_id == p.id).delete(
                synchronize_session=False
            )
        elif p.status == "open":
            n_pos += 1
    db.query(Review).filter(Review.kind == "session").delete(synchronize_session=False)
    db.flush()
    return {"fills": n_fill, "positions": n_pos}


def _read_state() -> dict:
    """心跳去重状态。"""
    try:
        if not WATCHDOG_STATE.exists():
            return {}
        data = json.loads(WATCHDOG_STATE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_state(data: dict) -> None:
    """写心跳状态。"""
    try:
        DATA_DIR.mkdir(exist_ok=True)
        WATCHDOG_STATE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        return


_FAIL_MARKS = (
    "模型网关",
    "模型调用失败",
    "Connection error",
    "Error code: 503",
    "连不上",
    "已重试仍失败",
)


def is_junk_decision(raw: str | None, thought: str | None = None) -> bool:
    """网关失败写进决策表的脏行。"""
    text = raw or ""
    if any(x in text for x in _FAIL_MARKS):
        return True
    if not (thought or "").strip() and text.startswith("模型"):
        return True
    return False


def purge_runtime_junk(db: Session) -> dict:
    """清失败决策、过期快照、未成交计划。不动成交和已验证记忆。"""
    from app.models import AuxSnap, Decision, EquitySnap, FactorSnap, Memory, NewsItem, Observation

    n_dec = 0
    for d in db.query(Decision).all():
        if is_junk_decision(d.raw_response, d.thought):
            db.delete(d)
            n_dec += 1
    now = utcnow()
    from app.ingest import trim_hot_snaps

    before_obs = db.query(Observation).count()
    before_fac = db.query(FactorSnap).count()
    before_aux = db.query(AuxSnap).count()
    trim_hot_snaps(db)
    n_obs = before_obs - db.query(Observation).count()
    n_fac = before_fac - db.query(FactorSnap).count()
    n_aux = before_aux - db.query(AuxSnap).count()
    n_eq = (
        db.query(EquitySnap)
        .filter(EquitySnap.ts < now - timedelta(days=10))
        .delete(synchronize_session=False)
    )
    n_news = (
        db.query(NewsItem)
        .filter(NewsItem.fetched_at < now - timedelta(days=5))
        .delete(synchronize_session=False)
    )
    n_mem = (
        db.query(Memory)
        .filter(Memory.kind == "playbook", Memory.source == "working")
        .delete(synchronize_session=False)
    )
    db.commit()
    return {
        "decisions": n_dec,
        "observations": n_obs,
        "factors": n_fac,
        "aux": n_aux,
        "equity": n_eq,
        "news": n_news,
        "working_playbooks": n_mem,
    }
