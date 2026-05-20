"""Binance Futures aggTrade websocket feed — tape speed / orderflow."""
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
class AggTrade:
    event_time: int
    trade_id: int
    price: float
    quantity: float
    is_buyer_maker: bool
    timestamp: int


class BinanceAggTradeFeed:
    def __init__(
        self,
        symbol: str,
        logger: Logger,
        on_trade: Callable[[AggTrade], None],
        proxy_url: str | None = None,
        base_url: str = "fstream.binance.com",
    ) -> None:
        self._symbol = symbol.lower()
        self._logger = logger
        self._on_trade = on_trade
        self._proxy_url = proxy_url
        self._base_url = base_url
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    @property
    def stream_name(self) -> str:
        return f"{self._symbol}@aggTrade"

    @property
    def stream_url(self) -> str:
        return f"wss://{self._base_url}/ws/{self.stream_name}"

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="aggTrade_feed")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        backoff = 1.0
        RECEIVE_TIMEOUT = 60.0
        while not self._stop.is_set():
            session, http_proxy = await open_aiohttp_session(self._proxy_url)
            try:
                self._logger.log(f"aggTrade: connecting {self.stream_url}")
                async with session.ws_connect(
                    self.stream_url,
                    heartbeat=20,
                    proxy=http_proxy,
                    autoclose=False,
                    max_msg_size=4 * 1024 * 1024,
                ) as ws:
                    self._logger.log(f"aggTrade: connected ({self.stream_name})")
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
                                f"aggTrade: {elapsed:.0f}s without message, reconnecting"
                            )
                            break
                        except (StopAsyncIteration, GeneratorExit):
                            self._logger.log(
                                "aggTrade: connection closed by server, reconnecting"
                            )
                            break
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            self._logger.log(
                                f"aggTrade: non-TEXT msg type={msg.type} data={str(msg.data)[:100]}"
                            )
                            continue
                        last_msg = asyncio.get_running_loop().time()
                        try:
                            payload = json.loads(msg.data)
                        except Exception as exc:
                            self._logger.log(
                                f"aggTrade: JSON parse error | raw={str(msg.data)[:200]}"
                            )
                            traceback.print_exc()
                            continue
                        self._logger.log(
                            f"aggTrade: raw={str(msg.data)[:200]}"
                        )
                        try:
                            p = payload.get("p")
                            q = payload.get("q")
                            m = payload.get("m")
                            T = payload.get("T")
                            if p is None or q is None:
                                self._logger.log(
                                    f"aggTrade: missing fields p={p} q={q} keys={list(payload.keys())}"
                                )
                                continue
                            trade = AggTrade(
                                event_time=payload.get("E", 0),
                                trade_id=payload.get("t", 0),
                                price=float(p),
                                quantity=float(q),
                                is_buyer_maker=bool(m) if m is not None else True,
                                timestamp=T or 0,
                            )
                            self._logger.log(
                                f"aggTrade: p={trade.price} q={trade.quantity} "
                                f"buy={'BUY' if not trade.is_buyer_maker else 'SELL'} "
                                f"id={trade.trade_id}"
                            )
                            self._on_trade(trade)
                        except Exception as exc:
                            self._logger.log(f"aggTrade: callback error {exc}")
                            traceback.print_exc()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._logger.log(f"aggTrade: error {e!r}, reconnect in {backoff:.1f}s")
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                backoff = min(backoff * 1.7, 30.0)
            finally:
                await session.close()
