"""下单幂等：clientOrderId、禁止 POST 盲重试、超时后按原单恢复。"""

import httpx
import pytest

from app.binance_client import BinanceClient, BinanceError
from app.orders import is_duplicate_order, make_client_order_id, maybe_submitted


def test_client_order_id_shape():
    a = make_client_order_id("o", "BTCUSDT")
    b = make_client_order_id("c", "ETHUSDT")
    assert a.startswith("hzo")
    assert b.startswith("hzc")
    assert a != b
    assert len(a) <= 36
    assert a.isalnum()


def test_maybe_submitted_and_duplicate():
    assert maybe_submitted(BinanceError("币安账户连不上: timeout", transient=True))
    assert maybe_submitted(BinanceError("x", status=504))
    dup = BinanceError("币安错误 400: ClientOrderId is duplicate.", 400, {"code": -4015, "msg": "ClientOrderId is duplicate."})
    assert is_duplicate_order(dup)
    assert not is_duplicate_order(BinanceError("余额不足", 400, {"code": -2019}))


def test_signed_algo_order_no_transport_retry(monkeypatch):
    calls = []

    class Boom:
        def __enter__(self):
            calls.append(1)
            raise httpx.ConnectError("x")

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(httpx, "Client", lambda *a, **k: Boom())
    c = BinanceClient(base="https://testnet.binancefuture.com", api_key="k", api_secret="s")
    with pytest.raises(BinanceError) as ei:
        c.signed("POST", "/fapi/v1/algoOrder", {"symbol": "BTCUSDT"})
    assert ei.value.transient is True
    assert len(calls) == 1


def test_protect_uses_algo_order():
    from app.venue import BinanceVenue

    calls = []

    class C:
        def quantize_price(self, _symbol, price):
            return price

        def new_algo_order(self, **params):
            calls.append(params)
            return {"algoId": 88}

    v = BinanceVenue.__new__(BinanceVenue)
    v.client = C()
    assert v._protect("BTCUSDT", "long", "STOP_MARKET", 79600) == "88"
    assert calls[0]["algoType"] == "CONDITIONAL"
    assert calls[0]["type"] == "STOP_MARKET"
    assert calls[0]["side"] == "SELL"
    assert calls[0]["triggerPrice"] == 79600
    assert calls[0]["closePosition"] == "true"
    assert "stopPrice" not in calls[0]


def test_cancel_all_also_cancels_algo():
    paths = []

    class C(BinanceClient):
        def signed(self, method, path, params=None):  # type: ignore[override]
            paths.append((method, path))
            return {"ok": True}

    c = C(base="https://testnet.binancefuture.com", api_key="k", api_secret="s")
    c.cancel_all("ETHUSDT")
    assert ("DELETE", "/fapi/v1/allOpenOrders") in paths
    assert ("DELETE", "/fapi/v1/algoOpenOrders") in paths


def test_signed_order_no_transport_retry(monkeypatch):
    calls = []

    class Boom:
        def __enter__(self):
            calls.append(1)
            raise httpx.ConnectError("x")

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(httpx, "Client", lambda *a, **k: Boom())
    c = BinanceClient(base="https://testnet.binancefuture.com", api_key="k", api_secret="s")
    with pytest.raises(BinanceError) as ei:
        c.signed("POST", "/fapi/v1/order", {"symbol": "BTCUSDT"})
    assert ei.value.transient is True
    assert len(calls) == 1


def test_signed_get_still_retries(monkeypatch):
    calls = []

    class Boom:
        def __enter__(self):
            calls.append(1)
            raise httpx.ConnectError("x")

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(httpx, "Client", lambda *a, **k: Boom())
    c = BinanceClient(base="https://testnet.binancefuture.com", api_key="k", api_secret="s")
    with pytest.raises(BinanceError):
        c.signed("GET", "/fapi/v2/account", {})
    assert len(calls) == 2


def test_new_order_recovers_by_client_id():
    c = BinanceClient(base="https://testnet.binancefuture.com", api_key="k", api_secret="s")

    def fake_signed(method, path, params=None):
        params = params or {}
        if method == "POST":
            raise BinanceError("币安账户连不上: timeout", transient=True)
        if method == "GET" and params.get("origClientOrderId") == "hzo123":
            return {"orderId": 9, "status": "FILLED", "executedQty": "1", "avgPrice": "100"}
        return {}

    c.signed = fake_signed  # type: ignore[method-assign]
    r = c.new_order(symbol="BTCUSDT", side="BUY", type="MARKET", quantity=1, newClientOrderId="hzo123")
    assert r["orderId"] == 9


def test_new_algo_order_recovers_by_client_id():
    c = BinanceClient(base="https://testnet.binancefuture.com", api_key="k", api_secret="s")

    def fake_signed(method, path, params=None):
        params = params or {}
        if method == "POST":
            raise BinanceError("币安账户连不上: timeout", transient=True)
        if method == "GET" and params.get("clientAlgoId") == "hzs123":
            return {"algoId": 7, "status": "NEW"}
        return {}

    c.signed = fake_signed  # type: ignore[method-assign]
    r = c.new_algo_order(
        symbol="BTCUSDT",
        side="SELL",
        type="STOP_MARKET",
        triggerPrice=79600,
        clientAlgoId="hzs123",
    )
    assert r["algoId"] == 7


def test_new_order_duplicate_then_get():
    c = BinanceClient(base="https://testnet.binancefuture.com", api_key="k", api_secret="s")

    def fake_signed(method, path, params=None):
        params = params or {}
        if method == "POST":
            raise BinanceError("dup", 400, {"code": -4015, "msg": "ClientOrderId is duplicate."})
        if params.get("origClientOrderId") == "hzo9":
            return {"orderId": 3, "status": "FILLED"}
        return {}

    c.signed = fake_signed  # type: ignore[method-assign]
    r = c.new_order(symbol="BTCUSDT", side="BUY", type="MARKET", quantity=1, newClientOrderId="hzo9")
    assert r["orderId"] == 3
