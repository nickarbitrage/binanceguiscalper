"""Pressure evolution analytics — tracks how pressure behavior evolves over time.

Analyses pressure persistence curves, reclaim acceleration trends,
pressure decay patterns, buildup duration efficiency, and attack quality
to detect strengthening, weakening, exhaustion, and hidden continuation.
"""
from __future__ import annotations

import json
import math
import statistics
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any


@dataclass
class PressureEvolution:
    """Snapshot of current pressure evolution state."""
    trend: str                           # strengthening | weakening | exhaustion | hidden_continuation | neutral
    trend_strength: float                # 0-1 how strong the trend is
    pressure_acceleration: float         # rate of pressure change
    reclaim_acceleration: float          # rate of reclaim speed change
    pressure_decay_rate: float           # how fast pressure decays after peaks
    buildup_efficiency: float            # pressure gained per unit time
    attack_efficiency: float             # pressure per attack
    exhaustion_risk: float               # 0-1 risk of exhaustion
    hidden_continuation_score: float     # 0-1 score for hidden continuation signals
    evolution_quality: float             # overall quality of pressure evolution (0-1)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trend": self.trend,
            "trend_strength": self.trend_strength,
            "pressure_acceleration": self.pressure_acceleration,
            "reclaim_acceleration": self.reclaim_acceleration,
            "pressure_decay_rate": self.pressure_decay_rate,
            "buildup_efficiency": self.buildup_efficiency,
            "attack_efficiency": self.attack_efficiency,
            "exhaustion_risk": self.exhaustion_risk,
            "hidden_continuation_score": self.hidden_continuation_score,
            "evolution_quality": self.evolution_quality,
        }


class PressureEvolutionAnalyzer:
    """Analyses pressure behavior evolution over time to detect state changes.

    Monitors:
    - Pressure persistence curve shape (slope, curvature)
    - Reclaim speed acceleration/deceleration
    - Pressure decay after attacks
    - Buildup duration and efficiency
    - Attack efficiency (pressure gained per attack)
    """

    def __init__(
        self,
        window_short: int = 10,
        window_long: int = 30,
    ) -> None:
        self._pressure_history: deque[float] = deque(maxlen=120)
        self._reclaim_history: deque[float] = deque(maxlen=60)
        self._attack_history: deque[float] = deque(maxlen=60)
        self._confidence_history: deque[float] = deque(maxlen=120)
        self._timestamps: deque[float] = deque(maxlen=120)
        self._window_short = window_short
        self._window_long = window_long
        self._last_evolution: PressureEvolution | None = None
        self._buildup_start: float = 0.0
        self._attack_count: int = 0
        self._peak_pressures: deque[float] = deque(maxlen=10)

    def update(
        self,
        pressure: float,
        reclaim_speed: float,
        attacks: int,
        confidence: float,
    ) -> None:
        """Record a frame of pressure data."""
        now = time.monotonic()
        self._pressure_history.append(pressure)
        self._reclaim_history.append(reclaim_speed)
        self._confidence_history.append(confidence)
        self._timestamps.append(now)

        if attacks > self._attack_count:
            self._attack_count = attacks
            self._attack_history.append(pressure)

        # Track peak pressures (local maxima)
        if len(self._pressure_history) >= 3:
            p_hist = list(self._pressure_history)
            if p_hist[-1] < p_hist[-2] and p_hist[-2] >= p_hist[-3]:
                self._peak_pressures.append(p_hist[-2])

        if self._buildup_start == 0 and pressure > 5:
            self._buildup_start = now

    def analyze(self) -> PressureEvolution:
        """Analyze current pressure evolution and return state."""
        if len(self._pressure_history) < self._window_short:
            return PressureEvolution(
                trend="neutral",
                trend_strength=0.0,
                pressure_acceleration=0.0,
                reclaim_acceleration=0.0,
                pressure_decay_rate=0.0,
                buildup_efficiency=0.0,
                attack_efficiency=0.0,
                exhaustion_risk=0.0,
                hidden_continuation_score=0.0,
                evolution_quality=0.0,
            )

        p_hist = list(self._pressure_history)
        r_hist = list(self._reclaim_history)
        c_hist = list(self._confidence_history)

        # --- Pressure acceleration (velocity of pressure change) ---
        short_p = p_hist[-self._window_short:]
        long_p = p_hist[-self._window_long:] if len(p_hist) >= self._window_long else p_hist
        vel_short = (short_p[-1] - short_p[0]) / max(len(short_p), 1)
        vel_long = (long_p[-1] - long_p[0]) / max(len(long_p), 1)

        # --- Reclaim acceleration ---
        if len(r_hist) >= 5:
            recent_r = r_hist[-5:]
            r_accel = (recent_r[-1] - recent_r[0]) / 5.0
        else:
            r_accel = 0.0

        # --- Pressure decay rate (how fast pressure falls after peaks) ---
        decay_rate = 0.0
        peak_p = list(self._peak_pressures)
        if peak_p:
            recent_peak = peak_p[-1]
            current_p = p_hist[-1]
            if current_p < recent_peak and recent_peak > 0:
                decay_rate = (recent_peak - current_p) / recent_peak
            if len(peak_p) >= 2:
                # Are peaks getting higher?
                peak_trend = (peak_p[-1] - peak_p[-2]) / max(peak_p[-2], 1)
            else:
                peak_trend = 0.0
        else:
            peak_trend = 0.0

        # --- Buildup efficiency ---
        elapsed = time.monotonic() - self._buildup_start if self._buildup_start > 0 else 1
        avg_pressure = statistics.mean(p_hist)
        bu_efficiency = min(avg_pressure / max(elapsed, 1), 1.0)

        # --- Attack efficiency ---
        atk_eff = 0.0
        if self._attack_history and self._attack_count > 0:
            atk_eff = statistics.mean(self._attack_history) / max(self._attack_count, 1)

        # --- Trend detection ---
        if vel_short > 5 and vel_long > 2:
            trend = "strengthening"
            strength = min(abs(vel_short) / 30.0, 1.0)
        elif vel_short < -3 and vel_long < -1:
            trend = "weakening"
            strength = min(abs(vel_short) / 30.0, 1.0)
        elif vel_short < -2 and vel_long > 1:
            trend = "hidden_continuation"
            strength = min(abs(vel_short) / 20.0, 1.0)
        elif vel_short < -5 and peak_trend < 0 and avg_pressure > 40:
            trend = "exhaustion"
            strength = min(abs(vel_short) / 40.0, 1.0)
        else:
            trend = "neutral"
            strength = 0.0

        # --- Exhaustion risk ---
        exhaustion = 0.0
        if decay_rate > 0.3 and vel_short < 0:
            exhaustion = min(decay_rate * 0.5 + abs(vel_short) / 50.0, 1.0)
        if trend == "exhaustion":
            exhaustion = max(exhaustion, 0.5)

        # --- Hidden continuation score ---
        hidden_cont = 0.0
        if vel_short < 0 and vel_long > 0 and decay_rate < 0.3:
            hidden_cont = min(
                abs(vel_short) / 20.0 * 0.3 +
                vel_long / 20.0 * 0.4 +
                (1 - decay_rate) * 0.3,
                1.0,
            )

        # --- Evolution quality ---
        quality = 0.0
        if trend == "strengthening":
            quality = min(
                strength * 0.3 +
                bu_efficiency * 0.2 +
                (1.0 - decay_rate) * 0.3 +
                min(r_accel / 2.0, 1.0) * 0.2,
                1.0,
            )
        elif trend == "hidden_continuation":
            quality = hidden_cont * 0.7 + bu_efficiency * 0.3
        elif trend == "neutral":
            quality = bu_efficiency * 0.5 + (1.0 - decay_rate) * 0.5

        ev = PressureEvolution(
            trend=trend,
            trend_strength=round(strength, 3),
            pressure_acceleration=round(vel_short, 3),
            reclaim_acceleration=round(r_accel, 3),
            pressure_decay_rate=round(decay_rate, 3),
            buildup_efficiency=round(bu_efficiency, 3),
            attack_efficiency=round(atk_eff, 3),
            exhaustion_risk=round(exhaustion, 3),
            hidden_continuation_score=round(hidden_cont, 3),
            evolution_quality=round(quality, 3),
        )
        self._last_evolution = ev
        return ev

    @property
    def last_evolution(self) -> PressureEvolution | None:
        return self._last_evolution

    def reset(self) -> None:
        self._buildup_start = 0.0
        self._attack_count = 0
