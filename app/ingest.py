"""常驻采集：进程一启动就拉新闻/因子/情绪并入库。与是否交易无关。"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.engine import get_or_create_trader
from app.memory import ensure_standing
from app.config import settings as app_settings
from app.models import AuxSnap, EquitySnap, FactorSnap, Memory, NewsItem, Observation, Position, utcnow
from app.news import recent_for_api, refresh as news_refresh
from app.market import EXTRA_FIELDS
from app.universe import active_symbols

MAX_BRIEF = 280
SNAP_WRITE_SEC = 180
INGEST_SEC = SNAP_WRITE_SEC
SNAP_KEEP_HOURS = 6
FACTOR_PER_SYMBOL = 80
AUX_PER_FEED = 40
_INGEST_LOCK = threading.Lock()
_STATUS: dict = {
    "ok": None,
    "last_at": None,
    "error": None,
    "news": 0,
    "obs": 0,
    "memories": 0,
    "factors": 0,
    "aux": 0,
}


def status() -> dict:
    """给看板的采集状态。进程刚起来时从库里恢复。"""
    st = dict(_STATUS)
    if st.get("last_at"):
        return st
    db = SessionLocal()
    try:
        return _hydrate_status(db)
    finally:
        db.close()


def run_ingest() -> dict:
    """跑一轮采集并写入数据库。失败不阻断交易。上一轮没完则跳过。"""
    if not _INGEST_LOCK.acquire(blocking=False):
        return status()
    try:
        return _run_ingest()
    finally:
        _INGEST_LOCK.release()


def _run_ingest() -> dict:
    """采集本体。由 run_ingest 持锁调用。"""
    db = SessionLocal()
    try:
        trader = get_or_create_trader(db)
        ensure_standing(db, trader.id)
        news_n = 0
        try:
            news_refresh(db)
            news_n = db.query(NewsItem).count()
        except Exception as exc:  # noqa: BLE001
            _note(db, trader.id, "event", f"新闻采集失败: {exc}"[:240])

        aux_n = _save_aux(db, trader.id)
        factor_n = _save_factors(db, trader.id)

        digest = _news_digest(db)
        if digest:
            _note(db, trader.id, "digest", digest)

        _snap_equity(db, trader)
        from app.models import Trader as TraderRow

        for other in db.query(TraderRow).all():
            if other.id != trader.id:
                _snap_equity(db, other)
        _prune(db, trader.id)
        db.commit()
        obs_n = db.query(Observation).filter(Observation.trader_id == trader.id).count()
        mem_n = db.query(Memory).filter(Memory.trader_id == trader.id).count()
        _STATUS.update(
            ok=True,
            last_at=utcnow().isoformat(),
            error=None,
            news=news_n,
            obs=obs_n,
            memories=mem_n,
            factors=factor_n,
            aux=aux_n,
        )
        from app.runtime import note_exchange

        note_exchange(factor_n > 0 or aux_n > 0)
        return status()
    except Exception as exc:  # noqa: BLE001
        _STATUS.update(ok=False, last_at=utcnow().isoformat(), error=str(exc)[:200])
        try:
            from app.runtime import note_exchange

            note_exchange(False)
        except Exception:
            pass
        try:
            db.rollback()
        except Exception:
            pass
        return status()
    finally:
        db.close()


def live_payload(db: Session | None = None) -> dict:
    """页面实时采集：只读库，不再打外部接口。"""
    own = db is None
    db = db or SessionLocal()
    try:
        trader = get_or_create_trader(db)
        factors = latest_factor_rows(db, trader.id)
        aux = _latest_aux(db, trader.id)
        news = [
            {
                "id": n.id,
                "source": n.source,
                "title": n.title,
                "url": n.url,
                "symbols": _safe_json(n.symbols),
                "ts": n.fetched_at.isoformat() if n.fetched_at else None,
            }
            for n in recent_for_api(db, 12)
        ]
        feed = [
            {
                "id": o.id,
                "kind": o.kind,
                "content": o.content,
                "ts": o.ts.isoformat() if o.ts else None,
            }
            for o in (
                db.query(Observation)
                .filter(Observation.trader_id == trader.id)
                .order_by(Observation.id.desc())
                .limit(16)
                .all()
            )
        ]
        st = _hydrate_status(db) if not status().get("last_at") else status()
        fng = next((x for x in aux if x.get("id") == "aux_fng"), None)
        mcap = next((x for x in aux if x.get("id") == "aux_mktcap"), None)
        cal = next((x for x in aux if x.get("id") == "aux_calendar"), None)
        watch_row = (
            db.query(Observation)
            .filter(Observation.trader_id == trader.id, Observation.kind == "watch")
            .order_by(Observation.id.desc())
            .first()
        )
        watch = None
        if watch_row:
            bits = [x for x in str(watch_row.content or "").split(",") if x]
            watch = {
                "ts": watch_row.ts.isoformat() if watch_row.ts else None,
                "sig": watch_row.content,
                "labels": [watch_label(x) for x in bits],
            }
        return {
            **st,
            "factors": factors,
            "aux": aux,
            "headlines": news,
            "feed": feed,
            "fng": (fng or {}).get("data") or {},
            "mcap": (mcap or {}).get("data") or {},
            "calendar": {
                "text": (cal or {}).get("text"),
                **(((cal or {}).get("data") or {}) if isinstance((cal or {}).get("data"), dict) else {}),
            },
            "watch": watch,
        }
    finally:
        if own:
            db.close()


def latest_factor_rows(db: Session | None = None, trader_id: int | None = None) -> list[dict]:
    """每个品种最新一条因子，给总览和因子表。"""
    own = db is None
    db = db or SessionLocal()
    try:
        if trader_id is None:
            trader_id = get_or_create_trader(db).id
        wanted = active_symbols()
        if not wanted:
            return []
        latest = (
            db.query(FactorSnap.symbol, func.max(FactorSnap.id).label("mid"))
            .filter(FactorSnap.trader_id == trader_id, FactorSnap.symbol.in_(wanted))
            .group_by(FactorSnap.symbol)
            .subquery()
        )
        snaps = (
            db.query(FactorSnap)
            .join(latest, (FactorSnap.symbol == latest.c.symbol) & (FactorSnap.id == latest.c.mid))
            .all()
        )
        by_sym = {s.symbol: s for s in snaps}
        return [_factor_out(by_sym[sym]) for sym in wanted if sym in by_sym]
    finally:
        if own:
            db.close()


def _hydrate_status(db: Session) -> dict:
    """用库里最新快照填采集状态，避免重启后显示「采集启动」。"""
    st = dict(_STATUS)
    last = db.query(Observation).order_by(Observation.id.desc()).first()
    if not last:
        last_f = db.query(FactorSnap).order_by(FactorSnap.id.desc()).first()
        ts = last_f.ts if last_f else None
    else:
        ts = last.ts
    if ts:
        st["ok"] = True
        st["last_at"] = ts.isoformat() if hasattr(ts, "isoformat") else str(ts)
    st["news"] = db.query(NewsItem).count()
    st["obs"] = db.query(Observation).count()
    st["memories"] = db.query(Memory).count()
    st["factors"] = db.query(FactorSnap.symbol).distinct().count()
    st["aux"] = db.query(AuxSnap.feed_id).distinct().count()
    return st


def world_brief(db: Session, trader_id: int) -> str:
    """压进决策提示的 WORLD 块。"""
    lines = []
    st = status()
    if st.get("last_at"):
        lines.append(
            f"last_ingest={st['last_at']} news={st.get('news', 0)} factors={st.get('factors', 0)} aux={st.get('aux', 0)}"
        )
    if st.get("error"):
        lines.append(f"ingest_error={st['error']}")
    for row in latest_factor_rows(db, trader_id):
        lines.append(
            f"- {row['symbol']} mark={_n(row.get('mark'))} RSI={_n(row.get('rsi'))} "
            f"MACD={_n(row.get('macd'))} fund={_n(row.get('funding'))}"
        )
    for item in _latest_aux(db, trader_id)[:6]:
        if item.get("text"):
            lines.append(f"- {item.get('name')}: {item['text'][:160]}")
    news = recent_for_api(db, 6)
    if news:
        lines.append("headlines:")
        for n in news[:6]:
            lines.append(f"- {n.source}: {n.title[:100]}")
    return "\n".join(lines) if lines else "(collecting)"


def holds_need_watch(db: Session, trader) -> bool:
    """持仓或启用品种刚出现相关新闻时叫醒。空仓也要看名单币的突发。"""
    if not (trader.running or getattr(trader, "predicting", 0)) or not trader.last_cycle_at:
        return False
    holds = [
        p.symbol
        for p in db.query(Position).filter(Position.trader_id == trader.id, Position.status == "open").all()
    ]
    watch = set(holds) | set(active_symbols())
    if not watch:
        return False
    rows = (
        db.query(NewsItem)
        .filter(NewsItem.fetched_at > trader.last_cycle_at)
        .order_by(NewsItem.id.desc())
        .limit(40)
        .all()
    )
    for n in rows:
        try:
            syms = set(json.loads(n.symbols or "[]"))
        except json.JSONDecodeError:
            continue
        if watch & syms:
            return True
    return False


def structure_alerts(db: Session, trader_id: int) -> list[str]:
    """资金费极端、OI 急变、恐慌贪婪跳档、24h 暴涨暴跌。只读已入库快照。"""
    alerts: list[str] = []
    for sym in active_symbols():
        rows = (
            db.query(FactorSnap)
            .filter(FactorSnap.trader_id == trader_id, FactorSnap.symbol == sym)
            .order_by(FactorSnap.id.desc())
            .limit(2)
            .all()
        )
        if not rows:
            continue
        cur = rows[0]
        if cur.funding is not None and abs(cur.funding) >= app_settings.watch_funding:
            alerts.append(f"fund:{sym}:{cur.funding:.5f}")
        if len(rows) == 2 and cur.oi and rows[1].oi and rows[1].oi > 0:
            chg = (cur.oi - rows[1].oi) / rows[1].oi
            if abs(chg) >= app_settings.watch_oi_pct:
                alerts.append(f"oi:{sym}:{chg:+.1%}")
    fngs = (
        db.query(AuxSnap)
        .filter(AuxSnap.trader_id == trader_id, AuxSnap.feed_id == "aux_fng")
        .order_by(AuxSnap.id.desc())
        .limit(2)
        .all()
    )
    if len(fngs) == 2:
        v0 = _aux_num(fngs[0], "value")
        v1 = _aux_num(fngs[1], "value")
        if v0 is not None and v1 is not None and abs(v0 - v1) >= app_settings.watch_fng_jump:
            alerts.append(f"fng:{v1:.0f}->{v0:.0f}")
    tick = (
        db.query(AuxSnap)
        .filter(AuxSnap.trader_id == trader_id, AuxSnap.feed_id == "aux_ticker24")
        .order_by(AuxSnap.id.desc())
        .first()
    )
    data = _aux_payload(tick) if tick else {}
    if isinstance(data, dict):
        for sym, row in data.items():
            if not isinstance(row, dict):
                continue
            chg = row.get("chg")
            try:
                chg_n = float(chg)
            except (TypeError, ValueError):
                continue
            if abs(chg_n) >= app_settings.watch_chg_24h:
                alerts.append(f"chg24:{sym}:{chg_n:+.1f}")
    cal = (
        db.query(AuxSnap)
        .filter(AuxSnap.trader_id == trader_id, AuxSnap.feed_id == "aux_calendar")
        .order_by(AuxSnap.id.desc())
        .first()
    )
    payload = _aux_payload(cal) if cal else {}
    now = utcnow()
    for ev in payload.get("events") or []:
        if not isinstance(ev, dict):
            continue
        raw = ev.get("ts")
        if not raw:
            continue
        try:
            ts = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        sec = (ts - now).total_seconds()
        if -3600 <= sec <= 6 * 3600:
            name = str(ev.get("title_cn") or ev.get("title") or "数据")
            alerts.append(f"cal:{name}")
    return alerts


def any_news_since_cycle(db: Session, trader) -> bool:
    """上一轮之后有新新闻就叫醒，不限于已持仓。"""
    if not trader.last_cycle_at:
        return False
    last = trader.last_cycle_at
    row = (
        db.query(NewsItem.id)
        .filter(NewsItem.fetched_at > last)
        .order_by(NewsItem.id.desc())
        .first()
    )
    return row is not None


def should_wake(db: Session, trader) -> bool:
    """新闻或结构异动提前决策。前期不怕 token，90 秒就能再叫。"""
    if not (trader.running or getattr(trader, "predicting", 0)) or not trader.last_cycle_at:
        return False
    last = trader.last_cycle_at
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    if (utcnow() - last).total_seconds() < 90:
        return False
    if any_news_since_cycle(db, trader):
        return True
    if holds_need_watch(db, trader):
        return True
    alerts = structure_alerts(db, trader.id)
    if not alerts:
        return False
    sig = ",".join(alerts)
    prev = (
        db.query(Observation)
        .filter(Observation.trader_id == trader.id, Observation.kind == "watch")
        .order_by(Observation.id.desc())
        .first()
    )
    if prev and prev.content == sig and prev.ts:
        ts = prev.ts if prev.ts.tzinfo else prev.ts.replace(tzinfo=timezone.utc)
        if (utcnow() - ts).total_seconds() < 8 * 60:
            return False
    return True


def watch_label(token: str) -> str:
    """把异动签名翻成中文。"""
    raw = (token or "").strip()
    if not raw or raw == "news":
        return "持仓相关新闻"
    kind, _, rest = raw.partition(":")
    names = {
        "fund": "资金费极端",
        "oi": "持仓量急变",
        "fng": "恐慌贪婪跳档",
        "chg24": "24小时暴涨暴跌",
        "cal": "宏观公布",
    }
    title = names.get(kind, kind)
    if not rest:
        return title
    if kind == "fng":
        return f"{title} {rest}"
    if kind == "cal":
        return f"{title} {rest}"
    sym, _, val = rest.partition(":")
    short = str(sym).replace("USDT", "")
    return f"{short} {title}" + (f" {val}" if val else "")


def note_watch(db: Session, trader_id: int) -> str:
    """记下这次叫醒的签名，避免同一异动连喊。"""
    alerts = structure_alerts(db, trader_id)
    sig = ",".join(alerts) or "news"
    _note(db, trader_id, "watch", sig)
    return sig


def _aux_payload(row: AuxSnap | None) -> dict:
    """辅助快照 JSON。"""
    if not row or not row.payload:
        return {}
    try:
        data = json.loads(row.payload)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _aux_num(row: AuxSnap, key: str) -> float | None:
    """辅助 payload 里的数字。"""
    val = _aux_payload(row).get(key)
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _save_aux(db: Session, trader_id: int) -> int:
    """辅助数据入库。"""
    n = 0
    try:
        from app.aux import snapshot

        snap = snapshot(enabled_only=True)
    except Exception as exc:  # noqa: BLE001
        _note(db, trader_id, "event", f"辅助数据失败: {exc}"[:240])
        return 0
    texts = []
    for it in snap.get("items") or []:
        fid = str(it.get("id") or "")
        if not fid:
            continue
        if _recent_row(
            db,
            AuxSnap,
            AuxSnap.trader_id == trader_id,
            AuxSnap.feed_id == fid,
            seconds=SNAP_WRITE_SEC,
        ):
            continue
        db.add(
            AuxSnap(
                trader_id=trader_id,
                feed_id=fid,
                name=str(it.get("name") or fid),
                ok=1 if it.get("ok") else 0,
                text=str(it.get("text") or it.get("error") or "")[:800],
                payload=json.dumps(it.get("data") or {}, ensure_ascii=False)[:4000],
            )
        )
        n += 1
        if it.get("ok") and it.get("text"):
            fid = it.get("id")
            name = str(it.get("name") or fid)
            text = str(it.get("text"))
            if fid == "aux_ticker24":
                text = " ".join(text.split()[:6])
            elif fid in {"aux_ls_global", "aux_taker", "aux_ls_top_account"}:
                text = " ".join(text.split()[:4])
            if fid in {"aux_fng", "aux_mktcap", "aux_ls_global", "aux_taker", "aux_calendar"}:
                texts.append(f"{name}：{text}")
    if texts:
        blob = "\n".join(texts)[:MAX_BRIEF]
        _note(db, trader_id, "aux", blob.replace("\n", " ")[:800])
    return n


def _save_factors(db: Session, trader_id: int) -> int:
    """因子快照入库。"""
    try:
        from app.market import fetch_strip

        strip = fetch_strip()
    except Exception as exc:  # noqa: BLE001
        _note(db, trader_id, "event", f"行情采集失败: {exc}"[:240])
        return 0
    n = 0
    bits = []
    for sym, row in strip.items():
        extra = {}
        for field in EXTRA_FIELDS.values():
            if row.get(field) is not None:
                extra[field] = row.get(field)
        if _recent_row(
            db,
            FactorSnap,
            FactorSnap.trader_id == trader_id,
            FactorSnap.symbol == sym,
            seconds=SNAP_WRITE_SEC,
        ):
            continue
        db.add(
            FactorSnap(
                trader_id=trader_id,
                symbol=sym,
                mark=float(row.get("mark") or 0),
                rsi=row.get("rsi") if row.get("rsi") is not None else row.get("rsi15"),
                macd=row.get("macd"),
                ema20=row.get("ema20"),
                ema50=row.get("ema50"),
                atr=row.get("atr"),
                funding=row.get("funding"),
                oi=row.get("oi"),
                long_short=row.get("long_short"),
                basis=row.get("basis"),
                extra=json.dumps(extra, ensure_ascii=False) if extra else None,
            )
        )
        n += 1
        rsi_v = row.get("rsi") if row.get("rsi") is not None else row.get("rsi15")
        rsi_s = f"RSI{rsi_v:.0f}" if rsi_v is not None else "RSI—"
        bits.append(f"{sym.replace('USDT', '')} {rsi_s}")
    if bits:
        _note(db, trader_id, "market", " ".join(bits))
    return n


def _latest_aux(db: Session, trader_id: int) -> list[dict]:
    """每个辅助源最新一条。"""
    seen = set()
    out = []
    rows = (
        db.query(AuxSnap)
        .filter(AuxSnap.trader_id == trader_id)
        .order_by(AuxSnap.id.desc())
        .limit(40)
        .all()
    )
    for r in rows:
        if r.feed_id in seen:
            continue
        seen.add(r.feed_id)
        data = {}
        if r.payload:
            try:
                data = json.loads(r.payload)
            except json.JSONDecodeError:
                data = {}
        out.append(
            {
                "id": r.feed_id,
                "name": r.name,
                "ok": bool(r.ok),
                "text": r.text,
                "data": data,
                "ts": r.ts.isoformat() if r.ts else None,
            }
        )
    return out


def _factor_out(snap: FactorSnap) -> dict:
    """因子行。"""
    rsi_v = snap.rsi
    hint = "n/a"
    if rsi_v is not None:
        hint = "超买" if rsi_v >= 70 else ("超卖" if rsi_v <= 30 else "中性")
    fund_hint = "n/a"
    if snap.funding is not None:
        fund_hint = "多头拥挤" if snap.funding >= 0.0003 else ("空头拥挤" if snap.funding <= -0.0003 else "正常")
    out = {
        "symbol": snap.symbol,
        "mark": snap.mark,
        "rsi": snap.rsi,
        "rsi_hint": hint,
        "macd": snap.macd,
        "ema20": snap.ema20,
        "ema50": snap.ema50,
        "atr": snap.atr,
        "funding": snap.funding,
        "funding_hint": fund_hint,
        "oi": snap.oi,
        "long_short": snap.long_short,
        "basis": snap.basis,
        "ts": snap.ts.isoformat() if snap.ts else None,
    }
    extra = _safe_json(getattr(snap, "extra", None))
    if isinstance(extra, dict):
        out.update(extra)
    return out


def _recent_row(db: Session, model, *filters, seconds: int) -> bool:
    """同类快照是否刚写过。"""
    last = db.query(model).filter(*filters).order_by(model.id.desc()).first()
    if not last or not getattr(last, "ts", None):
        return False
    ts = last.ts if last.ts.tzinfo else last.ts.replace(tzinfo=timezone.utc)
    return (utcnow() - ts).total_seconds() < seconds


def trim_hot_snaps(db: Session, trader_id: int | None = None) -> None:
    """因子/辅助/观察只留几小时，并且每个品种只留最近一批。"""
    cutoff = utcnow() - timedelta(hours=SNAP_KEEP_HOURS)
    obs = db.query(Observation).filter(Observation.ts < cutoff)
    fac = db.query(FactorSnap).filter(FactorSnap.ts < cutoff)
    aux = db.query(AuxSnap).filter(AuxSnap.ts < cutoff)
    if trader_id is not None:
        obs = obs.filter(Observation.trader_id == trader_id)
        fac = fac.filter(FactorSnap.trader_id == trader_id)
        aux = aux.filter(AuxSnap.trader_id == trader_id)
    obs.delete(synchronize_session=False)
    fac.delete(synchronize_session=False)
    aux.delete(synchronize_session=False)
    where = "trader_id = :tid" if trader_id is not None else "1=1"
    params = {"tid": trader_id, "fk": FACTOR_PER_SYMBOL, "ak": AUX_PER_FEED}
    db.execute(
        text(
            f"""
            DELETE FROM factor_snaps WHERE id IN (
              SELECT id FROM (
                SELECT id, row_number() OVER (PARTITION BY trader_id, symbol ORDER BY id DESC) AS rn
                FROM factor_snaps WHERE {where}
              ) t WHERE rn > :fk
            )
            """
        ),
        params,
    )
    db.execute(
        text(
            f"""
            DELETE FROM aux_snaps WHERE id IN (
              SELECT id FROM (
                SELECT id, row_number() OVER (PARTITION BY trader_id, feed_id ORDER BY id DESC) AS rn
                FROM aux_snaps WHERE {where}
              ) t WHERE rn > :ak
            )
            """
        ),
        params,
    )


def _note(db: Session, trader_id: int, kind: str, content: str, symbol: str | None = None) -> None:
    """写一条观察流水。"""
    if kind in {"market", "aux", "digest"} and _recent_row(
        db,
        Observation,
        Observation.trader_id == trader_id,
        Observation.kind == kind,
        seconds=SNAP_WRITE_SEC,
    ):
        return
    db.add(
        Observation(
            trader_id=trader_id,
            kind=kind,
            symbol=symbol,
            content=content[:1200],
        )
    )


def _clip_aux(text: str) -> str:
    """情绪块压短。"""
    return " ".join(text.split())[:MAX_BRIEF]


def _news_digest(db: Session) -> str:
    """最近标题压成一条简报。"""
    rows = recent_for_api(db, 5)
    if not rows:
        return ""
    parts = [f"{n.source} · {n.title[:72]}" for n in rows[:4]]
    return "\n".join(parts)[:MAX_BRIEF]


def _snap_equity(db: Session, trader) -> None:
    """采集时顺带记下真实权益，曲线不必等交易启动。"""
    from app.config import settings as st
    from app.venue import BinanceVenue

    net = (getattr(trader, "network", None) or st.binance_network or "testnet").lower()
    if net == "mainnet":
        if not (st.binance_mainnet_api_key and st.binance_mainnet_api_secret):
            return
    elif not (st.binance_testnet_api_key and st.binance_testnet_api_secret):
        return
    last = (
        db.query(EquitySnap)
        .filter(EquitySnap.trader_id == trader.id)
        .order_by(EquitySnap.id.desc())
        .first()
    )
    if last and last.ts:
        ts = last.ts if last.ts.tzinfo else last.ts.replace(tzinfo=timezone.utc)
        if (utcnow() - ts).total_seconds() < 50:
            return
    try:
        snap = BinanceVenue(network=net).snapshot([])
    except Exception:
        return
    trader.last_equity = snap.equity
    trader.last_cash = snap.cash
    trader.last_unrealized = snap.unrealized
    from app.account import sync_venue_account

    sync_venue_account(db, trader, live_equity=snap.equity, notify=False)
    if trader.starting_equity is None and snap.equity:
        trader.starting_equity = snap.equity
    btc = None
    row = (
        db.query(FactorSnap)
        .filter(FactorSnap.trader_id == trader.id, FactorSnap.symbol == "BTCUSDT")
        .order_by(FactorSnap.id.desc())
        .first()
    )
    if row:
        btc = row.mark
    db.add(
        EquitySnap(
            trader_id=trader.id,
            equity=snap.equity,
            cash=snap.cash,
            unrealized=snap.unrealized,
            btc_mark=btc,
        )
    )
    try:
        from app.circuit import apply_circuit

        from app.alloc import working_equity

        apply_circuit(db, trader, working_equity(snap, trader.network), notify_change=bool(trader.running))
    except Exception:
        pass


def _prune(db: Session, trader_id: int) -> None:
    """快照只留 6 小时并封顶，权益 10 天。失败决策顺手清。"""
    trim_hot_snaps(db, trader_id)
    old_eq = utcnow() - timedelta(days=10)
    db.query(EquitySnap).filter(EquitySnap.trader_id == trader_id, EquitySnap.ts < old_eq).delete()
    try:
        from app.ops import purge_runtime_junk

        if not getattr(_prune, "_purged", False):
            purge_runtime_junk(db)
            _prune._purged = True  # type: ignore[attr-defined]
    except Exception:
        pass


def _safe_json(raw: str | None):
    """symbols 字段。"""
    try:
        return json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []


def _n(v) -> str:
    """空值。"""
    if v is None:
        return "n/a"
    try:
        return f"{float(v):.4g}"
    except (TypeError, ValueError):
        return "n/a"
