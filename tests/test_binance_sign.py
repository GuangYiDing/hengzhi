"""签名与数量精度。"""

from app.binance_client import floor_step, sign_query


def test_sign_stable():
    """同一参数签名稳定且为 64 位 hex。"""
    s = sign_query("secret", {"symbol": "BTCUSDT", "timestamp": 1})
    assert s == sign_query("secret", {"symbol": "BTCUSDT", "timestamp": 1})
    assert len(s) == 64
    assert s != sign_query("other", {"symbol": "BTCUSDT", "timestamp": 1})


def test_floor_step_qty():
    """LOT_SIZE 向下取整。"""
    assert floor_step(1.239, 0.001) == 1.239
    assert floor_step(1.2399, 0.001) == 1.239
    assert floor_step(0.15, 0.1) == 0.1
