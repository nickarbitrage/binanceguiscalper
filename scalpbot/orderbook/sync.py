"""Orderbook synchronization state machine — Binance Futures diff depth protocol.

Algorithm (Binance Futures @depth@100ms):

1. Open websocket, buffer all incoming events
2. Fetch REST snapshot (limit=1000), get lastUpdateId
3. Apply snapshot immediately
4. Scan buffer for first event where u > lastUpdateId
   → Apply it, set expected_u = u
5. Process remaining buffered events:
   → If pu == expected_u: apply and set expected_u = u
   → Otherwise discard (gap is expected between REST and initial WS events)
6. Live events: pu == expected_u → apply; else trigger resync
"""
from __future__ import annotations

import asyncio
import time
import traceback
from collections.abc import Callable
from enum import StrEnum
from typing import Any

import aiohttp

from scalpbot.orderbook.reconstructor import BookLevel
from scalpbot.utils.logger import Logger


class SyncState(StrEnum):
    UNSYNCED = "unsynced"
    SNAPSHOT_LOADING = "snapshot_loading"
    BUFFERING = "buffering"
    SYNCED = "synced"
    STALE = "stale"


class DepthEvent:
    """Normalized depth event — either a diff or a snapshot."""
    __slots__ = (
        "event_time", "first_id", "last_id", "prev_last_id",
        "bids", "asks", "is_snapshot", "latency_ms", "received_at",
    )

    def __init__(
        self,
        event_time: int = 0,
        first_id: int = 0,
        last_id: int = 0,
        prev_last_id: int = 0,
        bids: list[BookLevel] | None = None,
        asks: list[BookLevel] | None = None,
        is_snapshot: bool = False,
        latency_ms: float = 0.0,
    ) -> None:
        self.event_time = event_time
        self.first_id = first_id
        self.last_id = last_id
        self.prev_last_id = prev_last_id
        self.bids = bids or []
        self.asks = asks or []
        self.is_snapshot = is_snapshot
        self.latency_ms = latency_ms
        self.received_at = time.time()


class OrderbookSynchronizer:
    """Synchronization state machine for Binance Futures @depth@100ms.

    Key insight: @depth@100ms events use `pu` (prevLastUpdateId) for ordering,
    NOT `U` (firstUpdateId). The correct sequential check is:
      ev.prev_last_id == expected_u
    where expected_u is the `u` (lastUpdateId) of the last applied event.

    There is always a gap between REST snapshot lastUpdateId and the first
    websocket event — this is normal and does NOT require resync. We simply
    find the first buffered event with u > lastUpdateId and start from there.

    Thread safety: all calls expected from a single asyncio task chain.
    """

    def __init__(
        self,
        symbol: str,
        logger: Logger,
        http_session: aiohttp.ClientSession,
        rest_base_url: str = "https://fapi.binance.com",
        max_buffer: int = 10000,
        stale_sec: float = 30.0,
    ) -> None:
        self.symbol = symbol.upper()
        self._log = logger
        self._http = http_session
        self._rest_base = rest_base_url
        self._max_buffer = max_buffer
        self._stale_sec = stale_sec

        self._state = SyncState.UNSYNCED
        self._expected_u: int = 0
        self._last_update_time: float = 0.0
        self._buffer: list[DepthEvent] = []

        self._on_depth: Callable[[DepthEvent], None] | None = None
        self._on_snapshot: Callable[[DepthEvent], None] | None = None

        # Diagnostics
        self.sync_count: int = 0
        self.gap_count: int = 0
        self.resync_count: int = 0
        self.buffer_discard_count: int = 0
        self.events_applied: int = 0
        self.errors: int = 0

    @property
    def state(self) -> SyncState:
        return self._state

    @property
    def expected_u(self) -> int:
        return self._expected_u

    @property
    def last_update_time(self) -> float:
        return self._last_update_time

    @property
    def is_synced(self) -> bool:
        return self._state == SyncState.SYNCED

    @property
    def is_stale(self) -> bool:
        if self._state != SyncState.SYNCED:
            return False
        return (time.time() - self._last_update_time) > self._stale_sec

    def set_on_depth(self, cb: Callable[[DepthEvent], None] | None) -> None:
        self._on_depth = cb

    def set_on_snapshot(self, cb: Callable[[DepthEvent], None] | None) -> None:
        self._on_snapshot = cb

    # ---- main entry: feed a websocket depth event ----

    def on_ws_event(self, ev: DepthEvent) -> None:
        """Called for every depth event from the websocket."""
        if self._state == SyncState.SYNCED:
            self._on_synced_event(ev)
        elif self._state in (SyncState.SNAPSHOT_LOADING, SyncState.BUFFERING):
            self._buffer_event(ev)
        elif self._state == SyncState.UNSYNCED:
            self._buffer_event(ev)
            asyncio.create_task(self.start_sync())

    # ---- sync lifecycle ----

    async def start_sync(self) -> None:
        """Public: start the sync cycle."""
        await self._start_sync()

    async def _start_sync(self) -> None:
        """Full sync cycle: snapshot → buffer scan → synced."""
        self._log.log(f"[SYNC] starting sync for {self.symbol}")
        self._state = SyncState.SNAPSHOT_LOADING

        snapshot = await self._fetch_snapshot()
        if snapshot is None:
            self._log.log("[SYNC] snapshot fetch failed, will retry")
            self._state = SyncState.UNSYNCED
            return

        last_update_id = snapshot["lastUpdateId"]
        bids = [BookLevel(price=float(b[0]), size=float(b[1])) for b in snapshot.get("bids", []) if float(b[1]) > 0]
        asks = [BookLevel(price=float(a[0]), size=float(a[1])) for a in snapshot.get("asks", []) if float(a[1]) > 0]

        snap_ev = DepthEvent(
            is_snapshot=True,
            last_id=last_update_id,
            bids=bids,
            asks=asks,
        )
        if self._on_snapshot:
            self._on_snapshot(snap_ev)
        self._log.log(f"[SYNC] snapshot loaded: {len(bids)} bids, {len(asks)} asks, lastUpdateId={last_update_id}")

        # Process buffer: find first event new enough to start from
        self._state = SyncState.BUFFERING
        self._log.log(f"[SYNC] scanning {len(self._buffer)} buffered events")

        applied = self._drain_buffer(last_update_id)
        self._log.log(
            f"[SYNC] drain complete: {applied} applied, "
            f"{self.buffer_discard_count} discarded, "
            f"expected_u={self._expected_u}"
        )

        self._state = SyncState.SYNCED
        self.sync_count += 1
        self._last_update_time = time.time()
        self._log.log(f"[SYNC] synced (expected_u={self._expected_u})")

    async def _fetch_snapshot(self) -> dict | None:
        url = f"{self._rest_base}/fapi/v1/depth"
        params = {"symbol": self.symbol, "limit": 1000}
        for attempt in range(3):
            try:
                async with self._http.get(url, params=params, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    if resp.status == 429:
                        retry_after = int(resp.headers.get("Retry-After", "2"))
                        self._log.log(f"[SYNC] rate limited, retrying in {retry_after}s")
                        await asyncio.sleep(retry_after)
                        continue
                    if resp.status != 200:
                        text = await resp.text()
                        self._log.log(f"[SYNC] snapshot HTTP {resp.status}: {text[:200]}")
                        await asyncio.sleep(1.0 * (attempt + 1))
                        continue
                    return await resp.json()
            except asyncio.TimeoutError:
                self._log.log(f"[SYNC] snapshot timeout (attempt {attempt + 1})")
                await asyncio.sleep(1.0 * (attempt + 1))
            except Exception as e:
                self._log.log(f"[SYNC] snapshot error: {e!r} (attempt {attempt + 1})")
                await asyncio.sleep(1.0 * (attempt + 1))
        return None

    def _drain_buffer(self, last_update_id: int) -> int:
        """Scan buffered events, find first event newer than snapshot, apply sequentially.

        Returns count of events applied.
        """
        applied = 0
        self._expected_u = 0

        # Phase 1: find the first event that's newer than the snapshot
        #   and (optionally) overlaps with it via prev_last_id
        start_idx = -1
        for i, ev in enumerate(self._buffer):
            if ev.last_id <= last_update_id:
                self.buffer_discard_count += 1
                continue
            # This event is newer than snapshot — start from here
            start_idx = i
            break

        if start_idx < 0:
            # All events are older than snapshot — discard all
            remaining = len(self._buffer) - sum(1 for ev in self._buffer if ev.last_id <= last_update_id)
            self.buffer_discard_count = len(self._buffer)
            self._buffer.clear()
            self._log.log(f"[SYNC] all {len(self._buffer)} buffered events older than snapshot, {remaining} newer")
            return 0

        # Apply the first event unconditionally (it's newer than snapshot)
        ev = self._buffer[start_idx]
        if self._apply_event(ev):
            applied += 1
            self._expected_u = ev.last_id
        else:
            # Even if apply fails, set expected_u to prevent gap loop
            self._expected_u = ev.last_id

        # Phase 2: apply remaining buffered events unconditionally.
        # Buffered events may have natural gaps because they were collected
        # while the REST snapshot fetch was in flight. Don't resync for this.
        for ev in self._buffer[start_idx + 1:]:
            if ev.prev_last_id == self._expected_u:
                applied = self._chain_apply(ev, applied)
            else:
                # Gap in buffer — still try to apply if event is newer
                if ev.last_id > self._expected_u:
                    applied = self._chain_apply(ev, applied)
                else:
                    self.buffer_discard_count += 1

        self._buffer.clear()
        return applied

    def _chain_apply(self, ev: DepthEvent, applied: int) -> int:
        """Apply an event and chain expected_u forward."""
        if self._apply_event(ev):
            applied += 1
        self._expected_u = ev.last_id
        return applied

    def _on_synced_event(self, ev: DepthEvent) -> None:
        """Process a depth event while in SYNCED state."""
        now = time.time()

        if self._expected_u == 0:
            # First event after sync — accept unconditionally
            if self._apply_event(ev):
                self._expected_u = ev.last_id
                self._last_update_time = now
            return

        # Correct sequential check: pu (prevLastUpdateId) == expected_u
        if ev.prev_last_id == self._expected_u:
            if self._apply_event(ev):
                self._expected_u = ev.last_id
                self._last_update_time = now
            return

        # Gap detected — log and resync
        gap = ev.prev_last_id - self._expected_u if ev.prev_last_id > 0 else 0
        self._log.log(
            f"[SYNC] GAP: expected_pu={self._expected_u} got_pu={ev.prev_last_id} "
            f"event_U={ev.first_id} event_u={ev.last_id} "
            f"gap={gap} (events_applied={self.events_applied}, errors={self.errors})"
        )
        self.gap_count += 1

        # Buffer this event and restart sync
        self._buffer.clear()
        self._buffer.append(ev)
        self.resync_count += 1
        asyncio.create_task(self._start_sync())

    def _apply_event(self, ev: DepthEvent) -> bool:
        """Apply a validated depth event. Returns True if forwarded."""
        if self._on_depth:
            try:
                self._on_depth(ev)
                self.events_applied += 1
                return True
            except Exception:
                self.errors += 1
                tb = traceback.format_exc()
                self._log.log(
                    f"[SYNC] apply error: event last_id={ev.last_id} "
                    f"first_id={ev.first_id} pu={ev.prev_last_id} "
                    f"snapshot={ev.is_snapshot}\n{tb}"
                )
                return False
        return False

    def _buffer_event(self, ev: DepthEvent) -> None:
        """Buffer an event received during sync."""
        if len(self._buffer) >= self._max_buffer:
            self._log.log(f"[SYNC] buffer overflow (max={self._max_buffer}), discarding oldest")
            self._buffer.pop(0)
        self._buffer.append(ev)

    async def trigger_resync(self) -> None:
        """Force a full resync (e.g., on stale detection)."""
        self._log.log("[SYNC] force resync requested")
        self.resync_count += 1
        self._expected_u = 0
        self._buffer.clear()
        self._state = SyncState.UNSYNCED
        await self._start_sync()

    def check_stale(self) -> bool:
        """Returns True if stream is stale and resync is needed."""
        if self._state == SyncState.SYNCED and self.is_stale:
            self._log.log(
                f"[SYNC] stale stream: no update for "
                f"{(time.time() - self._last_update_time):.1f}s"
            )
            asyncio.create_task(self.trigger_resync())
            return True
        return False
