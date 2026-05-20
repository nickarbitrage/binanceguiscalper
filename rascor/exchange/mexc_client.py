"""MEXC Futures (Contract) trading client via web-token auth.

Authenticates using the `u_id` cookie value from a logged-in MEXC web session
(it starts with "WEB..."). Signing scheme reverse-engineered from the MEXC
web app:

    g    = md5(uid + timestamp)[7:]
    sign = md5(timestamp + json_payload + g)

Headers:
    authorization: <uid>          (the WEB... token)
    x-mxc-nonce:   <timestamp ms>
    x-mxc-sign:    <sign hex>

Uses `curl_cffi` so the TLS / JA3 fingerprint matches Chrome — required to get
through MEXC's Cloudflare bot protection.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any

from curl_cffi import requests as curl_requests

BASE_FUTURES_URL = "https://futures.mexc.com/api/v1"
BASE_CONTRACT_URL = "https://contract.mexc.com/api/v1"


# ---- enum-like helpers ---------------------------------------------------

class Side:
    OPEN_LONG = 1
    CLOSE_SHORT = 2
    OPEN_SHORT = 3
    CLOSE_LONG = 4


class OpenType:
    ISOLATED = 1
    CROSS = 2


class OrderType:
    LIMIT = 1
    POST_ONLY = 2
    IOC = 3
    FOK = 4
    MARKET = 5
    CONVERT_TO_CURRENT = 6


@dataclass
class ContractDetail:
    symbol: str
    contract_size: float       # how many UNI in 1 contract
    price_unit: float          # price tick size
    vol_unit: float            # min volume increment
    min_vol: float
    max_vol: float
    vol_scale: int
    max_leverage: int
    maker_fee_rate: float = 0.0  # decimal, 0.0001 = 0.01%
    taker_fee_rate: float = 0.0  # decimal
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class AccountAsset:
    currency: str
    available: float        # availableBalance — free margin
    cash: float             # cashBalance — wallet balance
    equity: float           # equity = cash + unrealized
    position_margin: float
    frozen: float
    unrealized: float
    raw: dict[str, Any]


@dataclass
class Position:
    symbol: str
    position_id: int
    position_type: int   # 1=long, 2=short
    open_type: int       # 1=isolated, 2=cross
    hold_vol: float
    open_avg_price: float
    leverage: int
    raw: dict[str, Any]


# ---- error types ---------------------------------------------------------

class MexcError(Exception):
    pass


class MexcAuthError(MexcError):
    pass


# ---- client --------------------------------------------------------------

class MexcWebClient:
    """Thin async wrapper around the reverse-engineered MEXC web API.

    All HTTP calls run in an executor so they don't block the asyncio event loop.
    """

    def __init__(
        self,
        uid: str,
        proxy: str | None = None,
        impersonate: str = "chrome120",
        timeout: float = 10.0,
    ) -> None:
        self._uid = uid
        # curl_cffi accepts http://, https://, socks5://, socks5h:// proxy URLs.
        self._proxy = proxy
        self._impersonate = impersonate
        self._timeout = timeout

    # ---- auth helpers ----------------------------------------------------

    @staticmethod
    def _md5(value: str) -> str:
        return hashlib.md5(value.encode("utf-8")).hexdigest()

    def _sign(self, payload: Any) -> tuple[str, str]:
        ts = str(int(time.time() * 1000))
        g = self._md5(self._uid + ts)[7:]
        body = json.dumps(payload, separators=(",", ":"))
        sig = self._md5(ts + body + g)
        return ts, sig

    def _headers(self, payload: Any) -> dict[str, str]:
        ts, sig = self._sign(payload)
        return {
            "accept": "*/*",
            "accept-language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "authorization": self._uid,
            "content-type": "application/json",
            "x-mxc-nonce": ts,
            "x-mxc-sign": sig,
            "user-agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
            "origin": "https://www.mexc.com",
            "referer": "https://www.mexc.com/",
        }

    # ---- HTTP plumbing ---------------------------------------------------

    def _proxies(self) -> dict[str, str] | None:
        if not self._proxy:
            return None
        return {"http": self._proxy, "https": self._proxy}

    def _do_request_sync(
        self,
        method: str,
        url: str,
        *,
        params: dict | None = None,
        payload: Any = None,
        signed: bool = False,
    ) -> dict[str, Any]:
        sign_payload = payload if payload is not None else {}
        headers = self._headers(sign_payload) if signed else None
        body = payload if method.upper() == "POST" else None

        try:
            resp = curl_requests.request(
                method,
                url,
                params=params,
                json=body,
                headers=headers,
                proxies=self._proxies(),
                timeout=self._timeout,
                impersonate=self._impersonate,
            )
        except Exception as e:
            raise MexcError(f"network error: {e!r}") from e

        try:
            data = resp.json()
        except Exception as e:
            raise MexcError(f"non-JSON response ({resp.status_code}): {resp.text[:200]}") from e

        if resp.status_code == 401 or (isinstance(data, dict) and data.get("code") in (401, 602, 700)):
            raise MexcAuthError(f"auth failed: {data}")

        if isinstance(data, dict) and data.get("code") not in (0, 200, None):
            raise MexcError(f"MEXC error: {data}")

        return data

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict | None = None,
        payload: Any = None,
        signed: bool = False,
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None,
            lambda: self._do_request_sync(method, url, params=params, payload=payload, signed=signed),
        )

    # ---- public market data (no auth) -----------------------------------

    async def ping(self) -> float:
        """Hit the public contract/ping endpoint and return round-trip ms."""
        url = f"{BASE_CONTRACT_URL}/contract/ping"
        t0 = time.monotonic()
        try:
            await self._request("GET", url)
        except MexcError:
            raise
        return (time.monotonic() - t0) * 1000.0

    async def contract_detail(self, symbol: str) -> ContractDetail:
        url = f"{BASE_CONTRACT_URL}/contract/detail"
        resp = await self._request("GET", url, params={"symbol": symbol})
        d = (resp or {}).get("data") or {}
        if not d:
            raise MexcError(f"contract_detail empty: {resp}")
        return ContractDetail(
            symbol=d.get("symbol", symbol),
            contract_size=float(d.get("contractSize") or 1),
            price_unit=float(d.get("priceUnit") or 0.0001),
            vol_unit=float(d.get("volUnit") or 1),
            min_vol=float(d.get("minVol") or 1),
            max_vol=float(d.get("maxVol") or 1_000_000),
            vol_scale=int(d.get("volScale") or 0),
            max_leverage=int(d.get("maxLeverage") or 20),
            maker_fee_rate=float(d.get("makerFeeRate") or 0.0),
            taker_fee_rate=float(d.get("takerFeeRate") or 0.0),
            raw=d,
        )

    # ---- private --------------------------------------------------------

    async def account_asset(self, currency: str = "USDT") -> AccountAsset:
        """Fetch a single futures-account asset (USDT by default).

        Endpoint: GET /api/v1/private/account/asset/{currency}
        """
        url = f"{BASE_CONTRACT_URL}/private/account/asset/{currency}"
        resp = await self._request("GET", url, signed=True)
        d = (resp or {}).get("data") or {}
        if not d:
            raise MexcError(f"account_asset empty: {resp}")
        return AccountAsset(
            currency=d.get("currency", currency),
            available=float(d.get("availableBalance") or 0),
            cash=float(d.get("cashBalance") or 0),
            equity=float(d.get("equity") or 0),
            position_margin=float(d.get("positionMargin") or 0),
            frozen=float(d.get("frozenBalance") or 0),
            unrealized=float(d.get("unrealized") or 0),
            raw=d,
        )

    async def open_positions(self, symbol: str | None = None) -> list[Position]:
        url = f"{BASE_CONTRACT_URL}/private/position/open_positions"
        params = {"symbol": symbol} if symbol else None
        resp = await self._request("GET", url, params=params, signed=True)
        items = (resp or {}).get("data") or []
        out: list[Position] = []
        for it in items:
            try:
                out.append(
                    Position(
                        symbol=it.get("symbol", ""),
                        position_id=int(it.get("positionId") or 0),
                        position_type=int(it.get("positionType") or 0),
                        open_type=int(it.get("openType") or 0),
                        hold_vol=float(it.get("holdVol") or 0),
                        open_avg_price=float(it.get("openAvgPrice") or 0),
                        leverage=int(it.get("leverage") or 0),
                        raw=it,
                    )
                )
            except Exception:
                continue
        return out

    async def submit_order(
        self,
        *,
        symbol: str,
        side: int,
        vol: float,
        price: float | None,
        leverage: int,
        order_type: int = OrderType.IOC,
        open_type: int = OpenType.ISOLATED,
        position_id: int | None = None,
    ) -> dict[str, Any]:
        """Place a single order on contract.mexc.com /private/order/submit.

        For IOC-LIMIT and LIMIT orders, `price` is required.
        For MARKET (type=5), set price to "0".
        """
        payload: dict[str, Any] = {
            "symbol": symbol,
            "side": int(side),
            "openType": int(open_type),
            "type": int(order_type),
            "vol": vol,
            "leverage": int(leverage),
            "price": "0" if order_type == OrderType.MARKET else (price if price is not None else 0),
            "priceProtect": "0",
            "positionMode": 1,  # 1 = one-way
        }
        if position_id is not None:
            payload["positionId"] = int(position_id)
        url = f"{BASE_CONTRACT_URL}/private/order/submit"
        return await self._request("POST", url, payload=payload, signed=True)

    async def cancel_order(self, order_id: int | str) -> dict[str, Any]:
        """Cancel a single order by ID.

        Endpoint: POST /api/v1/private/order/cancel
        Body: a JSON array of order IDs, e.g. [804574016181529664]
        """
        try:
            oid = int(order_id)
        except (TypeError, ValueError) as e:
            raise MexcError(f"bad order_id for cancel: {order_id!r}") from e
        url = f"{BASE_CONTRACT_URL}/private/order/cancel"
        return await self._request("POST", url, payload=[oid], signed=True)

    async def cancel_orders(self, order_ids: list[int]) -> dict[str, Any]:
        """Cancel multiple orders in one request.

        Endpoint: POST /api/v1/private/order/cancel
        Body: JSON array of order IDs.
        """
        if not order_ids:
            return {"success": True, "data": []}
        url = f"{BASE_CONTRACT_URL}/private/order/cancel"
        return await self._request(
            "POST", url, payload=[int(x) for x in order_ids], signed=True
        )

    async def open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        """List currently open / partially-filled orders.

        Endpoint: GET /api/v1/private/order/list/open_orders[/{symbol}]
        Returns the raw list of order dicts (`orderId`, `state`, `vol`,
        `dealVol`, ...) — caller decides what to do with them.
        """
        suffix = f"/{symbol}" if symbol else ""
        url = f"{BASE_CONTRACT_URL}/private/order/list/open_orders{suffix}"
        resp = await self._request("GET", url, signed=True)
        items = (resp or {}).get("data") or []
        return list(items)

    async def close_position(
        self,
        *,
        symbol: str,
        side: int,            # CLOSE_LONG (4) or CLOSE_SHORT (2)
        vol: float,
        position_id: int,
        leverage: int,
        open_type: int = OpenType.ISOLATED,
        order_type: int = OrderType.IOC,
        price: float | None = None,
    ) -> dict[str, Any]:
        return await self.submit_order(
            symbol=symbol,
            side=side,
            vol=vol,
            price=price if order_type != OrderType.MARKET else None,
            leverage=leverage,
            order_type=order_type,
            open_type=open_type,
            position_id=position_id,
        )

    async def change_leverage(
        self, *, symbol: str, leverage: int, open_type: int = OpenType.ISOLATED, position_type: int = 1
    ) -> dict[str, Any]:
        url = f"{BASE_CONTRACT_URL}/private/position/change_leverage"
        payload = {
            "symbol": symbol,
            "leverage": int(leverage),
            "openType": int(open_type),
            "positionType": int(position_type),
        }
        return await self._request("POST", url, payload=payload, signed=True)
