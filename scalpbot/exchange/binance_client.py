"""Binance Futures REST client — HMAC-SHA256 signed requests."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import time
from dataclasses import dataclass, field
from typing import Any

import aiohttp
from urllib.parse import urlencode

BASE_URL = "https://fapi.binance.com"
TESTNET_BASE_URL = "https://testnet.binancefuture.com"


class Side:
    BUY = "BUY"
    SELL = "SELL"


class OrderType:
    LIMIT = "LIMIT"
    MARKET = "MARKET"
    STOP = "STOP"
    TAKE_PROFIT = "TAKE_PROFIT"
    STOP_MARKET = "STOP_MARKET"
    TAKE_PROFIT_MARKET = "TAKE_PROFIT_MARKET"
    TRAILING_STOP_MARKET = "TRAILING_STOP_MARKET"


class OrderStatus:
    NEW = "NEW"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    EXPIRED = "EXPIRED"


class TimeInForce:
    IOC = "IOC"
    FOK = "FOK"
    GTC = "GTC"
    POST_ONLY = "GTX"


@dataclass
class ContractDetail:
    symbol: str
    price_unit: float
    quantity_unit: float
    min_qty: float
    max_qty: float
    tick_size: float
    step_size: float
    max_leverage: int
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class AccountBalance:
    asset: str
    wallet_balance: float
    cross_wallet_balance: float
    margin_balance: float
    available_balance: float
    unrealized_profit: float
    raw: dict[str, Any]


@dataclass
class PositionInfo:
    symbol: str
    position_side: str  # LONG / SHORT / BOTH
    entry_price: float
    leverage: int
    mark_price: float
    position_amt: float
    unrealized_profit: float
    isolated: bool
    raw: dict[str, Any]


class BinanceError(Exception):
    pass


class BinanceClient:
    def __init__(
        self,
        api_key: str = "",
        api_secret: str = "",
        testnet: bool = False,
        proxy_url: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._api_key = api_key
        self._api_secret = api_secret
        self._base = TESTNET_BASE_URL if testnet else BASE_URL
        self._proxy = proxy_url
        self._timeout = timeout
        self._recv_window = 5000
        self._session: aiohttp.ClientSession | None = None

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self._timeout)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    def _sign(self, params: dict[str, Any]) -> dict[str, Any]:
        query = urlencode(params)
        signature = hmac.new(
            self._api_secret.encode("utf-8"),
            query.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        params["signature"] = signature
        return params

    def _headers(self, signed: bool = False) -> dict[str, str]:
        h = {"Content-Type": "application/x-www-form-urlencoded"}
        if signed:
            h["X-MBX-APIKEY"] = self._api_key
        return h

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        signed: bool = False,
    ) -> Any:
        session = await self._ensure_session()
        url = f"{self._base}{path}"
        if signed:
            params = params or {}
            params["timestamp"] = int(time.time() * 1000)
            params["recvWindow"] = self._recv_window
            params = self._sign(params)
        try:
            async with session.request(
                method,
                url,
                params=params,
                headers=self._headers(signed=signed),
                proxy=self._proxy if self._proxy else None,
            ) as resp:
                data = await resp.json()
        except asyncio.TimeoutError as e:
            raise BinanceError(f"timeout: {e!r}") from e
        except aiohttp.ClientError as e:
            raise BinanceError(f"network: {e!r}") from e

        if resp.status != 200 and isinstance(data, dict) and "code" in data:
            raise BinanceError(f"BINANCE error {data.get('code')}: {data.get('msg', '')}")
        if resp.status != 200:
            raise BinanceError(f"HTTP {resp.status}: {data}")
        return data

    # ---- Public endpoints ----

    async def ping(self) -> float:
        t0 = time.monotonic()
        await self._request("GET", "/fapi/v1/ping")
        return (time.monotonic() - t0) * 1000.0

    async def exchange_info(self, symbol: str | None = None) -> dict:
        params = {}
        if symbol:
            params["symbol"] = symbol
        return await self._request("GET", "/fapi/v1/exchangeInfo", params=params)

    async def contract_detail(self, symbol: str) -> ContractDetail:
        info = await self.exchange_info(symbol)
        symbols = info.get("symbols", [])
        if not symbols:
            raise BinanceError(f"symbol {symbol} not found in exchangeInfo")
        s = symbols[0]
        filters = {f["filterType"]: f for f in s.get("filters", [])}
        price_filter = filters.get("PRICE_FILTER", {})
        lot_filter = filters.get("LOT_SIZE", {})
        min_notional = filters.get("MIN_NOTIONAL", {})
        return ContractDetail(
            symbol=s["symbol"],
            price_unit=float(price_filter.get("tickSize", "0.0001")),
            quantity_unit=float(lot_filter.get("stepSize", "0.001")),
            min_qty=float(lot_filter.get("minQty", "0")),
            max_qty=float(lot_filter.get("maxQty", "1000000")),
            tick_size=float(price_filter.get("tickSize", "0.0001")),
            step_size=float(lot_filter.get("stepSize", "0.001")),
            max_leverage=int(s.get("maxLeverage", 20)),
            raw=s,
        )

    async def recent_trades(self, symbol: str, limit: int = 500) -> list[dict]:
        params = {"symbol": symbol, "limit": limit}
        return await self._request("GET", "/fapi/v1/trades", params=params)

    async def klines(
        self, symbol: str, interval: str = "5m", limit: int = 100
    ) -> list[list]:
        params = {"symbol": symbol, "interval": interval, "limit": limit}
        return await self._request("GET", "/fapi/v1/klines", params=params)

    async def mark_price(self, symbol: str) -> dict:
        return await self._request("GET", "/fapi/v1/premiumIndex", params={"symbol": symbol})

    # ---- Signed endpoints ----

    async def account_info(self) -> dict:
        return await self._request("GET", "/fapi/v2/account", signed=True)

    async def get_balance(self, asset: str = "USDT") -> AccountBalance:
        info = await self.account_info()
        for bal in info.get("assets", []):
            if bal.get("asset", "").upper() == asset.upper():
                return AccountBalance(
                    asset=bal["asset"],
                    wallet_balance=float(bal.get("walletBalance", 0)),
                    cross_wallet_balance=float(bal.get("crossWalletBalance", 0)),
                    margin_balance=float(bal.get("marginBalance", 0)),
                    available_balance=float(bal.get("availableBalance", 0)),
                    unrealized_profit=float(bal.get("unrealizedProfit", 0)),
                    raw=bal,
                )
        return AccountBalance(
            asset=asset, wallet_balance=0, cross_wallet_balance=0,
            margin_balance=0, available_balance=0, unrealized_profit=0, raw={},
        )

    async def get_positions(self, symbol: str | None = None) -> list[PositionInfo]:
        info = await self.account_info()
        out = []
        for pos in info.get("positions", []):
            if symbol and pos.get("symbol") != symbol:
                continue
            amt = float(pos.get("positionAmt", 0))
            if abs(amt) < 1e-12:
                continue
            out.append(PositionInfo(
                symbol=pos.get("symbol", ""),
                position_side=pos.get("positionSide", "BOTH"),
                entry_price=float(pos.get("entryPrice", 0)),
                leverage=int(pos.get("leverage", 20)),
                mark_price=float(pos.get("markPrice", 0)),
                position_amt=float(amt),
                unrealized_profit=float(pos.get("unrealizedProfit", 0)),
                isolated=pos.get("isolated", False),
                raw=pos,
            ))
        return out

    async def set_leverage(self, symbol: str, leverage: int) -> dict:
        params = {"symbol": symbol, "leverage": leverage}
        return await self._request("POST", "/fapi/v1/leverage", params=params, signed=True)

    async def set_margin_type(self, symbol: str, margin_type: str = "ISOLATED") -> dict:
        params = {"symbol": symbol, "marginType": margin_type}
        return await self._request("POST", "/fapi/v1/marginType", params=params, signed=True)

    async def place_order(
        self,
        *,
        symbol: str,
        side: str,
        order_type: str = "LIMIT",
        quantity: float,
        price: float | None = None,
        time_in_force: str | None = None,
        reduce_only: bool = False,
        position_side: str = "LONG",
    ) -> dict:
        params: dict[str, Any] = {
            "symbol": symbol,
            "side": side,
            "type": order_type,
            "quantity": quantity,
            "positionSide": position_side,
        }
        if price is not None:
            params["price"] = price
        if time_in_force:
            params["timeInForce"] = time_in_force
        if reduce_only:
            params["reduceOnly"] = "true"
        return await self._request("POST", "/fapi/v1/order", params=params, signed=True)

    async def place_market_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: float,
        reduce_only: bool = False,
        position_side: str = "LONG",
    ) -> dict:
        params: dict[str, Any] = {
            "symbol": symbol,
            "side": side,
            "type": "MARKET",
            "quantity": quantity,
            "positionSide": position_side,
        }
        if reduce_only:
            params["reduceOnly"] = "true"
        return await self._request("POST", "/fapi/v1/order", params=params, signed=True)

    async def place_ioc_limit_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: float,
        price: float,
        reduce_only: bool = False,
        position_side: str = "LONG",
    ) -> dict:
        params: dict[str, Any] = {
            "symbol": symbol,
            "side": side,
            "type": "LIMIT",
            "timeInForce": "IOC",
            "quantity": quantity,
            "price": price,
            "positionSide": position_side,
        }
        if reduce_only:
            params["reduceOnly"] = "true"
        return await self._request("POST", "/fapi/v1/order", params=params, signed=True)

    async def cancel_order(self, symbol: str, order_id: int | str) -> dict:
        params = {"symbol": symbol, "orderId": order_id}
        return await self._request("DELETE", "/fapi/v1/order", params=params, signed=True)

    async def cancel_all_orders(self, symbol: str) -> dict:
        params = {"symbol": symbol}
        return await self._request("DELETE", "/fapi/v1/allOpenOrders", params=params, signed=True)

    async def get_open_orders(self, symbol: str | None = None) -> list[dict]:
        params: dict[str, Any] = {}
        if symbol:
            params["symbol"] = symbol
        return await self._request("GET", "/fapi/v1/openOrders", params=params, signed=True)

    async def close_session(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def get_listen_key(self) -> str:
        data = await self._request("POST", "/fapi/v1/listenKey", signed=True)
        return data.get("listenKey", "")

    async def keepalive_listen_key(self, listen_key: str) -> None:
        await self._request("PUT", "/fapi/v1/listenKey", params={"listenKey": listen_key}, signed=True)
