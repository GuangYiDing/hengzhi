"""币安 USDT-M REST：公开行情 + HMAC 签名交易。测试网/正式网只换 base。"""

from __future__ import annotations

import hashlib
import hmac
import math
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from app.config import settings


def _ipv4_client(timeout: float) -> httpx.Client:
    """签名请求强制 IPv4。本机若走 IPv6，币安白名单对不上会 401。"""
    try:
        return httpx.Client(
            timeout=timeout,
            transport=httpx.HTTPTransport(local_address="0.0.0.0"),
        )
    except TypeError:
        return httpx.Client(timeout=timeout)


class BinanceError(RuntimeError):
    """币安 HTTP 或业务错误。"""

    def __init__(self, message: str, status: int = 0, payload: Any = None, transient: bool = False):
        super().__init__(message)
        self.status = status
        self.payload = payload
        self.transient = transient


def sign_query(secret: str, params: dict[str, Any]) -> str:
    """HMAC-SHA256 签名。单测可直接调用。"""
    query = urlencode(params, doseq=True)
    return hmac.new(secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()


def floor_step(value: float, step: float) -> float:
    """按 LOT_SIZE/TICK_SIZE 向下取整，避免超量。"""
    if step <= 0:
        return value
    n = math.floor(value / step + 1e-12) * step
    # 去掉二进制浮点尾巴
    text = f"{step:.10f}".rstrip("0")
    decimals = len(text.split(".")[1]) if "." in text else 0
    return float(f"{n:.{decimals}f}")


class BinanceClient:
    """同步 httpx 客户端，Engine 在线程池里用也行；我们在 async 里 to_thread。"""

    def __init__(
        self,
        base: str | None = None,
        api_key: str | None = None,
        api_secret: str | None = None,
        timeout: float = 15.0,
        allow_mainnet: bool = False,
    ):
        self.base = (base or settings.fapi_base).rstrip("/")
        self.api_key = api_key if api_key is not None else settings.active_api_key
        self.api_secret = api_secret if api_secret is not None else settings.active_api_secret
        self.timeout = timeout
        self.allow_mainnet = allow_mainnet
        self._filters: dict[str, dict[str, float]] = {}

    def _headers(self, signed: bool) -> dict[str, str]:
        """组装请求头。密钥只放 Header，不进日志。"""
        h = {"Accept": "application/json"}
        if signed or self.api_key:
            h["X-MBX-APIKEY"] = self.api_key
        return h

    def _public_hosts(self) -> list[str]:
        """公开行情优先走 www.binance.com（fapi/testnet 在部分地区慢或 451）。"""
        www = "https://www.binance.com"
        primary = self.base.rstrip("/")
        hosts = [www]
        if primary != www:
            hosts.append(primary)
        return hosts

    def public(self, method: str, path: str, params: dict | None = None) -> Any:
        """公开接口，无需签名。"""
        last: Exception | None = None
        timeout = min(self.timeout, 8.0)
        for host in self._public_hosts():
            url = host + path
            for _ in range(2):
                try:
                    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
                        r = client.request(method, url, params=params or {}, headers=self._headers(False))
                    if r.status_code in {403, 451}:
                        last = BinanceError(f"币安 {r.status_code}", r.status_code)
                        break
                    return self._parse(r)
                except (httpx.TransportError, httpx.RemoteProtocolError) as exc:
                    last = exc
        raise BinanceError(f"币安行情连不上: {last}") from last

    def signed(self, method: str, path: str, params: dict | None = None) -> Any:
        """USER_DATA / TRADE，HMAC 签名。正式网未解锁直接拒绝。"""
        if "fapi.binance.com" in self.base and not settings.mainnet_unlocked and not self.allow_mainnet:
            raise BinanceError("正式网未解锁：设置 I_UNDERSTAND_MAINNET=yes")
        if not self.api_key or not self.api_secret:
            raise BinanceError("请在设置中填写币安 API Key 和 Secret（Secret 不会回显）")
        body = dict(params or {})
        body["timestamp"] = int(time.time() * 1000)
        body["recvWindow"] = settings.recv_window
        # 签名串与发送串必须同一套 urlencode，否则币安验签失败。
        query = urlencode(body)
        sig = hmac.new(self.api_secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()
        full = query + "&signature=" + sig
        url = self.base + path
        headers = self._headers(True)
        last: Exception | None = None
        # 下单 POST 禁止传输层盲重试：超时后原单可能已成交。
        tail = path.rstrip("/").rsplit("/", 1)[-1]
        is_new_order = method.upper() == "POST" and tail in {"order", "algoOrder"}
        attempts = 1 if is_new_order else 2
        for _ in range(attempts):
            try:
                with _ipv4_client(self.timeout) as client:
                    if method.upper() == "GET":
                        r = client.get(url + "?" + full, headers=headers)
                    else:
                        h = {**headers, "Content-Type": "application/x-www-form-urlencoded"}
                        r = client.request(method.upper(), url, headers=h, content=full)
                return self._parse(r)
            except (httpx.TransportError, httpx.RemoteProtocolError) as exc:
                last = exc
        raise BinanceError(f"币安账户连不上: {last}", transient=True) from last

    def _parse(self, r: httpx.Response) -> Any:
        """解析 JSON；非 2xx 抛 BinanceError，正文不含密钥。"""
        try:
            data = r.json()
        except Exception as exc:
            raise BinanceError(f"非 JSON 响应 HTTP {r.status_code}", r.status_code) from exc
        if r.status_code >= 400:
            msg = data.get("msg") if isinstance(data, dict) else str(data)
            raise BinanceError(f"币安错误 {r.status_code}: {msg}", r.status_code, data)
        if isinstance(data, dict) and data.get("code") not in (None, 200, 0) and "msg" in data:
            # 部分接口 200 里仍带业务 code
            if data.get("code") not in (200, 0) and "orderId" not in data and "algoId" not in data:
                pass
        return data

    def ping(self) -> None:
        """连通性。"""
        self.public("GET", "/fapi/v1/ping")

    def klines(self, symbol: str, interval: str, limit: int = 80) -> list[list]:
        """K 线。"""
        return self.public(
            "GET",
            "/fapi/v1/klines",
            {"symbol": symbol, "interval": interval, "limit": limit},
        )

    def premium(self, symbol: str | None = None) -> Any:
        """标记价与资金费。"""
        params = {"symbol": symbol} if symbol else None
        return self.public("GET", "/fapi/v1/premiumIndex", params)

    def open_interest(self, symbol: str) -> Any:
        """持仓量。测试网可能没有，调用方要容忍失败。"""
        return self.public("GET", "/fapi/v1/openInterest", {"symbol": symbol})

    def long_short(self, symbol: str) -> Any:
        """多空比，失败由上层忽略。"""
        return self.public(
            "GET",
            "/futures/data/globalLongShortAccountRatio",
            {"symbol": symbol, "period": "1h", "limit": 1},
        )

    def load_filters(self, symbols: list[str]) -> None:
        """缓存 LOT_SIZE / PRICE_FILTER。"""
        info = self.public("GET", "/fapi/v1/exchangeInfo")
        want = set(symbols)
        for s in info.get("symbols", []):
            name = s.get("symbol")
            if name not in want:
                continue
            step = 0.001
            tick = 0.01
            min_qty = 0.0
            min_notional = 0.0
            for f in s.get("filters", []):
                if f.get("filterType") == "LOT_SIZE":
                    step = float(f["stepSize"])
                    min_qty = float(f.get("minQty") or 0)
                elif f.get("filterType") == "PRICE_FILTER":
                    tick = float(f["tickSize"])
                elif f.get("filterType") in {"MIN_NOTIONAL", "NOTIONAL"}:
                    min_notional = float(f.get("notional") or f.get("minNotional") or 0)
            self._filters[name] = {
                "step": step,
                "tick": tick,
                "min_qty": min_qty,
                "min_notional": min_notional,
            }

    def quantize_qty(self, symbol: str, qty: float) -> float:
        """数量精度。"""
        step = self._filters.get(symbol, {}).get("step", 0.001)
        return floor_step(qty, step)

    def quantize_price(self, symbol: str, price: float) -> float:
        """价格精度。"""
        tick = self._filters.get(symbol, {}).get("tick", 0.01)
        return floor_step(price, tick)

    def min_qty(self, symbol: str) -> float:
        """最小下单量。"""
        return float(self._filters.get(symbol, {}).get("min_qty") or 0)

    def account(self) -> dict:
        """账户余额。优先 v2。"""
        return self.signed("GET", "/fapi/v2/account")

    def position_risk(self) -> list:
        """全部持仓风险。"""
        data = self.signed("GET", "/fapi/v2/positionRisk")
        return data if isinstance(data, list) else []

    def set_leverage(self, symbol: str, leverage: int) -> None:
        """调整杠杆，已是该值时币安也可能返回成功。"""
        self.signed("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": int(leverage)})

    def set_isolated(self, symbol: str) -> None:
        """尽量逐仓。已是逐仓时忽略 -4046。"""
        try:
            self.signed(
                "POST",
                "/fapi/v1/marginType",
                {"symbol": symbol, "marginType": "ISOLATED"},
            )
        except BinanceError as exc:
            if exc.payload and str(exc.payload.get("code")) in {"-4046", "4046"}:
                return
            msg = str(exc)
            if "No need to change" in msg or "margin type" in msg.lower() and "not modified" in msg.lower():
                return
            # 测试网有时文案不同，已是逐仓继续
            if "already" in msg.lower():
                return
            raise

    def new_algo_order(self, **params: Any) -> dict:
        """条件单走 Algo：STOP_MARKET / TAKE_PROFIT_MARKET 不能再打 /fapi/v1/order。"""
        from app.orders import is_duplicate_order, make_client_order_id, maybe_submitted

        symbol = str(params.get("symbol") or "")
        cid = str(params.get("clientAlgoId") or params.get("newClientOrderId") or "").strip()
        if not cid:
            typ = str(params.get("type") or "")
            kind = "t" if "TAKE_PROFIT" in typ else "s"
            cid = make_client_order_id(kind, symbol)
        params["clientAlgoId"] = cid
        params.pop("newClientOrderId", None)
        params.setdefault("algoType", "CONDITIONAL")
        try:
            data = self.signed("POST", "/fapi/v1/algoOrder", params)
            return data if isinstance(data, dict) else {}
        except BinanceError as exc:
            if is_duplicate_order(exc):
                found = self.get_algo_order(client_id=cid)
                if found:
                    return found
                raise
            if not maybe_submitted(exc):
                raise
            found = self.get_algo_order(client_id=cid)
            if found:
                return found
            try:
                data = self.signed("POST", "/fapi/v1/algoOrder", params)
                return data if isinstance(data, dict) else {}
            except BinanceError as e2:
                if is_duplicate_order(e2):
                    found = self.get_algo_order(client_id=cid)
                    if found:
                        return found
                found = self.get_algo_order(client_id=cid)
                if found:
                    return found
                raise e2

    def get_algo_order(
        self,
        *,
        algo_id: str | int | None = None,
        client_id: str | None = None,
    ) -> dict:
        """查条件单。按 algoId 或 clientAlgoId。"""
        params: dict[str, Any] = {}
        if client_id:
            params["clientAlgoId"] = client_id
        elif algo_id is not None:
            params["algoId"] = algo_id
        else:
            return {}
        try:
            data = self.signed("GET", "/fapi/v1/algoOrder", params)
            return data if isinstance(data, dict) else {}
        except BinanceError as exc:
            code = str((exc.payload or {}).get("code")) if isinstance(exc.payload, dict) else ""
            if code in {"-2013", "2013"} or "does not exist" in str(exc).lower():
                return {}
            raise

    def new_order(self, **params: Any) -> dict:
        """下单。必须带 clientOrderId；超时先查原单，禁止换号重发。"""
        from app.orders import is_duplicate_order, make_client_order_id, maybe_submitted

        symbol = str(params.get("symbol") or "")
        cid = str(params.get("newClientOrderId") or "").strip()
        if not cid:
            typ = str(params.get("type") or "")
            if typ in {"STOP_MARKET", "STOP"}:
                kind = "s"
            elif "TAKE_PROFIT" in typ:
                kind = "t"
            elif str(params.get("reduceOnly") or "").lower() == "true":
                kind = "c"
            else:
                kind = "o"
            cid = make_client_order_id(kind, symbol)
            params["newClientOrderId"] = cid
        try:
            return self.signed("POST", "/fapi/v1/order", params)
        except BinanceError as exc:
            if is_duplicate_order(exc):
                found = self.get_order(symbol, client_id=cid)
                if found:
                    return found
                raise
            if not maybe_submitted(exc):
                raise
            found = self.get_order(symbol, client_id=cid)
            if found:
                return found
            try:
                return self.signed("POST", "/fapi/v1/order", params)
            except BinanceError as e2:
                if is_duplicate_order(e2):
                    found = self.get_order(symbol, client_id=cid)
                    if found:
                        return found
                found = self.get_order(symbol, client_id=cid)
                if found:
                    return found
                raise e2

    def cancel_all(self, symbol: str) -> Any:
        """撤销该品种挂单，含 Algo 条件止盈止损。"""
        regular = self._cancel_quiet("DELETE", "/fapi/v1/allOpenOrders", {"symbol": symbol})
        self._cancel_quiet("DELETE", "/fapi/v1/algoOpenOrders", {"symbol": symbol})
        return regular

    def _cancel_quiet(self, method: str, path: str, params: dict) -> Any:
        """没有挂单时币安常回 400，不当失败。"""
        try:
            return self.signed(method, path, params)
        except BinanceError as exc:
            msg = str(exc).lower()
            if exc.status == 400 or "unknown order" in msg or "does not exist" in msg or "no order" in msg:
                return None
            raise

    def open_orders(self, symbol: str | None = None) -> list:
        """当前挂单，普通单与 Algo 条件单拼在一起。"""
        params = {"symbol": symbol} if symbol else {}
        data = self.signed("GET", "/fapi/v1/openOrders", params)
        rows = list(data) if isinstance(data, list) else []
        try:
            algo = self.signed("GET", "/fapi/v1/openAlgoOrders", params)
        except BinanceError:
            algo = []
        if isinstance(algo, dict):
            algo = algo.get("orders") or algo.get("data") or []
        if not isinstance(algo, list):
            algo = []
        for item in algo:
            if not isinstance(item, dict):
                continue
            row = dict(item)
            if not row.get("type"):
                row["type"] = row.get("orderType") or row.get("origType") or ""
            if row.get("orderId") in (None, "") and row.get("algoId") is not None:
                row["orderId"] = row.get("algoId")
            rows.append(row)
        return rows

    def user_trades(self, symbol: str, limit: int = 10) -> list:
        """最近成交：价格、数量、手续费、订单号。"""
        data = self.signed("GET", "/fapi/v1/userTrades", {"symbol": symbol, "limit": limit})
        return data if isinstance(data, list) else []

    def get_order(
        self,
        symbol: str,
        order_id: str | int | None = None,
        client_id: str | None = None,
    ) -> dict:
        """查单个订单。可按 orderId 或 origClientOrderId。没有则空字典。"""
        params: dict[str, Any] = {"symbol": symbol}
        if client_id:
            params["origClientOrderId"] = client_id
        elif order_id is not None:
            params["orderId"] = order_id
        else:
            return {}
        try:
            data = self.signed("GET", "/fapi/v1/order", params)
            return data if isinstance(data, dict) else {}
        except BinanceError as exc:
            code = str((exc.payload or {}).get("code")) if isinstance(exc.payload, dict) else ""
            if code in {"-2013", "2013"} or "does not exist" in str(exc).lower():
                return {}
            raise
