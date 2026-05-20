"""REST polling fallback for trades and klines when websocket is blocked.

Uses a dedicated aiohttp session with connection limiting to avoid
Windows timer exhaustion (QEventDispatcherWin32::registerTimer)."""
from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable

import aiohttp

from scalpbot.feeds.binance_kline import Kline
from scalpbot.feeds.binance_trades import AggTrade
from scalpbot.utils.logger import Logger


class RestTradeKlineFallback:
    """Polls /fapi/v1/trades and /fapi/v1/klines as a fallback when websocket streams yield no data.

    Trades are polled every 1s, klines every 5s.
    Uses a dedicated aiohttp session with connection limiting.
    Duplicate trades are skipped by tracking seen trade IDs.
    """

    def __init__(
        self,
        symbol: str,
        logger: Logger,
        api_base_url: str = "https://fapi.binance.com",
        proxy_url: str | None = None,
        on_trade: Callable[[AggTrade], None] | None = None,
        on_kline: Callable[[Kline], None] | None = None,
    ) -> None:
        self._symbol = symbol.upper()
        self._logger = logger
        self._base_url = api_base_url
        self._on_trade = on_trade
        self._on_kline = on_kline
        self._trade_task: asyncio.Task | None = None
        self._kline_task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._seen_trade_ids: set[int] = set()
        self._delivered_trade = False
        self._delivered_kline = False
        connector = aiohttp.TCPConnector(limit=1, force_close=True)
        timeout = aiohttp.ClientTimeout(total=10)
        self._session = aiohttp.ClientSession(
            connector=connector,
            timeout=timeout,
        )

    @property
    def has_trades(self) -> bool:
        return self._delivered_trade

    @property
    def has_klines(self) -> bool:
        return self._delivered_kline

    def start(self, delay: float = 0.0) -> None:
        self._stop.clear()
        if delay > 0:
            asyncio.create_task(self._start_after_delay(delay))
        else:
            self._trade_task = asyncio.create_task(self._poll_trades(), name="rest_trades")
            self._kline_task = asyncio.create_task(self._poll_klines(), name="rest_klines")

    async def _start_after_delay(self, delay: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
        if not self._stop.is_set():
            self._logger.log(
                f"REST fallback: starting (no trade/kline data from websocket in {delay:.0f}s)"
            )
            self._trade_task = asyncio.create_task(self._poll_trades(), name="rest_trades")
            self._kline_task = asyncio.create_task(self._poll_klines(), name="rest_klines")

    async def stop(self) -> None:
        self._stop.set()
        for t in (self._trade_task, self._kline_task):
            if t:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t
        self._trade_task = None
        self._kline_task = None
        if self._session and not self._session.closed:
            await self._session.close()

    async def _request(self, path: str, params: dict) -> list | dict:
        url = f"{self._base_url}{path}"
        async with self._session.get(url, params=params) as resp:
            return await resp.json()

    async def _poll_trades(self) -> None:
        try:
            while not self._stop.is_set():
                try:
                    raw = await self._request(
                        "/fapi/v1/trades",
                        {"symbol": self._symbol, "limit": 500},
                    )
                    if isinstance(raw, list):
                        for t in raw:
                            tid = t.get("id", 0)
                            if tid in self._seen_trade_ids:
                                continue
                            self._seen_trade_ids.add(tid)
                            trade = AggTrade(
                                event_time=t.get("time", 0),
                                trade_id=tid,
                                price=float(t.get("price", 0)),
                                quantity=float(t.get("qty", 0)),
                                is_buyer_maker=t.get("isBuyerMaker", True),
                                timestamp=t.get("time", 0),
                            )
                            if self._on_trade:
                                self._on_trade(trade)
                            if not self._delivered_trade:
                                self._delivered_trade = True
                                self._logger.log(
                                    f"REST trade: first trade delivered id={tid}"
                                )
                except Exception as exc:
                    self._logger.log(f"REST trades poll error: {exc}")
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            pass

    async def _poll_klines(self) -> None:
        try:
            while not self._stop.is_set():
                try:
                    raw = await self._request(
                        "/fapi/v1/klines",
                        {"symbol": self._symbol, "interval": "5m", "limit": 2},
                    )
                    if isinstance(raw, list) and raw:
                        row = raw[-1]
                        kline = Kline(
                            symbol=self._symbol,
                            interval="5m",
                            open_time=int(row[0]),
                            close_time=int(row[6]),
                            open=float(row[1]),
                            high=float(row[2]),
                            low=float(row[3]),
                            close=float(row[4]),
                            volume=float(row[5]),
                            is_final=row[6] <= time.time() * 1000,
                        )
                        if self._on_kline:
                            self._on_kline(kline)
                        if not self._delivered_kline:
                            self._delivered_kline = True
                            self._logger.log(
                                f"REST kline: first kline delivered h={kline.high}"
                            )
                except Exception as exc:
                    self._logger.log(f"REST klines poll error: {exc}")
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            pass
