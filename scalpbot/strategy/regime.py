"""Market regime detection — trend, chop, squeeze, panic, exhaustion."""
from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field


@dataclass
class RegimeMetrics:
    regime: str = "neutral"
    trend_strength: float = 0.0
    chop_score: float = 0.0
    squeeze_score: float = 0.0
    panic_score: float = 0.0
    exhaustion_score: float = 0.0
    momentum: float = 0.0
    volatility: float = 0.0
    avg_volatility: float = 0.0
    volatility_ratio: float = 0.0
    direction: str = "neutral"
    adapted_threshold: float = 30.0
    description: str = ""


class RegimeDetector:
    """Detects market regime from price, delta, tape, and spread data.

    Regimes:
    - trend: directional momentum, low chop
    - chop: sideways, high mean reversion
    - squeeze: low volatility contraction
    - panic: high velocity, extreme delta, wide spreads
    - exhaustion: fading momentum after trend
    - momentum_continuation: strong directional follow-through
    """

    def __init__(self, window_sec: float = 60.0) -> None:
        self._prices: deque[float] = deque(maxlen=500)
        self._timestamps: deque[float] = deque(maxlen=500)
        self._delta_ratios: deque[float] = deque(maxlen=100)
        self._spreads: deque[float] = deque(maxlen=100)
        self._volumes: deque[float] = deque(maxlen=100)
        self._window_sec = window_sec
        self._last_regime = RegimeMetrics()

    def on_price(self, price: float) -> None:
        now = time.monotonic()
        self._prices.append(price)
        self._timestamps.append(now)
        cutoff = now - self._window_sec
        while self._timestamps and self._timestamps[0] < cutoff:
            self._timestamps.popleft()
            self._prices.popleft()

    def on_delta_ratio(self, ratio: float) -> None:
        self._delta_ratios.append(ratio)

    def on_spread(self, spread_bps: float) -> None:
        self._spreads.append(spread_bps)

    def on_volume(self, vps: float) -> None:
        self._volumes.append(vps)

    @property
    def metrics(self) -> RegimeMetrics:
        return self._last_regime

    def evaluate(
        self,
        delta_ratio_15s: float,
        tape_tps: float,
        tape_baseline_tps: float,
        tape_burst: bool,
        spread_bps: float,
        buy_pressure: float,
    ) -> RegimeMetrics:
        m = RegimeMetrics()

        # Price-based analysis
        prices = list(self._prices)
        if len(prices) < 10:
            m.regime = "neutral"
            self._last_regime = m
            return m

        # Volatility: std of price returns
        returns = []
        for i in range(1, len(prices)):
            prev = prices[i - 1]
            if prev > 0:
                returns.append((prices[i] - prev) / prev)
        if returns:
            mean_r = sum(returns) / len(returns)
            variance = sum((r - mean_r) ** 2 for r in returns) / len(returns)
            m.volatility = math.sqrt(variance) * 10000  # in bps
            m.avg_volatility = self._avg_volatility
            m.volatility_ratio = m.volatility / max(m.avg_volatility, 0.001)

        # Momentum: slope of price over window
        if len(prices) >= 10:
            half = len(prices) // 2
            first_half = prices[:half]
            second_half = prices[half:]
            if first_half and second_half:
                avg_first = sum(first_half) / len(first_half)
                avg_second = sum(second_half) / len(second_half)
                m.momentum = (avg_second - avg_first) / max(avg_first, 1e-12) * 10000  # bps

        # Trend strength: directionality of price moves
        if len(returns) >= 20:
            pos_moves = sum(1 for r in returns[-20:] if r > 0)
            neg_moves = sum(1 for r in returns[-20:] if r < 0)
            m.trend_strength = abs(pos_moves - neg_moves) / 20.0 * 100.0

        # Chop score: high frequency of direction changes
        if len(returns) >= 15:
            changes = sum(1 for i in range(1, len(returns[-15:])) if (returns[-15:][i] > 0) != (returns[-15:][i - 1] > 0))
            m.chop_score = changes / 14.0 * 100.0 if changes > 0 else 0

        # Squeeze: volatility contraction
        if m.avg_volatility > 0 and m.volatility < m.avg_volatility * 0.6:
            m.squeeze_score = (1 - m.volatility / max(m.avg_volatility, 0.001)) * 100

        # Panic: extreme velocity, large delta, wide spread
        panic_factors = 0
        if tape_tps > tape_baseline_tps * 3.0 and tape_baseline_tps > 0:
            panic_factors += 1
        if abs(delta_ratio_15s) > 0.5:
            panic_factors += 1
        if spread_bps > 10.0:
            panic_factors += 1
        if tape_burst:
            panic_factors += 1
        m.panic_score = panic_factors * 25.0

        # Exhaustion: fading delta, dropping volume after strong move
        if len(self._delta_ratios) >= 10:
            recent_dr = list(self._delta_ratios)[-10:]
            old_dr = list(self._delta_ratios)[-20:-10]
            if old_dr and recent_dr:
                avg_old = sum(abs(d) for d in old_dr) / len(old_dr)
                avg_recent = sum(abs(d) for d in recent_dr) / len(recent_dr)
                if avg_old > 0.3 and avg_recent < avg_old * 0.5:
                    m.exhaustion_score = 50.0

        if len(self._volumes) >= 10:
            recent_v = list(self._volumes)[-10:]
            old_v = list(self._volumes)[-20:-10]
            if old_v and recent_v:
                avg_old_v = sum(old_v) / len(old_v)
                avg_recent_v = sum(recent_v) / len(recent_v)
                if avg_old_v > 0 and avg_recent_v < avg_old_v * 0.4 and abs(m.momentum) > 5:
                    m.exhaustion_score += 30.0

        # Direction
        m.direction = "up" if delta_ratio_15s > 0.1 or m.momentum > 2 else "down" if delta_ratio_15s < -0.1 or m.momentum < -2 else "neutral"

        # Regime classification
        if m.panic_score >= 50 and m.trend_strength > 30:
            m.regime = "panic"
            m.description = "High velocity panic move"
            m.adapted_threshold = 20.0
        elif m.exhaustion_score >= 40:
            m.regime = "exhaustion"
            m.description = "Fading momentum after trend"
            m.adapted_threshold = 40.0
        elif m.momentum > 5 and m.trend_strength > 40 and m.chop_score < 40:
            m.regime = "momentum_continuation"
            m.description = "Strong directional follow-through"
            m.adapted_threshold = 25.0
        elif m.squeeze_score >= 50:
            m.regime = "squeeze"
            m.description = "Volatility contraction — breakout imminent"
            m.adapted_threshold = 20.0
        elif m.chop_score >= 60:
            m.regime = "chop"
            m.description = "Sideways chop — tighter entries"
            m.adapted_threshold = 45.0
        elif m.trend_strength > 40:
            m.regime = "trend"
            m.description = "Directional trend"
            m.adapted_threshold = 25.0
        else:
            m.regime = "neutral"
            m.description = "No clear regime"
            m.adapted_threshold = 30.0

        # Update rolling average volatility
        self._avg_volatility = self._avg_volatility * 0.95 + m.volatility * 0.05 if hasattr(self, '_avg_volatility') else m.volatility

        self._last_regime = m
        return m

    def _get_avg_volatility(self) -> float:
        return getattr(self, '_avg_volatility', 0.0)

    _avg_volatility: float = 0.0
