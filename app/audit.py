"""本地运行事件。Telegram 另走 notify，这里保证库里能复盘。"""

from __future__ import annotations

from app.db import SessionLocal
from app.models import AppEvent


def record(
    trader_id: int | None,
    kind: str,
    title: str,
    detail: str = "",
    symbol: str | None = None,
    order_id: str | None = None,
) -> None:
    """独立会话写一条事件，不碰主路径事务。"""
    db = SessionLocal()
    try:
        db.add(
            AppEvent(
                trader_id=trader_id,
                kind=(kind or "ops")[:16],
                title=(title or "")[:200],
                detail=(detail or "")[:2000],
                symbol=(symbol or None),
                order_id=(order_id or None),
            )
        )
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
    finally:
        db.close()
