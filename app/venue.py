"""币安真实执行。测试网与正式网同一套代码，只换 base 与解锁开关。"""

from __future__ import annotations

import time

from app.binance_client import BinanceClient, BinanceError
from app.circuit import liq_distance
from app.config import settings
from app.orders import make_client_order_id
from app.schemas import AccountSnapshot, FillEvent, OpenOrder, PositionView
from app.universe import active_symbols

# 成交明细偶尔晚于下单回报，短重试。单测可把 TRADE_PAUSE 打成 0。
TRADE_RETRY = 5
TRADE_PAUSE = 0.2


def _f(v) -> float:
    """空值当 0。"""
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def estimate_taker_fee(qty: float, price: float) -> float:
    """没有成交明细时按 taker 估算，开平当场也要有手续费。"""
    if qty > 0 and price > 0:
        return abs(qty * price * settings.taker_fee)
    return 0.0


def exchange_side(action: str, pos_side: str) -> str:
    """本地多空 + 开平 → 币安 BUY/SELL。"""
    pos = (pos_side or "").lower()
    if (action or "").lower() == "close":
        return "SELL" if pos == "long" else "BUY"
    return "BUY" if pos == "long" else "SELL"


def _usdt_commission(item: dict) -> float:
    """只计 USDT/USDC 手续费，BNB 手续费不当美元记。"""
    asset = str(item.get("commissionAsset") or "").upper()
    if asset in {"USDT", "USDC"}:
        return abs(_f(item.get("commission")))
    return 0.0


def fee_from_order(resp: dict, fill_qty: float, avg: float) -> float:
    """优先用成交回报里的 USDT 手续费，否则按 taker 费率估算。"""
    total = 0.0
    used = False
    for f in resp.get("fills") or []:
        if not isinstance(f, dict):
            continue
        c = _usdt_commission(f)
        if c > 0 or str(f.get("commissionAsset") or "").upper() in {"USDT", "USDC"}:
            total += c
            used = True
    if used:
        return total
    comm = resp.get("commission")
    asset = str(resp.get("commissionAsset") or "").upper()
    if comm is not None and asset in {"USDT", "USDC"}:
        return abs(float(comm))
    return estimate_taker_fee(fill_qty, avg)


def agg_user_trades(trades: list) -> tuple[float, float, float, str]:
    """汇总成交明细：数量、均价、真实手续费、订单号。"""
    rows = [t for t in trades if isinstance(t, dict)]
    qty = sum(_f(t.get("qty")) for t in rows)
    notional = sum(_f(t.get("price")) * _f(t.get("qty")) for t in rows)
    fee = sum(_usdt_commission(t) for t in rows)
    avg = (notional / qty) if qty else 0.0
    oid = ""
    if rows:
        oid = str(rows[0].get("orderId") or "")
        for t in rows:
            if str(t.get("orderId") or ""):
                oid = str(t.get("orderId") or "")
                break
    return qty, avg, fee, oid


def match_user_trades(
    trades: list,
    *,
    order_id: str = "",
    qty: float = 0.0,
    side: str = "",
) -> list[dict]:
    """按订单号，或按方向+数量，匹配一组成交。"""
    rows = [t for t in trades if isinstance(t, dict)]
    side_u = (side or "").upper()
    if side_u:
        filtered = [t for t in rows if str(t.get("side") or "").upper() == side_u]
        if filtered:
            rows = filtered
    if order_id:
        hit = [t for t in rows if str(t.get("orderId") or "") == str(order_id)]
        if hit:
            return hit
    groups: dict[str, list[dict]] = {}
    order: list[str] = []
    for t in rows:
        oid = str(t.get("orderId") or "") or f"_i{id(t)}"
        if oid not in groups:
            groups[oid] = []
            order.append(oid)
        groups[oid].append(t)

    def _tmax(oid: str) -> int:
        return max(int(t.get("time") or 0) for t in groups[oid])

    order.sort(key=_tmax, reverse=True)
    grouped = [groups[k] for k in order]
    if qty > 0:
        best = None
        best_err = 1e18
        for g in grouped:
            q = sum(_f(t.get("qty")) for t in g)
            err = abs(q - qty)
            if err < best_err:
                best_err = err
                best = g
        if best is not None and best_err <= max(abs(qty) * 0.02, 1e-8):
            return best
    return grouped[0] if grouped else []


def pull_user_trades(
    client: BinanceClient,
    symbol: str,
    *,
    order_id: str = "",
    qty: float = 0.0,
    side: str = "",
) -> list[dict]:
    """下单后立刻拉成交明细；晚到则短重试。"""
    last: list = []
    getter = getattr(client, "user_trades", None)
    if not callable(getter):
        return []
    for i in range(TRADE_RETRY):
        try:
            last = list(getter(symbol, limit=80) or [])
        except Exception:
            last = []
        if order_id:
            hit = [t for t in last if isinstance(t, dict) and str(t.get("orderId") or "") == str(order_id)]
            if hit:
                return hit
        else:
            hit = match_user_trades(last, qty=qty, side=side)
            if hit:
                return hit
        if i + 1 < TRADE_RETRY and TRADE_PAUSE > 0:
            time.sleep(TRADE_PAUSE)
        elif i + 1 < TRADE_RETRY:
            continue
    return match_user_trades(last, order_id=order_id, qty=qty, side=side)


def _avg_from_resp(resp: dict, fallback_qty: float) -> tuple[float, float]:
    """从订单回报拆数量和均价。"""
    qty = _f(resp.get("executedQty")) or fallback_qty
    avg = _f(resp.get("avgPrice"))
    if avg <= 0:
        avg = _f(resp.get("price"))
    if avg <= 0:
        n = 0.0
        q = 0.0
        for f in resp.get("fills") or []:
            if not isinstance(f, dict):
                continue
            pq = _f(f.get("qty") or f.get("quantity"))
            n += pq * _f(f.get("price"))
            q += pq
        if q > 0:
            avg = n / q
            qty = q
    if avg <= 0:
        cum = _f(resp.get("cumQuote"))
        if cum > 0 and qty > 0:
            avg = cum / qty
    return qty, avg


def order_fill_stats(
    resp: dict,
    fallback_qty: float,
    client: BinanceClient | None = None,
    symbol: str = "",
    side: str = "",
) -> tuple[float, float, float, str]:
    """开平当场结算：数量、均价、手续费、订单号。优先成交明细真实手续费。"""
    qty, avg = _avg_from_resp(resp, fallback_qty)
    oid = str(resp.get("orderId") or "")
    side_u = (side or str(resp.get("side") or "")).upper()
    fee = 0.0
    for f in resp.get("fills") or []:
        if isinstance(f, dict):
            fee += _usdt_commission(f)
    if fee <= 0:
        asset = str(resp.get("commissionAsset") or "").upper()
        if resp.get("commission") is not None and asset in {"USDT", "USDC"}:
            fee = abs(_f(resp.get("commission")))
    if client and symbol:
        hit = pull_user_trades(client, symbol, order_id=oid, qty=qty, side=side_u)
        if hit:
            q, a, c, oid2 = agg_user_trades(hit)
            if q > 0:
                qty = q
                if a > 0:
                    avg = a
            if c > 0:
                fee = c
            oid = oid or oid2
        if avg <= 0 and oid:
            getter = getattr(client, "get_order", None)
            if callable(getter):
                try:
                    od = getter(symbol, oid)
                except Exception:
                    od = None
                if isinstance(od, dict):
                    q2, a2 = _avg_from_resp(od, qty)
                    if q2 > 0:
                        qty = q2
                    if a2 > 0:
                        avg = a2
    if fee <= 0:
        fee = estimate_taker_fee(qty, avg)
    return qty, avg, fee, oid


def _sign(side: str) -> int:
    """多 +1 空 -1。"""
    return 1 if side == "long" else -1


class BinanceVenue:
    """唯一 Venue：账户与仓位以交易所为准。"""

    def __init__(self, client: BinanceClient | None = None, network: str | None = None):
        from app.alloc import network_name

        self.network = network_name(network)
        if client is not None:
            self.client = client
            return
        if self.network == "mainnet":
            self.client = BinanceClient(
                base=settings.binance_mainnet_base,
                api_key=settings.binance_mainnet_api_key or settings.binance_api_key,
                api_secret=settings.binance_mainnet_api_secret or settings.binance_api_secret,
            )
        else:
            self.client = BinanceClient(
                base=settings.binance_testnet_base,
                api_key=settings.binance_testnet_api_key or settings.binance_api_key,
                api_secret=settings.binance_testnet_api_secret or settings.binance_api_secret,
            )

    def ping(self) -> None:
        """公开 ping。"""
        self.client.ping()

    def ensure_filters(self) -> None:
        """拉交易规则。"""
        if not self.client._filters:
            self.client.load_filters(list(active_symbols()))

    def snapshot(self, overlays: list[PositionView] | None = None) -> AccountSnapshot:
        """从币安读权益与仓位。overlay 补本地论点。"""
        acc = self.client.account()
        wallet = float(acc.get("availableBalance") or acc.get("totalWalletBalance") or 0)
        unreal = float(acc.get("totalUnrealizedProfit") or 0)
        equity = float(acc.get("totalMarginBalance") or wallet + unreal)
        raw = self.client.position_risk()
        overlay_map = {p.symbol: p for p in (overlays or [])}
        positions: list[PositionView] = []
        for row in raw:
            amt = float(row.get("positionAmt") or 0)
            if abs(amt) < 1e-12:
                continue
            symbol = row["symbol"]
            if symbol not in set(active_symbols()) and abs(amt) < 1e-12:
                continue
            side = "long" if amt > 0 else "short"
            ov = overlay_map.get(symbol)
            mark = float(row.get("markPrice") or 0)
            try:
                liq = float(row.get("liquidationPrice") or 0)
            except (TypeError, ValueError):
                liq = 0.0
            liq = liq if liq > 0 else None
            positions.append(
                PositionView(
                    symbol=symbol,
                    side=side,
                    qty=abs(amt),
                    entry=float(row.get("entryPrice") or 0),
                    leverage=int(float(row.get("leverage") or 1)),
                    margin=float(row.get("isolatedMargin") or row.get("positionInitialMargin") or 0),
                    upnl=float(row.get("unRealizedProfit") or 0),
                    mark=mark,
                    stop_loss=ov.stop_loss if ov else None,
                    take_profit=ov.take_profit if ov else None,
                    thesis=ov.thesis if ov else None,
                    bear_case=ov.bear_case if ov else None,
                    invalidation=ov.invalidation if ov else None,
                    opened_cycle_ago=ov.opened_cycle_ago if ov else 0,
                    liq_price=liq,
                    liq_dist_pct=liq_distance(mark, liq),
                    protect=ov.protect if ov else None,
                )
            )
        return AccountSnapshot(cash=wallet, equity=equity, unrealized=unreal, positions=positions)

    def open(self, order: OpenOrder) -> FillEvent:
        """市价开仓，并挂交易所止盈止损。"""
        self.ensure_filters()
        qty = self.client.quantize_qty(order.symbol, order.qty)
        if qty <= 0 or qty < self.client.min_qty(order.symbol):
            raise BinanceError(f"{order.symbol} 数量过小 qty={qty}")
        self.client.set_isolated(order.symbol)
        self.client.set_leverage(order.symbol, order.leverage)
        side = "BUY" if order.side == "long" else "SELL"
        cid = make_client_order_id("o", order.symbol)
        resp = self.client.new_order(
            symbol=order.symbol,
            side=side,
            type="MARKET",
            quantity=qty,
            newOrderRespType="RESULT",
            newClientOrderId=cid,
        )
        fill_qty, avg, fee, oid = order_fill_stats(resp, qty, self.client, order.symbol, side=side)
        sl_id = ""
        tp_id = ""
        extra: dict = {"client_order_id": cid}
        # 加仓后净仓只留一套止盈止损，先撤旧条件单。
        try:
            self.client.cancel_all(order.symbol)
        except BinanceError:
            pass
        if order.stop_loss:
            try:
                sl_id = self._protect(
                    order.symbol,
                    order.side,
                    "STOP_MARKET",
                    order.stop_loss,
                )
            except Exception as exc:
                extra["sl_error"] = str(exc)
        if order.take_profit:
            try:
                tp_id = self._protect(
                    order.symbol,
                    order.side,
                    "TAKE_PROFIT_MARKET",
                    order.take_profit,
                )
            except Exception as exc:
                extra["tp_error"] = str(exc)
        extra["sl_order_id"] = sl_id
        extra["tp_order_id"] = tp_id
        if order.stop_loss and extra.get("sl_error"):
            try:
                sl_id = self._protect(order.symbol, order.side, "STOP_MARKET", order.stop_loss)
                extra.pop("sl_error", None)
                extra["sl_order_id"] = sl_id
            except Exception as exc:
                extra["sl_error"] = str(exc)
                try:
                    close_ev = self.close(order.symbol, fill_qty, order.side, "sl_abort")
                    extra["aborted"] = True
                    extra["abort_fill"] = close_ev
                except Exception as exc2:
                    extra["naked_close_error"] = str(exc2)
        return FillEvent(
            symbol=order.symbol,
            side=order.side,
            action="open",
            qty=fill_qty,
            price=avg,
            fee=fee,
            reason="model_open",
            order_id=oid or str(resp.get("orderId") or ""),
            extra=extra,
        )

    def _protect(self, symbol: str, pos_side: str, typ: str, price: float) -> str:
        """挂 closePosition 条件单。2025-12 起必须走 Algo，多仓止损是 SELL。"""
        px = self.client.quantize_price(symbol, price)
        close_side = "SELL" if pos_side == "long" else "BUY"
        kind = "s" if typ in {"STOP_MARKET", "STOP"} else "t"
        resp = self.client.new_algo_order(
            symbol=symbol,
            side=close_side,
            type=typ,
            algoType="CONDITIONAL",
            triggerPrice=px,
            closePosition="true",
            workingType="MARK_PRICE",
            clientAlgoId=make_client_order_id(kind, symbol),
        )
        return str(resp.get("algoId") or resp.get("orderId") or "")

    def close(self, symbol: str, qty: float, side: str, reason: str) -> FillEvent:
        """市价减仓全平，并撤掉条件单。"""
        self.ensure_filters()
        q = self.client.quantize_qty(symbol, qty)
        close_side = "SELL" if side == "long" else "BUY"
        cid = make_client_order_id("c", symbol)
        resp = self.client.new_order(
            symbol=symbol,
            side=close_side,
            type="MARKET",
            quantity=q,
            reduceOnly="true",
            newOrderRespType="RESULT",
            newClientOrderId=cid,
        )
        try:
            self.client.cancel_all(symbol)
        except BinanceError:
            pass
        fill_qty, avg, fee, oid = order_fill_stats(resp, q, self.client, symbol, side=close_side)
        return FillEvent(
            symbol=symbol,
            side=side,
            action="close",
            qty=fill_qty,
            price=avg,
            fee=fee,
            reason=reason,
            order_id=oid or str(resp.get("orderId") or ""),
            extra={"client_order_id": cid},
        )

    def update_exits(self, symbol: str, pos_side: str, sl: float | None, tp: float | None) -> dict[str, str]:
        """撤旧条件单再挂新的。"""
        self.client.cancel_all(symbol)
        ids = {"sl_order_id": "", "tp_order_id": ""}
        if sl:
            ids["sl_order_id"] = self._protect(symbol, pos_side, "STOP_MARKET", sl)
        if tp:
            ids["tp_order_id"] = self._protect(symbol, pos_side, "TAKE_PROFIT_MARKET", tp)
        return ids

    def flatten_all(self, snap: AccountSnapshot) -> tuple[list[FillEvent], list[dict]]:
        """紧急全平。单品种失败不挡住其余。"""
        fills: list[FillEvent] = []
        errors: list[dict] = []
        for p in snap.positions:
            try:
                fills.append(self.close(p.symbol, p.qty, p.side, "panic"))
            except Exception as exc:
                errors.append({"symbol": p.symbol, "error": str(exc)[:200]})
        return fills, errors

    def last_exit_fill(self, symbol: str, qty: float | None = None, pos_side: str | None = None) -> FillEvent | None:
        """交易所已平仓时，从成交明细当场取出价格、手续费、订单号。"""
        side = exchange_side("close", pos_side or "")
        try:
            trades = pull_user_trades(
                self.client,
                symbol,
                qty=float(qty or 0),
                side=side if pos_side else "",
            )
        except BinanceError:
            trades = []
        except Exception:
            trades = []
        if not trades:
            try:
                trades = list(self.client.user_trades(symbol, limit=80) or [])
            except Exception:
                trades = []
            trades = match_user_trades(trades, qty=float(qty or 0), side=side if pos_side else "")
        if not trades:
            return None
        q, avg, fee, oid = agg_user_trades(trades)
        use_qty = q or float(qty or 0)
        if fee <= 0:
            fee = estimate_taker_fee(use_qty, avg)
        return FillEvent(
            symbol=symbol,
            side=pos_side or "",
            action="close",
            qty=use_qty,
            price=avg,
            fee=fee,
            reason="reconcile",
            order_id=oid,
        )

    def last_exit_price(self, symbol: str) -> float | None:
        """兼容旧调用：只取平仓价。"""
        ev = self.last_exit_fill(symbol)
        return ev.price if ev and ev.price > 0 else None
