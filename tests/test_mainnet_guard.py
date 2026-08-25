"""正式网必须显式解锁。"""

from app.binance_client import BinanceClient, BinanceError
from app.config import settings


def test_mainnet_blocked(monkeypatch):
    """未解锁时拒绝签名请求，不会打到币安。"""
    monkeypatch.setattr(settings, "binance_network", "mainnet")
    monkeypatch.setattr(settings, "i_understand_mainnet", "no")
    c = BinanceClient(api_key="k", api_secret="s")
    try:
        c.signed("GET", "/fapi/v2/account")
        raise AssertionError("应当拦截")
    except BinanceError as exc:
        assert "未解锁" in str(exc)
