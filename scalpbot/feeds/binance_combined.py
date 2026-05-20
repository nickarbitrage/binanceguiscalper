"""Single combined websocket feed — bookTicker + aggTrade + kline via /stream."""
from __future__ import annotations

import asyncio
import contextlib
import json
import traceback
from collections.abc import Callable

import aiohttp

from scalpbot.feeds.binance_kline import Kline
from scalpbot.feeds.binance_trades import AggTrade
from scalpbot.utils.logger import Logger
from scalpbot.utils.proxy import open_aiohttp_session


class BinanceCombinedFeed:
    """Single websocket connection to /stream?streams=... for all three feeds.

    Dispatches incoming multiplexed messages to the appropriate callback.
    Reconnects with exponential backoff on error / server close.
    """

    def __init__(
        self,
        symbol: str,
        logger: Logger,
        on_book: Callable[[float, float, int], None],
        on_trade: Callable[[AggTrade], None],
        on_kline: Callable[[Kline], None],
        interval: str = "5m",
        proxy_url: str | None = None,
        base_url: str = "fstream.binance.com",
    ) -> None:
        self._symbol = symbol.lower()
        self._logger = logger
        self._on_book = on_book
        self._on_trade = on_trade
        self._on_kline = on_kline
        self._interval = interval
        self._proxy_url = proxy_url
        self._base_url = base_url
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    @property
    def stream_name(self) -> str:
        sym = self._symbol
        return f"{sym}@bookTicker/{sym}@aggTrade/{sym}@kline_{self._interval}"

    @property
    def stream_url(self) -> str:
        return f"wss://{self._base_url}/stream?streams={self.stream_name}"

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="combined_feed")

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
                url = self.stream_url
                self._logger.log(f"combined: connecting {url}")
                async with session.ws_connect(
                    url,
                    heartbeat=20,
                    proxy=http_proxy,
                    autoclose=False,
                    max_msg_size=4 * 1024 * 1024,
                ) as ws:
                    self._logger.log(f"combined: connected ({self._symbol} all streams)")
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
                                f"combined: {elapsed:.0f}s without message, reconnecting"
                            )
                            break
                        except (StopAsyncIteration, GeneratorExit):
                            self._logger.log(
                                "combined: connection closed by server, reconnecting"
                            )
                            break
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            continue
                        last_msg = asyncio.get_running_loop().time()
                        try:
                            payload = json.loads(msg.data)
                        except Exception:
                            continue
                        self._dispatch(payload)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._logger.log(f"combined: error {e!r}, reconnect in {backoff:.1f}s")
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                backoff = min(backoff * 1.7, 30.0)
            finally:
                await session.close()

    def _dispatch(self, payload: dict) -> None:
        stream_name: str | None = payload.get("stream")
        data: dict | None = payload.get("data")
        if not stream_name or not data:
            return

        sym = self._symbol

        if stream_name == f"{sym}@bookTicker":
            b = data.get("b")
            a = data.get("a")
            ts = data.get("T") or data.get("E") or 0
            if b is not None and a is not None:
                try:
                    self._on_book(float(b), float(a), int(ts))
                except Exception:
                    pass
            return

        if stream_name == f"{sym}@aggTrade":
            try:
                p = data.get("p")
                q = data.get("q")
                m = data.get("m")
                T = data.get("T")
                if p is None or q is None:
                    return
                trade = AggTrade(
                    event_time=data.get("E", 0),
                    trade_id=data.get("t", 0),
                    price=float(p),
                    quantity=float(q),
                    is_buyer_maker=bool(m) if m is not None else True,
                    timestamp=T or 0,
                )
                self._on_trade(trade)
            except Exception:
                pass
            return

        kline_key = f"{sym}@kline_{self._interval}"
        if stream_name == kline_key:
            k = data.get("k")
            if k is None:
                return
            try:
                high = float(k.get("h", 0))
                kline = Kline(
                    symbol=k.get("s", sym),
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
                self._on_kline(kline)
            except Exception:
                pass
