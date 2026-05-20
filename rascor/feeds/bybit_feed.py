"""Bybit V5 public top-of-book feed via ``orderbook.1.<SYMBOL>``.

Subscribes to the level-1 orderbook stream which pushes a snapshot every time
the top of book changes (push frequency 10ms).

Docs: https://bybit-exchange.github.io/docs/v5/websocket/public/orderbook
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable

import aiohttp

from rascor.exchange.symbols import bybit_price_scale, mexc_to_bybit_symbol
from rascor.utils.logger import Logger
from rascor.utils.proxy import open_aiohttp_session

BYBIT_WS_LINEAR = "wss://stream.bybit.com/v5/public/linear"


class BybitOrderbookFeed:
    """Subscribes to ``orderbook.1.<symbol>`` and pushes (best_bid, best_ask, ts)."""

    def __init__(
        self,
        symbol: str,
        logger: Logger,
        on_book: Callable[[float, float, int], None],
        proxy_url: str | None = None,
    ) -> None:
        # Bybit symbol format: BTCUSDT for USDT-perps, BTCPERP for USDC-perps.
        # Use the registry populated by fetch_bybit_symbols(); fall back to
        # the simple strip-underscore rule.
        self._mexc_symbol = symbol
        self._logger = logger
        self._on_book = on_book
        self._proxy_url = proxy_url
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._resolve_symbol()

    def _resolve_symbol(self) -> None:
        """(Re-)read the Bybit native symbol and price scale from the
        symbol registry.  Called once at construction and again at the
        start of every ``_run`` iteration so a freshly-fetched symbol
        map is picked up automatically."""
        self._symbol = mexc_to_bybit_symbol(self._mexc_symbol)
        # ``1000PEPE`` / ``1000SHIB`` etc. — Bybit scales the price by N
        # because 1 contract = N coins.  Divide back so the engine compares
        # like-for-like with MEXC's per-coin price.
        self._price_scale = bybit_price_scale(self._mexc_symbol) or 1.0

    @property
    def topic(self) -> str:
        return f"orderbook.1.{self._symbol}"

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="bybit_feed")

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
                self._logger.log(f"Bybit: connecting {BYBIT_WS_LINEAR} -> {self.topic}")
                async with session.ws_connect(
                    BYBIT_WS_LINEAR,
                    heartbeat=20,
                    proxy=http_proxy,
                    autoclose=False,
                    max_msg_size=4 * 1024 * 1024,
                ) as ws:
                    await ws.send_json({"op": "subscribe", "args": [self.topic]})
                    scale_desc = (
                        f", price/{int(self._price_scale)}"
                        if self._price_scale != 1.0
                        else ""
                    )
                    self._logger.log(f"Bybit: subscribed {self.topic}{scale_desc}")
                    backoff = 1.0
                    pinger = asyncio.create_task(self._pinger(ws))
                    try:
                        async for msg in ws:
                            if self._stop.is_set():
                                break
                            if msg.type != aiohttp.WSMsgType.TEXT:
                                continue
                            try:
                                payload = json.loads(msg.data)
                            except Exception:
                                continue
                            if payload.get("op") in ("subscribe", "pong"):
                                continue
                            topic = payload.get("topic") or ""
                            if not topic.startswith("orderbook.1."):
                                continue
                            data = payload.get("data") or {}
                            bids = data.get("b") or []
                            asks = data.get("a") or []
                            if not bids or not asks:
                                continue
                            try:
                                best_bid = float(bids[0][0]) / self._price_scale
                                best_ask = float(asks[0][0]) / self._price_scale
                            except (TypeError, ValueError, IndexError, ZeroDivisionError):
                                continue
                            ts = int(payload.get("ts") or 0)
                            try:
                                self._on_book(best_bid, best_ask, ts)
                            except Exception:
                                continue
                    finally:
                        pinger.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await pinger
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._logger.log(f"Bybit: WS error {e!r}, reconnect in {backoff:.1f}s")
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                backoff = min(backoff * 1.7, 30.0)
            finally:
                await session.close()

    async def _pinger(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        try:
            while True:
                await asyncio.sleep(20)
                await ws.send_json({"op": "ping"})
        except asyncio.CancelledError:
            return
        except Exception:
            return
