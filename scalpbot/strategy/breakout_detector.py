"""5m high breakout detection — proximity, acceleration, confirmation, multi-tick, velocity, clustering."""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field

from scalpbot.feeds.binance_kline import Kline
from scalpbot.strategy.orderbook_imbalance import OrderbookMetrics
from scalpbot.strategy.tape_speed import TapeMetrics


@dataclass
class BreakoutSignal:
    detected: bool = False
    price: float = 0.0
    candle_high: float = 0.0
    distance_to_high_pct: float = 0.0
    breakout_above_high: bool = False
    tps_multiplier: float = 0.0
    vps_multiplier: float = 0.0
    buy_delta: float = 0.0
    imbalance: float = 0.0
    spread_compression_pct: float = 0.0
    reason: str = ""
    velocity_bps: float = 0.0
    cluster_burst: int = 0
    ticks_above_high: int = 0
    filters: dict[str, tuple[bool, str, str]] = field(default_factory=dict)


class BreakoutDetector:
    def __init__(
        self,
        proximity_pct: float = 0.5,
        confirmation_pct: float = 0.05,
        tps_threshold: float = 2.0,
        vps_threshold: float = 2.0,
        imbalance_threshold: float = 0.3,
        buy_delta_threshold: float = 0.0,
        multi_tick_confirm_ms: int = 0,
        velocity_threshold_pct: float = 0.0,
        cluster_window_ms: int = 1000,
        cluster_burst_count: int = 5,
    ) -> None:
        self._proximity_pct = proximity_pct
        self._confirmation_pct = confirmation_pct
        self._tps_threshold = tps_threshold
        self._vps_threshold = vps_threshold
        self._imbalance_threshold = imbalance_threshold
        self._buy_delta_threshold = buy_delta_threshold
        self._multi_tick_confirm_ms = multi_tick_confirm_ms
        self._velocity_threshold_pct = velocity_threshold_pct
        self._cluster_window_ms = cluster_window_ms
        self._cluster_burst_count = cluster_burst_count

        self._candle_high: float = 0.0
        self._candle_low: float = 0.0
        self._current_price: float = 0.0
        self._last_signal = BreakoutSignal()

        self._above_high_since: float = 0.0
        self._price_samples: deque[tuple[float, float]] = deque(maxlen=20)

        self._trade_timestamps: deque[float] = deque(maxlen=100)

    def is_armed(self, tape: TapeMetrics) -> bool:
        if self._current_price <= 0 or self._candle_high <= 0:
            return False
        distance_pct = (self._candle_high - self._current_price) / self._current_price * 100.0
        proximity_ok = distance_pct <= self._proximity_pct
        tape_accel = (
            tape.tps_multiplier >= self._tps_threshold
            or tape.vps_multiplier >= self._vps_threshold
        )
        return proximity_ok and tape_accel

    def on_kline(self, kline: Kline) -> None:
        self._candle_high = kline.high
        self._candle_low = kline.low

    def on_price(self, price: float) -> None:
        self._current_price = price
        now = time.monotonic()
        self._price_samples.append((now, price))
        if self._candle_high > 0 and price > self._candle_high:
            if self._above_high_since == 0:
                self._above_high_since = now
        else:
            self._above_high_since = 0

    def on_trade(self) -> None:
        self._trade_timestamps.append(time.monotonic())

    def evaluate(
        self,
        tape: TapeMetrics,
        orderbook: OrderbookMetrics,
    ) -> BreakoutSignal:
        signal = BreakoutSignal()
        price = self._current_price
        high = self._candle_high

        signal.price = price
        signal.candle_high = high

        filters: dict[str, tuple[bool, str, str]] = {}

        if high <= 0 or price <= 0:
            signal.filters = filters
            return signal

        now = time.monotonic()
        distance_pct = (high - price) / price * 100.0
        signal.distance_to_high_pct = distance_pct
        signal.breakout_above_high = price > high

        signal.tps_multiplier = tape.tps_multiplier
        signal.vps_multiplier = tape.vps_multiplier
        signal.buy_delta = tape.buy_delta
        signal.imbalance = orderbook.imbalance
        signal.spread_compression_pct = orderbook.spread_compression_pct

        reasons = []
        conditions_met = True

        # 1. Breakout above high + confirmation
        if signal.breakout_above_high:
            breakout_excess = (price - high) / high * 100.0
            confirm_ok = breakout_excess >= self._confirmation_pct
            if confirm_ok:
                reasons.append("price_above_high")
                filters["breakout_confirm"] = (True, f"{breakout_excess:.3f}%", f">={self._confirmation_pct}%")
            else:
                reasons.append("breakout_immature")
                filters["breakout_confirm"] = (False, f"{breakout_excess:.3f}%", f">={self._confirmation_pct}%")
                conditions_met = False
        else:
            filters["breakout_confirm"] = (False, "below high", "above high required")
            conditions_met = False

        # 2. Proximity
        proximity_ok = distance_pct <= self._proximity_pct
        if proximity_ok:
            reasons.append("proximity_ok")
            filters["proximity"] = (True, f"{distance_pct:.2f}%", f"<={self._proximity_pct}%")
        else:
            reasons.append("proximity_not_met")
            filters["proximity"] = (False, f"{distance_pct:.2f}%", f"<={self._proximity_pct}%")
            if not signal.breakout_above_high:
                conditions_met = False

        # 3. Tape acceleration
        tape_accel = tape.tps_multiplier >= self._tps_threshold or tape.vps_multiplier >= self._vps_threshold
        best_mult = max(tape.tps_multiplier, tape.vps_multiplier)
        if tape_accel:
            reasons.append("tape_accel")
            filters["tape"] = (True, f"{best_mult:.2f}x", f">={self._tps_threshold}x")
        else:
            reasons.append("tape_slow")
            filters["tape"] = (False, f"{best_mult:.2f}x", f">={self._tps_threshold}x")
            conditions_met = False

        # 4. Buy delta
        buy_sided = True
        if self._buy_delta_threshold > 0:
            buy_sided = tape.buy_delta >= self._buy_delta_threshold
        if buy_sided:
            reasons.append("buy_delta_ok")
            filters["buy_delta"] = (True, f"{tape.buy_delta:+.1f}", f">={self._buy_delta_threshold}")
        else:
            reasons.append("buy_delta_low")
            filters["buy_delta"] = (False, f"{tape.buy_delta:+.1f}", f">={self._buy_delta_threshold}")
            conditions_met = False

        # 5. Imbalance
        imbalance_ok = orderbook.imbalance >= self._imbalance_threshold
        if imbalance_ok:
            reasons.append("imbalance_bullish")
            filters["imbalance"] = (True, f"{orderbook.imbalance:+.3f}", f">={self._imbalance_threshold}")
        else:
            reasons.append("imbalance_neutral")
            filters["imbalance"] = (False, f"{orderbook.imbalance:+.3f}", f">={self._imbalance_threshold}")

        # 6. Velocity (upward price acceleration)
        vel_ok = True
        if self._velocity_threshold_pct > 0 and len(self._price_samples) >= 5:
            oldest = self._price_samples[0]
            newest = self._price_samples[-1]
            elapsed = newest[0] - oldest[0]
            if elapsed > 0.5:
                vel_bps = (newest[1] - oldest[1]) / oldest[1] * 10000 / max(elapsed, 0.1)
                signal.velocity_bps = vel_bps
                vel_ok = vel_bps >= self._velocity_threshold_pct * 100
                if vel_ok:
                    reasons.append("velocity_ok")
                    filters["velocity"] = (True, f"{vel_bps:.1f}bps", f">={self._velocity_threshold_pct*100:.0f}bps")
                else:
                    reasons.append("velocity_low")
                    filters["velocity"] = (False, f"{vel_bps:.1f}bps", f">={self._velocity_threshold_pct*100:.0f}bps")
                    conditions_met = False
        if "velocity" not in filters:
            filters["velocity"] = (True, "---", f"disabled")

        # 7. Multi-tick confirmation
        ticks_ok = True
        ticks_count = 0
        if self._multi_tick_confirm_ms > 0 and signal.breakout_above_high and self._above_high_since > 0:
            held_ms = (now - self._above_high_since) * 1000
            ticks_count = int(held_ms / max(self._multi_tick_confirm_ms, 1))
            signal.ticks_above_high = max(ticks_count, 1)
            ticks_ok = held_ms >= self._multi_tick_confirm_ms
            if ticks_ok:
                reasons.append("multi_tick_ok")
                filters["multi_tick"] = (True, f"{held_ms:.0f}ms", f">={self._multi_tick_confirm_ms}ms")
            else:
                reasons.append("multi_tick_wait")
                filters["multi_tick"] = (False, f"{held_ms:.0f}ms", f">={self._multi_tick_confirm_ms}ms")
                conditions_met = False
        if "multi_tick" not in filters:
            filters["multi_tick"] = (True, "---", "disabled")

        # 8. Trade clustering
        cluster_ok = True
        burst = 0
        if self._cluster_window_ms > 0 and self._cluster_burst_count > 0:
            cutoff = now - self._cluster_window_ms / 1000
            recent_trades = [t for t in self._trade_timestamps if t >= cutoff]
            burst = len(recent_trades)
            signal.cluster_burst = burst
            cluster_ok = burst >= self._cluster_burst_count
            if cluster_ok:
                reasons.append("cluster_ok")
                filters["cluster"] = (True, f"{burst}trades", f">={self._cluster_burst_count}")
            else:
                reasons.append("cluster_low")
                filters["cluster"] = (False, f"{burst}trades", f">={self._cluster_burst_count}")
                conditions_met = False
        if "cluster" not in filters:
            filters["cluster"] = (True, "---", "disabled")

        signal.detected = conditions_met
        signal.reason = "|".join(reasons)
        signal.filters = filters

        self._last_signal = signal
        return signal

    @property
    def candle_high(self) -> float:
        return self._candle_high

    @property
    def current_price(self) -> float:
        return self._current_price

    @property
    def last_signal(self) -> BreakoutSignal:
        return self._last_signal
