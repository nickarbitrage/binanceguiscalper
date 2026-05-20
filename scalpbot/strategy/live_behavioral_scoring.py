"""Live behavioral scoring — continuous evolution score with noise-resistant smoothing.

Replaces static score display with a dynamic behavioral evolution score
that tracks confidence trend, pressure trend, reclaim acceleration,
buildup persistence, attack quality, and liquidity stability.

No hard resets — score evolves smoothly with exponential smoothing.
"""
from __future__ import annotations

import json
import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any


@dataclass
class EvolutionScore:
    """Current evolution score with components."""
    overall: float               # 0-100 combined
    confidence_trend: float       # -1 to 1
    pressure_trend: float         # -1 to 1
    reclaim_acceleration: float   # -1 to 1
    buildup_persistence: float    # 0-1
    attack_quality: float         # 0-1
    liquidity_stability: float    # 0-1
    velocity_quality: float       # 0-1
    is_improving: bool           # overall direction
    improvement_rate: float      # rate of change (positive = improving)

    def to_dict(self) -> dict[str, Any]:
        return {
            "overall": round(self.overall, 1),
            "confidence_trend": round(self.confidence_trend, 3),
            "pressure_trend": round(self.pressure_trend, 3),
            "reclaim_acceleration": round(self.reclaim_acceleration, 3),
            "buildup_persistence": round(self.buildup_persistence, 3),
            "attack_quality": round(self.attack_quality, 3),
            "liquidity_stability": round(self.liquidity_stability, 3),
            "velocity_quality": round(self.velocity_quality, 3),
            "is_improving": self.is_improving,
            "improvement_rate": round(self.improvement_rate, 3),
        }


@dataclass
class ComponentTracker:
    """Smoothly tracked component with exponential moving average."""
    value: float = 0.0
    smooth_value: float = 0.0
    velocity: float = 0.0
    alpha: float = 0.15           # smoothing factor
    vel_alpha: float = 0.10       # velocity smoothing

    def update(self, raw: float) -> float:
        self.velocity = (raw - self.smooth_value) * self.vel_alpha + self.velocity * (1 - self.vel_alpha)
        self.smooth_value = raw * self.alpha + self.smooth_value * (1 - self.alpha)
        self.value = raw
        return self.smooth_value


class LiveBehavioralScorer:
    """Continuous behavioral evolution scorer.

    Tracks multiple behavioral dimensions with exponential smoothing.
    No hard resets — score decays gracefully when activity stops.
    """

    def __init__(self) -> None:
        # Tracked components with smoothing
        self._confidence_trend = ComponentTracker(alpha=0.12)
        self._pressure_trend = ComponentTracker(alpha=0.10)
        self._reclaim_accel = ComponentTracker(alpha=0.15)
        self._buildup_persistence = ComponentTracker(alpha=0.08)
        self._attack_quality = ComponentTracker(alpha=0.12)
        self._liquidity_stability = ComponentTracker(alpha=0.10)
        self._velocity_quality = ComponentTracker(alpha=0.15)

        self._overall: ComponentTracker = ComponentTracker(alpha=0.10)
        self._last_raw_score: float = 0.0
        self._last_score_time: float = 0.0
        self._active: bool = False
        self._score_history: deque[float] = deque(maxlen=200)
        self._frame_count: int = 0

    def update(self, **kwargs: float) -> EvolutionScore:
        """Update with latest behavioral metrics.

        Accepts: confidence, pressure, reclaim_speed, attacks,
                 absorption, uptick_ratio, velocity, setup_duration.
        """
        now = time.monotonic()
        self._frame_count += 1

        confidence = kwargs.get("confidence", 0)
        pressure = kwargs.get("pressure", 0)
        reclaim = kwargs.get("reclaim_speed", 0)
        attacks = kwargs.get("attacks", 0)
        absorption = kwargs.get("absorption", 0.5)
        uptick = kwargs.get("uptick_ratio", 0.5)
        velocity = kwargs.get("velocity", 0)
        duration = kwargs.get("setup_duration", 0)

        # Update components
        conf_norm = max(-1, min(1, (confidence - 50) / 50.0))
        pressure_norm = max(-1, min(1, (pressure - 30) / 70.0))
        reclaim_norm = max(-1, min(1, (reclaim - 1) / 4.0))
        persistence = min(1.0, pressure / 100.0 * (1 - math.exp(-duration / 30)))
        attack_q = min(1.0, attacks / 8.0 * (1 - math.exp(-duration / 20)))
        stability = min(1.0, absorption * 0.5 + uptick * 0.3 + 0.2)
        vel_q = min(1.0, abs(velocity) / 30.0)

        self._confidence_trend.update(conf_norm)
        self._pressure_trend.update(pressure_norm)
        self._reclaim_accel.update(reclaim_norm)
        self._buildup_persistence.update(persistence)
        self._attack_quality.update(attack_q)
        self._liquidity_stability.update(stability)
        self._velocity_quality.update(vel_q)

        # Compute overall score (0-100)
        raw = (
            max(0, self._confidence_trend.smooth_value + 1) * 15 +
            max(0, self._pressure_trend.smooth_value + 1) * 15 +
            max(0, self._reclaim_accel.smooth_value + 1) * 10 +
            self._buildup_persistence.smooth_value * 20 +
            self._attack_quality.smooth_value * 15 +
            self._liquidity_stability.smooth_value * 10 +
            self._velocity_quality.smooth_value * 15
        )
        self._overall.update(raw)
        self._score_history.append(self._overall.smooth_value)

        # Decay if inactive
        elapsed = now - self._last_score_time if self._last_score_time > 0 else 0
        if elapsed > 2.0 and self._active:
            decay = min(elapsed / 10.0, 1.0)
            self._overall.smooth_value *= (1 - decay * 0.1)

        self._active = True
        self._last_score_time = now
        self._last_raw_score = raw

        return EvolutionScore(
            overall=round(self._overall.smooth_value, 1),
            confidence_trend=round(self._confidence_trend.velocity, 3),
            pressure_trend=round(self._pressure_trend.velocity, 3),
            reclaim_acceleration=round(self._reclaim_accel.smooth_value, 3),
            buildup_persistence=round(self._buildup_persistence.smooth_value, 3),
            attack_quality=round(self._attack_quality.smooth_value, 3),
            liquidity_stability=round(self._liquidity_stability.smooth_value, 3),
            velocity_quality=round(self._velocity_quality.smooth_value, 3),
            is_improving=self._overall.velocity > 0,
            improvement_rate=round(self._overall.velocity, 3),
        )

    @property
    def current_score(self) -> float:
        return self._overall.smooth_value if self._active else 0.0

    @property
    def historical_scores(self) -> list[float]:
        return list(self._score_history)

    def reset(self) -> None:
        self._confidence_trend = ComponentTracker(alpha=0.12)
        self._pressure_trend = ComponentTracker(alpha=0.10)
        self._reclaim_accel = ComponentTracker(alpha=0.15)
        self._buildup_persistence = ComponentTracker(alpha=0.08)
        self._attack_quality = ComponentTracker(alpha=0.12)
        self._liquidity_stability = ComponentTracker(alpha=0.10)
        self._velocity_quality = ComponentTracker(alpha=0.15)
        self._overall = ComponentTracker(alpha=0.10)
        self._active = False
        self._score_history.clear()
