"""Binance Futures depth websocket — full diff depth stream with sync."""
from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Callable

import aiohttp

from scalpbot.orderbook.reconstructor import BookLevel
from scalpbot.orderbook.sync import DepthEvent, OrderbookSynchronizer, SyncState
from scalpbot.utils.logger import Logger
from scalpbot.utils.proxy import open_aiohttp_session

_REST_BASE = "https://fapi.binance.com"


class DepthFeed:
    """Websocket feed for full diff depth stream (@depth@100ms).

    Integrates with OrderbookSynchronizer for proper sync:
    - REST snapshot bootstrap
    - Event buffering during sync
    - Sequential diff application
    - Automatic resync on gaps
    - Stale stream detection
    - Reconnect with backoff

    Stream: wss://fstream.binance.com/ws/<symbol>@depth@100ms

    Events delivered via:
    - on_depth(DepthEvent): validated synced depth events
    - on_snapshot(DepthEvent): fresh REST snapshots during resync
    """

    def __init__(
        self,
        symbol: str,
        logger: Logger,
        on_depth: Callable[[DepthEvent], None],
        on_snapshot: Callable[[DepthEvent], None] | None = None,
        proxy_url: str | None = None,
        base_url: str = "fstream.binance.com",
    ) -> None:
        self._symbol = symbol.lower()
        self._logger = logger
        self._proxy_url = proxy_url
        self._base_url = base_url
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._ws_reconnects: int = 0
        self._session: aiohttp.ClientSession | None = None

        # Synchronizer
        self._sync: OrderbookSynchronizer | None = None

        # Public callbacks (set after sync init)
        self.on_depth = on_depth
        self.on_snapshot = on_snapshot

    @property
    def stream_name(self) -> str:
        return f"{self._symbol}@depth@100ms"

    @property
    def stream_url(self) -> str:
        return f"wss://{self._base_url}/ws/{self.stream_name}"

    @property
    def sync_state(self) -> SyncState | None:
        return self._sync.state if self._sync else None

    @property
    def expected_u(self) -> int:
        return self._sync.expected_u if self._sync else 0

    @property
    def ws_reconnects(self) -> int:
        return self._ws_reconnects

    @property
    def sync_count(self) -> int:
        return self._sync.sync_count if self._sync else 0

    @property
    def gap_count(self) -> int:
        return self._sync.gap_count if self._sync else 0

    @property
    def events_applied(self) -> int:
        return self._sync.events_applied if self._sync else 0

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="depth_feed")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def close(self) -> None:
        """Close the HTTP session. Call after stop()."""
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    async def _run(self) -> None:
        self._session, _ = await open_aiohttp_session(self._proxy_url)
        self._sync = OrderbookSynchronizer(
            symbol=self._symbol,
            logger=self._logger,
            http_session=self._session,
            rest_base_url=_REST_BASE,
        )
        self._sync.set_on_depth(self.on_depth)
        if self.on_snapshot:
            self._sync.set_on_snapshot(self.on_snapshot)

        stale_check_interval = 15.0
        backoff = 1.0

        while not self._stop.is_set():
            try:
                await self._connect_ws(backoff)
                # Connected — reset backoff
                backoff = 1.0
                # Stale check loop (runs alongside ws message loop)
                await self._stale_loop(stale_check_interval)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._logger.log(f"depth: connection error {e!r}, reconnect in {backoff:.1f}s")
                self._ws_reconnects += 1
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                backoff = min(backoff * 1.7, 30.0)

        if self._session:
            await self._session.close()

    async def _connect_ws(self, _backoff: float) -> None:
        """Connect websocket and process messages until disconnect."""
        if self._session is None:
            return
        http_proxy = (await open_aiohttp_session(self._proxy_url))[1] if self._proxy_url else None

        self._logger.log(f"depth: connecting {self.stream_url}")
        async with self._session.ws_connect(
            self.stream_url,
            heartbeat=20,
            proxy=http_proxy,
            autoclose=False,
            autoping=True,
            max_msg_size=4 * 1024 * 1024,
        ) as ws:
            self._logger.log(f"depth: connected ({self.stream_name})")
            self._ws_reconnects += 1

            # Trigger initial sync on fresh connection
            if self._sync and self._sync.state == SyncState.UNSYNCED:
                asyncio.create_task(self._sync.start_sync())

            async for msg in ws:
                if self._stop.is_set():
                    break
                if msg.type == aiohttp.WSMsgType.TEXT:
                    self._handle_ws_message(msg.data)
                elif msg.type == aiohttp.WSMsgType.CLOSED:
                    self._logger.log("depth: websocket closed")
                    break
                elif msg.type == aiohttp.WSMsgType.ERROR:
                    self._logger.log(f"depth: websocket error")
                    break

    async def _stale_loop(self, interval: float) -> None:
        """Monitor for stale stream while connected."""
        try:
            while not self._stop.is_set():
                await asyncio.sleep(interval)
                if self._stop.is_set():
                    break
                if self._sync and self._sync.check_stale():
                    self._logger.log("depth: stale detected, triggering resync")
        except asyncio.CancelledError:
            pass

    def _handle_ws_message(self, raw: str) -> None:
        """Parse a websocket depth message, validate, forward to sync."""
        try:
            p = json.loads(raw)
            arrival = time.time()
        except json.JSONDecodeError:
            return

        event_type = p.get("e", "")
        if event_type not in ("depthUpdate",):
            return

        ev = self._parse_depth_event(p, arrival)
        if ev is None:
            return

        if self._sync:
            self._sync.on_ws_event(ev)
        elif self.on_depth:
            self.on_depth(ev)

    def _parse_depth_event(self, p: dict, arrival: float) -> DepthEvent | None:
        """Parse a raw depth update dict into a DepthEvent."""
        try:
            first_id = p.get("U", 0)
            last_id = p.get("u", 0)
            prev_last_id = p.get("pu", 0)
            event_time = p.get("E", 0)

            # Require valid IDs for diff events
            if first_id == 0 or last_id == 0:
                return None

            bids_raw = p.get("b", [])
            asks_raw = p.get("a", [])
            bids = [BookLevel(price=float(b[0]), size=float(b[1])) for b in bids_raw if float(b[1]) >= 0]
            asks = [BookLevel(price=float(a[0]), size=float(a[1])) for a in asks_raw if float(a[1]) >= 0]

            latency = (arrival - event_time / 1000.0) * 1000 if event_time > 0 else 0.0

            return DepthEvent(
                event_time=event_time,
                first_id=first_id,
                last_id=last_id,
                prev_last_id=prev_last_id,
                bids=bids,
                asks=asks,
                is_snapshot=False,
                latency_ms=latency,
            )
        except (ValueError, TypeError, KeyError) as e:
            self._logger.log(f"depth: parse error {e!r}")
            return None

    def force_resync(self) -> None:
        """Request a full resync cycle."""
        if self._sync:
            asyncio.ensure_future(self._sync.trigger_resync())
