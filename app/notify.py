"""可选 Telegram 值班铃。没配则静默。"""

from __future__ import annotations

import httpx

from app.config import settings


def configured(token: str | None = None, chat: str | None = None) -> bool:
    """是否能发。"""
    tok = token if token is not None else settings.telegram_bot_token
    cid = chat if chat is not None else settings.telegram_chat_id
    return bool(tok and cid)


def send(text: str, token: str | None = None, chat: str | None = None) -> dict:
    """发送一条消息。失败不抛。"""
    tok = (token if token is not None else settings.telegram_bot_token) or ""
    cid = (chat if chat is not None else settings.telegram_chat_id) or ""
    if not tok or not cid:
        return {"ok": False, "error": "未配置 Telegram"}
    try:
        with httpx.Client(timeout=8.0) as client:
            r = client.post(
                f"https://api.telegram.org/bot{tok}/sendMessage",
                json={"chat_id": cid, "text": text[:3500]},
            )
            data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            if r.status_code >= 400 or not data.get("ok"):
                desc = (data.get("description") if isinstance(data, dict) else None) or f"HTTP {r.status_code}"
                return {"ok": False, "error": str(desc)[:200]}
        return {"ok": True}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:200]}


def event(
    title: str,
    detail: str = "",
    *,
    trader_id: int | None = None,
    symbol: str | None = None,
    order_id: str | None = None,
    kind: str | None = None,
) -> dict:
    """写本地事件，有 Telegram 再推一条。"""
    try:
        from app.audit import record

        record(trader_id, kind or _kind(title), title, detail, symbol=symbol, order_id=order_id)
    except Exception:
        pass
    body = f"衡知 {title}"
    if detail:
        body += "\n" + detail
    return send(body)


def _kind(title: str) -> str:
    """从标题猜事件类。"""
    t = title or ""
    if "熔断" in t:
        return "circuit"
    if "值班" in t or "心跳" in t:
        return "watchdog"
    if "备份" in t:
        return "backup"
    if "模型" in t:
        return "llm"
    if "全平" in t or "平仓" in t or "开仓" in t or "加仓" in t:
        return "order"
    if "止损" in t or "止盈" in t or "裸仓" in t or "回吐" in t or "保本" in t:
        return "protect"
    if "对账" in t:
        return "reconcile"
    return "ops"
