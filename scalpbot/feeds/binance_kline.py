"""Binance Futures kline websocket feed — 5m candle tracking."""
from __future__ import annotations

import asyncio
import contextlib
import json
import traceback
from collections.abc import Callable
from dataclasses import dataclass

import aiohttp

from scalpbot.utils.logger import Logger
from scalpbot.utils.proxy import open_aiohttp_session


@dataclass
class Kline:
    symbol: str
    interval: str
    open_time: int
    close_time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    is_final: bool


class BinanceKlineFeed:
    def __init__(
        self,
        symbol: str,
        logger: Logger,
        on_kline: Callable[[Kline], None],
        interval: str = "5m",
        proxy_url: str | None = None,
        base_url: str = "fstream.binance.com",
    ) -> None:
        self._symbol = symbol.lower()
        self._logger = logger
        self._on_kline = on_kline
        self._interval = interval
        self._proxy_url = proxy_url
        self._base_url = base_url
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    @property
    def stream_name(self) -> str:
        return f"{self._symbol}@kline_{self._interval}"

    @property
    def stream_url(self) -> str:
        return f"wss://{self._base_url}/ws/{self.stream_name}"

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="kline_feed")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        backoff = 1.0
        RECEIVE_TIMEOUT = 70.0
        while not self._stop.is_set():
            session, http_proxy = await open_aiohttp_session(self._proxy_url)
            try:
                self._logger.log(f"kline: connecting {self.stream_url}")
                async with session.ws_connect(
                    self.stream_url,
                    heartbeat=20,
                    proxy=http_proxy,
                    autoclose=False,
                    max_msg_size=4 * 1024 * 1024,
                ) as ws:
                    self._logger.log(f"kline: connected ({self.stream_name})")
                    backoff = 1.0
                    last_msg = asyncio.get_running_loop().time()
                    while not self._stop.is_set():
                        try:
                            msg = await asyncio.wait_for(
                                ws.__anext__(), timeout=RECEIVE_TIMEOUT
                            )
                        except asyncio.TimeoutError:
                            elapsed = asyncio.get_running_loop().time() - last_msg
                            self._logger.log(
                                f"kline: {elapsed:.0f}s without message, reconnecting"
                            )
                            break
                        except (StopAsyncIteration, GeneratorExit):
                            self._logger.log(
                                "kline: connection closed by server, reconnecting"
                            )
                            break
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            self._logger.log(
                                f"kline: non-TEXT msg type={msg.type} data={str(msg.data)[:100]}"
                            )
                            continue
                        last_msg = asyncio.get_running_loop().time()
                        try:
                            payload = json.loads(msg.data)
                        except Exception as exc:
                            self._logger.log(
                                f"kline: JSON parse error | raw={str(msg.data)[:200]}"
                            )
                            traceback.print_exc()
                            continue
                        self._logger.log(
                            f"kline: raw={str(msg.data)[:200]}"
                        )
                        k = payload.get("k")
                        if k is None:
                            self._logger.log(
                                f"kline: missing 'k' field keys={list(payload.keys())} raw={str(msg.data)[:200]}"
                            )
                            continue
                        try:
                            high = float(k.get("h", 0))
                            kline = Kline(
                                symbol=k.get("s", self._symbol),
                                interval=k.get("i", self._interval),
                                open_time=k.get("t", 0),
                                close_time=k.get("T", 0),
                                open=float(k.get("o", 0)),
                                high=high,
                                low=float(k.get("l", 0)),
                                close=float(k.get("c", 0)),
                                volume=float(k.get("v", 0)),
                                is_final=k.get("x", False),
                            )
                            self._logger.log(
                                f"kline: s={kline.symbol} h={kline.high} l={kline.low} "
                                f"c={kline.close} final={kline.is_final}"
                            )
                            self._on_kline(kline)
                        except Exception as exc:
                            self._logger.log(f"kline: callback error {exc}")
                            traceback.print_exc()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._logger.log(f"kline: error {e!r}, reconnect in {backoff:.1f}s")
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                backoff = min(backoff * 1.7, 30.0)
            finally:
                await session.close()
