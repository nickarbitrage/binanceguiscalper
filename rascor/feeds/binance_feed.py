"""Binance USD-M futures top-of-book feed via @bookTicker websocket.

Pushes any update to best bid/ask price or quantity in real time.
Docs: https://developers.binance.com/docs/derivatives/usds-margined-futures/websocket-market-streams/Individual-Symbol-Book-Ticker-Streams
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable

import aiohttp

from rascor.exchange.symbols import binance_price_scale, mexc_to_binance_symbol
from rascor.utils.logger import Logger
from rascor.utils.proxy import open_aiohttp_session

# fstream.binance.com is the working USD-M futures host.
BINANCE_WS_BASE = "wss://fstream.binance.com/ws"


class BinanceBookTickerFeed:
    """Subscribes to ``<symbol>@bookTicker`` for one symbol and pushes top-of-book updates."""

    def __init__(
        self,
        symbol: str,
        logger: Logger,
        on_book: Callable[[float, float, int], None],
        proxy_url: str | None = None,
    ) -> None:
        # Binance stream names are lowercase concatenated symbol e.g. "uniusdt"
        # (USDT perps) or "btcusdc" (USDC perps).  Use the registry populated
        # by fetch_binance_symbols() to get the exact native symbol.
        self._mexc_symbol = symbol
        self._logger = logger
        self._on_book = on_book
        self._proxy_url = proxy_url
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._resolve_symbol()

    def _resolve_symbol(self) -> None:
        """(Re-)read the Binance native symbol and price scale from the
        symbol registry.  Called once at construction and again at the
        start of every ``_run`` iteration so picking up a freshly-fetched
        symbol map works without recreating the feed object."""
        self._symbol = mexc_to_binance_symbol(self._mexc_symbol).replace("-", "").lower()
        # ``1000PEPE`` / ``1000SHIB`` etc. — Binance scales the price by N
        # because 1 contract = N coins.  Divide back so the engine compares
        # like-for-like with MEXC's per-coin price.
        self._price_scale = binance_price_scale(self._mexc_symbol) or 1.0

    @property
    def stream_url(self) -> str:
        return f"{BINANCE_WS_BASE}/{self._symbol}@bookTicker"

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="binance_feed")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            # Re-resolve symbol / scale each time we (re)connect so that a
            # symbol-list refresh that happened after the feed was created
            # is picked up automatically.
            self._resolve_symbol()
            session, http_proxy = await open_aiohttp_session(self._proxy_url)
            try:
                self._logger.log(f"Binance: connecting {self.stream_url}")
                async with session.ws_connect(
                    self.stream_url,
                    heartbeat=20,
                    proxy=http_proxy,
                    autoclose=False,
                    max_msg_size=4 * 1024 * 1024,
                ) as ws:
                    scale_desc = (
                        f", price/{int(self._price_scale)}"
                        if self._price_scale != 1.0
                        else ""
                    )
                    self._logger.log(
                        f"Binance: connected ({self._symbol}@bookTicker{scale_desc})"
                    )
                    backoff = 1.0
                    async for msg in ws:
                        if self._stop.is_set():
                            break
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            continue
                        try:
                            payload = json.loads(msg.data)
                        except Exception:
                            continue
                        b = payload.get("b")
                        a = payload.get("a")
                        ts = payload.get("T") or payload.get("E") or 0
                        if b is None or a is None:
                            continue
                        try:
                            bid = float(b) / self._price_scale
                            ask = float(a) / self._price_scale
                            self._on_book(bid, ask, int(ts))
                        except Exception:
                            continue
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._logger.log(f"Binance: WS error {e!r}, reconnect in {backoff:.1f}s")
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                backoff = min(backoff * 1.7, 30.0)
            finally:
                await session.close()
