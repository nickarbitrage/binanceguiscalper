"""MEXC contract top-of-book feed via wss://contract.mexc.com/edge.

Subscribes to ``sub.depth.full`` to get the *true* top of book (the
incremental ``sub.depth`` stream produced fake signals — see the v1.0.10
log line).

Docs: https://www.mexc.com/api-docs/futures/websocket-api
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable

import aiohttp

from rascor.utils.logger import Logger
from rascor.utils.proxy import open_aiohttp_session

MEXC_WS_URL = "wss://contract.mexc.com/edge"


class MexcDepthFullFeed:
    """Subscribes to ``sub.depth.full`` for one symbol; pushes (bid, ask, ts)."""

    def __init__(
        self,
        symbol: str,
        logger: Logger,
        on_book: Callable[[float, float, int], None],
        depth_limit: int = 5,
        proxy_url: str | None = None,
    ) -> None:
        self._symbol = symbol  # e.g. "UNI_USDT"
        self._logger = logger
        self._on_book = on_book
        self._depth_limit = depth_limit
        self._proxy_url = proxy_url
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="mexc_feed")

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
                self._logger.log(f"MEXC: connecting {MEXC_WS_URL}")
                async with session.ws_connect(
                    MEXC_WS_URL,
                    heartbeat=None,  # MEXC requires manual ping
                    proxy=http_proxy,
                    autoclose=False,
                    max_msg_size=4 * 1024 * 1024,
                ) as ws:
                    await ws.send_json(
                        {
                            "method": "sub.depth.full",
                            "param": {"symbol": self._symbol, "limit": self._depth_limit},
                        }
                    )
                    self._logger.log(f"MEXC: subscribed sub.depth.full {self._symbol}")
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
                            if payload.get("channel") == "pong":
                                continue
                            if payload.get("channel") != "push.depth.full":
                                continue
                            data = payload.get("data") or {}
                            asks = data.get("asks") or []
                            bids = data.get("bids") or []
                            if not asks or not bids:
                                continue
                            try:
                                best_ask = float(asks[0][0])
                                best_bid = float(bids[0][0])
                            except (TypeError, ValueError, IndexError):
                                continue
                            ts = int(payload.get("ts") or data.get("timestamp") or 0)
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
                self._logger.log(f"MEXC: WS error {e!r}, reconnect in {backoff:.1f}s")
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                backoff = min(backoff * 1.7, 30.0)
            finally:
                await session.close()

    async def _pinger(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        try:
            while True:
                await asyncio.sleep(15)
                await ws.send_json({"method": "ping"})
        except asyncio.CancelledError:
            return
        except Exception:
            return
