"""Liquidity analysis — walls, sweeps, absorption, spoof/iceberg, grabs, exhaustion."""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field


@dataclass
class LiquidityMetrics:
    bid_wall_detected: bool = False
    ask_wall_detected: bool = False
    bid_wall_price: float = 0.0
    ask_wall_price: float = 0.0
    bid_wall_size: float = 0.0
    ask_wall_size: float = 0.0
    bid_wall_ratio: float = 0.0
    ask_wall_ratio: float = 0.0

    absorption_detected: bool = False
    absorption_side: str = ""
    absorption_strength: float = 0.0

    sweep_detected: bool = False
    sweep_side: str = ""
    sweep_depth_pct: float = 0.0
    sweep_velocity: float = 0.0

    spoof_detected: bool = False
    spoof_side: str = ""
    spoof_magnitude: float = 0.0

    refill_detected: bool = False
    refill_side: str = ""
    refill_count: int = 0

    liquidity_grabbed: bool = False
    grab_side: str = ""

    bid_exhaustion: bool = False
    ask_exhaustion: bool = False
    exhaustion_pct: float = 0.0

    bid_liquidity_shifting: bool = False
    ask_liquidity_shifting: bool = False
    spread_expansion: float = 0.0


class LiquidityAnalyzer:
    """Analyzes orderbook liquidity dynamics from depth snapshots.

    Detects walls, sweeps, absorption, spoof/iceberg, refills, grabs, exhaustion.
    """

    def __init__(self, tick_size: float = 0.0001) -> None:
        self._bid_history: deque[list] = deque(maxlen=30)
        self._ask_history: deque[list] = deque(maxlen=30)
        self._bid_vol_history: deque[float] = deque(maxlen=30)
        self._ask_vol_history: deque[float] = deque(maxlen=30)
        self._last_bids: list = []
        self._last_asks: list = []
        self._last_bid_vol: float = 0.0
        self._last_ask_vol: float = 0.0
        self._tick_size = tick_size
        self._metrics = LiquidityMetrics()

    @staticmethod
    def _slice_deque(d: deque, start: int, stop: int | None = None) -> list:
        """Slice a deque. start/stop are negative offsets from end."""
        lst = list(d)
        if stop is None:
            return lst[start:]
        return lst[start:stop]

    def update(self, bids: list, asks: list, tick_size: float | None = None) -> None:
        if tick_size:
            self._tick_size = tick_size
        self._bid_history.append(bids)
        self._ask_history.append(asks)
        bv = sum(s for _, s in bids[:10])
        av = sum(s for _, s in asks[:10])
        self._bid_vol_history.append(bv)
        self._ask_vol_history.append(av)
        self._last_bids = bids
        self._last_asks = asks
        self._last_bid_vol = bv
        self._last_ask_vol = av
        self._detect()

    @property
    def metrics(self) -> LiquidityMetrics:
        return self._metrics

    def _detect(self) -> None:
        m = LiquidityMetrics()
        bids = self._last_bids
        asks = self._last_asks

        # --- Walls ---
        if len(bids) >= 3:
            avg5 = sum(s for _, s in bids[:5]) / 5.0
            if avg5 > 0 and bids[0][1] / avg5 > 3.0:
                m.bid_wall_detected = True
                m.bid_wall_price = bids[0][0]
                m.bid_wall_size = bids[0][1]
                m.bid_wall_ratio = bids[0][1] / max(avg5, 1e-12)

        if len(asks) >= 3:
            avg5 = sum(s for _, s in asks[:5]) / 5.0
            if avg5 > 0 and asks[0][1] / avg5 > 3.0:
                m.ask_wall_detected = True
                m.ask_wall_price = asks[0][0]
                m.ask_wall_size = asks[0][1]
                m.ask_wall_ratio = asks[0][1] / max(avg5, 1e-12)

        # --- Absorption: aggressive volume consumed with little price move ---
        if len(self._bid_vol_history) >= 5:
            old5 = sum(self._slice_deque(self._bid_vol_history, -5)) / 5.0
            if old5 > 0:
                drop = (old5 - self._last_bid_vol) / old5
                if drop > 0.4 and not self._price_moved(bids):
                    m.absorption_detected = True
                    m.absorption_side = "bid"
                    m.absorption_strength = drop

        if len(self._ask_vol_history) >= 5:
            old5 = sum(self._slice_deque(self._ask_vol_history, -5)) / 5.0
            if old5 > 0:
                drop = (old5 - self._last_ask_vol) / old5
                if drop > 0.4 and not self._price_moved(asks):
                    m.absorption_detected = True
                    m.absorption_side = "ask"
                    m.absorption_strength = drop

        # --- Sweep: rapid multi-level consumption ---
        if len(self._bid_history) >= 3:
            prev = self._bid_history[-3]
            if prev and bids and len(prev) >= 3 and len(bids) >= 3:
                prev_depth = prev[0][0] - prev[-1][0]
                curr_depth = bids[0][0] - bids[-1][0]
                if prev_depth > 0:
                    depth_ratio = (prev_depth - curr_depth) / prev_depth
                    if depth_ratio > 0.6:
                        m.sweep_detected = True
                        m.sweep_side = "bid"
                        m.sweep_depth_pct = depth_ratio * 100

        if len(self._ask_history) >= 3:
            prev = self._ask_history[-3]
            if prev and asks and len(prev) >= 3 and len(asks) >= 3:
                prev_depth = prev[-1][0] - prev[0][0]
                curr_depth = asks[-1][0] - asks[0][0]
                if prev_depth > 0:
                    depth_ratio = (prev_depth - curr_depth) / prev_depth
                    if depth_ratio > 0.6:
                        m.sweep_detected = True
                        m.sweep_side = "ask"
                        m.sweep_depth_pct = depth_ratio * 100

        # --- Spoof / iceberg: large level appears and vanishes ---
        if len(self._bid_history) >= 4:
            for i in range(-4, -1):
                prev_snap = self._bid_history[i]
                if not prev_snap or not bids:
                    continue
                for p, s in prev_snap[:5]:
                    # Check if this large level disappeared
                    still_present = any(abs(p - cp) / max(p, 1e-12) < self._tick_size * 2 for cp, _ in bids[:10])
                    if not still_present and s > self._last_bid_vol * 0.2:
                        m.spoof_detected = True
                        m.spoof_side = "bid"
                        m.spoof_magnitude = max(m.spoof_magnitude, s / max(self._last_bid_vol, 1e-12))

        if len(self._ask_history) >= 4:
            for i in range(-4, -1):
                prev_snap = self._ask_history[i]
                if not prev_snap or not asks:
                    continue
                for p, s in prev_snap[:5]:
                    still_present = any(abs(p - cp) / max(p, 1e-12) < self._tick_size * 2 for cp, _ in asks[:10])
                    if not still_present and s > self._last_ask_vol * 0.2:
                        m.spoof_detected = True
                        m.spoof_side = "ask"
                        m.spoof_magnitude = max(m.spoof_magnitude, s / max(self._last_ask_vol, 1e-12))

        # --- Refill: level removed then reappears at similar price ---
        refill_count = 0
        if len(self._bid_history) >= 5 and bids:
            old = self._bid_history[-5]
            if old:
                for p, s in old:
                    gone = not any(abs(p - cp) / max(p, 1e-12) < self._tick_size * 2 for cp, _ in bids[:20])
                    if gone:
                        reappeared = any(abs(p - cp) / max(p, 1e-12) < self._tick_size * 3 for cp, _ in self._bid_history[-1][:20])
                        if reappeared:
                            refill_count += 1
        if refill_count >= 2:
            m.refill_detected = True
            m.refill_side = "bid"
            m.refill_count = refill_count

        refill_count = 0
        if len(self._ask_history) >= 5 and asks:
            old = self._ask_history[-5]
            if old:
                for p, s in old:
                    gone = not any(abs(p - cp) / max(p, 1e-12) < self._tick_size * 2 for cp, _ in asks[:20])
                    if gone:
                        reappeared = any(abs(p - cp) / max(p, 1e-12) < self._tick_size * 3 for cp, _ in self._ask_history[-1][:20])
                        if reappeared:
                            refill_count += 1
        if refill_count >= 2:
            m.refill_detected = True
            m.refill_side = "ask"
            m.refill_count = refill_count

        # --- Liquidity grab: spike into cluster ---
        if len(self._bid_history) >= 6 and bids:
            old_bids = self._bid_history[-6]
            if old_bids and len(old_bids) >= 3:
                old_cluster = sum(s for _, s in old_bids[:3])
                curr_cluster = sum(s for _, s in bids[:3])
                if old_cluster > 0 and curr_cluster / old_cluster < 0.3:
                    m.liquidity_grabbed = True
                    m.grab_side = "bid"

        if len(self._ask_history) >= 6 and asks:
            old_asks = self._ask_history[-6]
            if old_asks and len(old_asks) >= 3:
                old_cluster = sum(s for _, s in old_asks[:3])
                curr_cluster = sum(s for _, s in asks[:3])
                if old_cluster > 0 and curr_cluster / old_cluster < 0.3:
                    m.liquidity_grabbed = True
                    m.grab_side = "ask"

        # --- Exhaustion: top 3 levels thinned vs deeper levels ---
        if bids:
            top3_avg = sum(s for _, s in bids[:3]) / 3.0
            all_avg = sum(s for _, s in bids) / max(len(bids), 1)
            if all_avg > 0:
                ratio = top3_avg / all_avg
                if ratio < 0.25:
                    m.bid_exhaustion = True
                    m.exhaustion_pct = ratio * 100

        if asks:
            top3_avg = sum(s for _, s in asks[:3]) / 3.0
            all_avg = sum(s for _, s in asks) / max(len(asks), 1)
            if all_avg > 0:
                ratio = top3_avg / all_avg
                if ratio < 0.25:
                    m.ask_exhaustion = True
                    m.exhaustion_pct = ratio * 100

        # --- Liquidity shift: large change in total BBO size ---
        if len(self._bid_vol_history) >= 5:
            prev_avg = sum(self._slice_deque(self._bid_vol_history, -5, -1)) / 4.0
            if prev_avg > 0:
                shift = (self._last_bid_vol - prev_avg) / prev_avg
                if abs(shift) > 0.5:
                    m.bid_liquidity_shifting = True

        if len(self._ask_vol_history) >= 5:
            prev_avg = sum(self._slice_deque(self._ask_vol_history, -5, -1)) / 4.0
            if prev_avg > 0:
                shift = (self._last_ask_vol - prev_avg) / prev_avg
                if abs(shift) > 0.5:
                    m.ask_liquidity_shifting = True

        # --- Spread expansion ---
        if bids and asks and len(self._bid_history) >= 3:
            old_spread = self._ask_history[-3][0][0] - self._bid_history[-3][0][0] if self._ask_history[-3] and self._bid_history[-3] else 0
            curr_spread = asks[0][0] - bids[0][0]
            if old_spread > 0:
                m.spread_expansion = (curr_spread - old_spread) / old_spread * 100

        self._metrics = m

    def _price_moved(self, levels: list) -> bool:
        if not levels:
            return False
        return True
