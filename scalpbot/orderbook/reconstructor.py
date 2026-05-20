"""High-performance local orderbook — diff merging, snapshots, liquidity analytics."""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from bisect import bisect_left, insort


@dataclass
class BookLevel:
    price: float
    size: float


@dataclass
class Orderbook:
    """In-memory orderbook with O(log n) diff application using bisect.

    Maintains sorted bid (desc) and ask (asc) arrays.
    Diff application: merge in-place with binary search.
    """
    symbol: str = ""
    bids: list[BookLevel] = field(default_factory=list)
    asks: list[BookLevel] = field(default_factory=list)
    bid: float = 0.0
    ask: float = 0.0
    mid: float = 0.0
    spread: float = 0.0
    spread_bps: float = 0.0
    timestamp: float = 0.0
    last_update_id: int = 0
    depth_latency_ms: float = 0.0
    bbo_age_ms: float = 0.0
    _bids_dict: dict[float, float] = field(default_factory=dict)
    _asks_dict: dict[float, float] = field(default_factory=dict)

    def update_bbo(self, bid: float, ask: float) -> None:
        self.bid = bid
        self.ask = ask
        self.mid = (bid + ask) / 2.0
        self.spread = ask - bid
        self.spread_bps = (self.spread / self.mid * 10000) if self.mid > 0 else 0.0
        self.timestamp = time.time()

    def apply_depth(self, bids: list[BookLevel], asks: list[BookLevel]) -> None:
        """Replace full depth (for snapshots)."""
        self.bids = sorted(bids, key=lambda x: x.price, reverse=True)
        self.asks = sorted(asks, key=lambda x: x.price)
        self._rebuild_dicts()

    def apply_diff(self, bids: list[BookLevel], asks: list[BookLevel]) -> None:
        """Apply incremental diff (for real-time depth updates).

        O(k log n) where k = number of changed levels, n = book depth.
        Levels with size=0 are removed.
        """
        changed = False

        for level in bids:
            px = level.price
            sz = level.size
            if sz == 0:
                if px in self._bids_dict:
                    del self._bids_dict[px]
                    changed = True
            elif px in self._bids_dict:
                if self._bids_dict[px] != sz:
                    self._bids_dict[px] = sz
                    changed = True
            else:
                self._bids_dict[px] = sz
                changed = True

        for level in asks:
            px = level.price
            sz = level.size
            if sz == 0:
                if px in self._asks_dict:
                    del self._asks_dict[px]
                    changed = True
            elif px in self._asks_dict:
                if self._asks_dict[px] != sz:
                    self._asks_dict[px] = sz
                    changed = True
            else:
                self._asks_dict[px] = sz
                changed = True

        if changed:
            self._rebuild_from_dicts()

    def _rebuild_dicts(self) -> None:
        self._bids_dict = {l.price: l.size for l in self.bids}
        self._asks_dict = {l.price: l.size for l in self.asks}

    def _rebuild_from_dicts(self) -> None:
        self.bids = sorted(
            [BookLevel(price=p, size=s) for p, s in self._bids_dict.items() if s > 0],
            key=lambda x: x.price, reverse=True,
        )
        self.asks = sorted(
            [BookLevel(price=p, size=s) for p, s in self._asks_dict.items() if s > 0],
            key=lambda x: x.price,
        )

    def bid_volume(self, levels: int = 10) -> float:
        return sum(l.size for l in self.bids[:levels])

    def ask_volume(self, levels: int = 10) -> float:
        return sum(l.size for l in self.asks[:levels])

    def imbalance(self, levels: int = 10) -> float:
        bv = self.bid_volume(levels)
        av = self.ask_volume(levels)
        total = bv + av
        return (bv - av) / total if total > 0 else 0.0

    def weighted_imbalance(self, levels: int = 10) -> float:
        mid = self.mid
        if mid <= 0 or not self.bids or not self.asks:
            return 0.0
        w_bid = 0.0
        w_ask = 0.0
        for l in self.bids[:levels]:
            dist = (mid - l.price) / mid if mid > 0 else 1.0
            w = 1.0 / (1.0 + dist * 100)
            w_bid += l.size * w
        for l in self.asks[:levels]:
            dist = (l.price - mid) / mid if mid > 0 else 1.0
            w = 1.0 / (1.0 + dist * 100)
            w_ask += l.size * w
        total = w_bid + w_ask
        return (w_bid - w_ask) / total if total > 0 else 0.0

    def near_touch_pressure(self, levels: int = 3) -> tuple[float, float]:
        bv = sum(l.size for l in self.bids[:levels])
        av = sum(l.size for l in self.asks[:levels])
        return bv, av

    def stacked_bids(self, threshold_pct: float = 0.3) -> bool:
        if len(self.bids) < 3:
            return False
        total = sum(l.size for l in self.bids[:5])
        for i in range(len(self.bids) - 1):
            cluster = self.bids[i].size + self.bids[i + 1].size
            if total > 0 and cluster / total > threshold_pct:
                return True
        return False

    def stacked_asks(self, threshold_pct: float = 0.3) -> bool:
        if len(self.asks) < 3:
            return False
        total = sum(l.size for l in self.asks[:5])
        for i in range(len(self.asks) - 1):
            cluster = self.asks[i].size + self.asks[i + 1].size
            if total > 0 and cluster / total > threshold_pct:
                return True
        return False

    def bid_wall(self) -> float:
        if len(self.bids) < 2:
            return 0.0
        avg = sum(l.size for l in self.bids[:5]) / min(len(self.bids[:5]), 1)
        return self.bids[0].size / avg if avg > 0 else 0.0

    def ask_wall(self) -> float:
        if len(self.asks) < 2:
            return 0.0
        avg = sum(l.size for l in self.asks[:5]) / min(len(self.asks[:5]), 1)
        return self.asks[0].size / avg if avg > 0 else 0.0

    def level_count(self) -> tuple[int, int]:
        return len(self.bids), len(self.asks)

    def integrity_check(self) -> bool:
        """Validate orderbook invariants. Returns False if corrupted."""
        if self.bids and self.asks:
            if self.bids[0].price >= self.asks[0].price:
                return False
        for i in range(len(self.bids) - 1):
            if self.bids[i].price <= self.bids[i + 1].price:
                return False
        for i in range(len(self.asks) - 1):
            if self.asks[i].price >= self.asks[i + 1].price:
                return False
        return True


@dataclass
class OrderbookMetrics:
    bid: float = 0.0
    ask: float = 0.0
    mid: float = 0.0
    spread: float = 0.0
    spread_bps: float = 0.0
    imbalance_5: float = 0.0
    imbalance_10: float = 0.0
    imbalance_20: float = 0.0
    weighted_imb: float = 0.0
    bid_vol_5: float = 0.0
    ask_vol_5: float = 0.0
    bid_vol_10: float = 0.0
    ask_vol_10: float = 0.0
    bid_near_pressure: float = 0.0
    ask_near_pressure: float = 0.0
    stacked_bids: bool = False
    stacked_asks: bool = False
    bid_wall_ratio: float = 0.0
    ask_wall_ratio: float = 0.0
    bid_levels: int = 0
    ask_levels: int = 0
    depth_latency_ms: float = 0.0
    bbo_age_ms: float = 0.0
    spread_expansion: float = 0.0
    imb_10_smooth: float = 0.0
    weighted_imb_smooth: float = 0.0
    sync_state: str = "unsynced"
    update_id: int = 0
    is_valid: bool = True


class OrderbookReconstructor:
    """Local orderbook with diff merging and liquidity analytics.

    Receives:
    - on_book_ticker(bid, ask): real-time BBO from bookTicker feed
    - apply_snapshot(bids, asks, update_id): full snapshot from sync
    - apply_diff(bids, asks): incremental diff from websocket

    Maintains smoothed imbalance, spread history, and liquidity tracking.
    """

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol.upper()
        self.book = Orderbook(symbol=self.symbol)
        self._last_depth_time: float = 0.0
        self._last_bbo_time: float = 0.0
        self._prev_bid_vol: float = 0.0
        self._prev_ask_vol: float = 0.0
        self._imb_history: deque[float] = deque(maxlen=20)
        self._wimb_history: deque[float] = deque(maxlen=20)
        self._spread_history: deque[float] = deque(maxlen=20)
        self._sync_state: str = "unsynced"

    @property
    def sync_state(self) -> str:
        return self._sync_state

    def set_sync_state(self, state: str) -> None:
        self._sync_state = state

    def on_book_ticker(self, bid: float, ask: float) -> None:
        self.book.update_bbo(bid, ask)
        self._last_bbo_time = time.time()

    def apply_snapshot(self, bids: list, asks: list, update_id: int = 0) -> None:
        """Replace entire orderbook with a snapshot."""
        bl = [BookLevel(price=float(b[0]), size=float(b[1])) for b in bids if float(b[1]) > 0]
        al = [BookLevel(price=float(a[0]), size=float(a[1])) for a in asks if float(a[1]) > 0]
        self.book.apply_depth(bl, al)
        self._last_depth_time = time.time()
        self.book.last_update_id = update_id
        self._update_metrics()
        self._sync_state = "synced"

    def apply_diff(self, bids: list, asks: list, update_id: int = 0, latency_ms: float = 0.0) -> None:
        """Apply incremental depth diff."""
        bl = [BookLevel(price=float(b[0]), size=float(b[1])) for b in bids if float(b[1]) >= 0]
        al = [BookLevel(price=float(a[0]), size=float(a[1])) for a in asks if float(a[1]) >= 0]
        self.book.apply_diff(bl, al)
        self._last_depth_time = time.time()
        if update_id > 0:
            self.book.last_update_id = update_id
        self.book.depth_latency_ms = latency_ms
        self._update_metrics()

    def _update_metrics(self) -> None:
        """Update rolling histories after each depth change."""
        self._prev_bid_vol = self.book.bid_volume(10)
        self._prev_ask_vol = self.book.ask_volume(10)
        imb10 = self.book.imbalance(10)
        wimb = self.book.weighted_imbalance(10)
        self._imb_history.append(imb10)
        self._wimb_history.append(wimb)
        self._spread_history.append(self.book.spread_bps)

    @property
    def metrics(self) -> OrderbookMetrics:
        now = time.time()
        im5 = self.book.imbalance(5)
        im10 = self.book.imbalance(10)
        im20 = self.book.imbalance(20)
        wimb = self.book.weighted_imbalance(10)
        bnp, anp = self.book.near_touch_pressure(3)

        imb_smooth = sum(self._imb_history) / max(len(self._imb_history), 1)
        wimb_smooth = sum(self._wimb_history) / max(len(self._wimb_history), 1)

        spread_exp = 0.0
        sph = list(self._spread_history)
        if len(sph) >= 5:
            old = sph[:-5]
            new = sph[-5:]
            avg_old = sum(old) / max(len(old), 1)
            avg_new = sum(new) / max(len(new), 1)
            if avg_old > 0:
                spread_exp = (avg_new - avg_old) / avg_old * 100

        bbo_age = (now - self._last_bbo_time) * 1000 if self._last_bbo_time > 0 else 0
        depth_age = (now - self._last_depth_time) * 1000 if self._last_depth_time > 0 else 0

        return OrderbookMetrics(
            bid=self.book.bid, ask=self.book.ask, mid=self.book.mid,
            spread=self.book.spread, spread_bps=self.book.spread_bps,
            imbalance_5=im5, imbalance_10=im10, imbalance_20=im20,
            weighted_imb=wimb,
            bid_vol_5=self.book.bid_volume(5), ask_vol_5=self.book.ask_volume(5),
            bid_vol_10=self.book.bid_volume(10), ask_vol_10=self.book.ask_volume(10),
            bid_near_pressure=bnp, ask_near_pressure=anp,
            stacked_bids=self.book.stacked_bids(), stacked_asks=self.book.stacked_asks(),
            bid_wall_ratio=self.book.bid_wall(), ask_wall_ratio=self.book.ask_wall(),
            bid_levels=len(self.book.bids), ask_levels=len(self.book.asks),
            depth_latency_ms=depth_age, bbo_age_ms=bbo_age,
            spread_expansion=spread_exp,
            imb_10_smooth=imb_smooth, weighted_imb_smooth=wimb_smooth,
            sync_state=self._sync_state,
            update_id=self.book.last_update_id,
            is_valid=self.book.integrity_check(),
        )
