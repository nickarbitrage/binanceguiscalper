"""Binance Futures bookTicker websocket feed."""
from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable

import aiohttp

from scalpbot.utils.logger import Logger
from scalpbot.utils.proxy import open_aiohttp_session


class BinanceBookTickerFeed:
    def __init__(
        self,
        symbol: str,
        logger: Logger,
        on_book: Callable[[float, float, int], None],
        proxy_url: str | None = None,
        base_url: str = "fstream.binance.com",
    ) -> None:
        self._symbol = symbol.lower()
        self._logger = logger
        self._on_book = on_book
        self._proxy_url = proxy_url
        self._base_url = base_url
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    @property
    def stream_name(self) -> str:
        return f"{self._symbol}@bookTicker"

    @property
    def stream_url(self) -> str:
        return f"wss://{self._base_url}/ws/{self.stream_name}"

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="bookticker_feed")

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
            session, http_proxy = await open_aiohttp_session(self._proxy_url)
            try:
                self._logger.log(f"bookTicker: connecting {self.stream_url}")
                async with session.ws_connect(
                    self.stream_url,
                    heartbeat=20,
                    proxy=http_proxy,
                    autoclose=False,
                    max_msg_size=4 * 1024 * 1024,
                ) as ws:
                    self._logger.log(f"bookTicker: connected ({self.stream_name})")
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
                            self._on_book(float(b), float(a), int(ts))
                        except Exception:
                            continue
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._logger.log(f"bookTicker: error {e!r}, reconnect in {backoff:.1f}s")
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                backoff = min(backoff * 1.7, 30.0)
            finally:
                await session.close()
