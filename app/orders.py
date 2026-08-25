"""下单幂等：clientOrderId 与超时后是否可能已成交。"""

from __future__ import annotations

import time
import uuid

from app.binance_client import BinanceError


def make_client_order_id(kind: str, symbol: str = "") -> str:
    """币安 newClientOrderId，最长 36，字母数字。"""
    k = (kind or "x")[0].lower()
    if k not in {"o", "c", "s", "t", "x"}:
        k = "x"
    stamp = int(time.time() * 1000)
    rand = uuid.uuid4().hex[:8]
    return f"hz{k}{stamp}{rand}"[:36]


def is_duplicate_order(exc: BinanceError) -> bool:
    """同一 clientOrderId 已存在。"""
    code = ""
    payload_msg = ""
    if isinstance(exc.payload, dict):
        code = str(exc.payload.get("code") or "")
        payload_msg = str(exc.payload.get("msg") or "")
    msg = f"{exc} {payload_msg}".lower()
    if code in {"-4015", "-4116", "4015", "4116"}:
        return True
    return "duplicate" in msg and "client" in msg


def maybe_submitted(exc: BinanceError) -> bool:
    """请求可能已到币安，禁止换新单号再发。"""
    if getattr(exc, "transient", False):
        return True
    if exc.status in {0, 502, 503, 504}:
        return True
    text = str(exc).lower()
    return "连不上" in str(exc) or "timeout" in text or "timed out" in text
