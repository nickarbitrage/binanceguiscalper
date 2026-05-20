"""Adaptive confidence model — learns dynamic feature weights from historical outcomes.

Replaces static hand-tuned weights with data-driven adaptive weighting.
Tracks feature-outcome correlations and dynamically adjusts importance.
"""
from __future__ import annotations

import json
import math
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class FeatureWeight:
    """Dynamic weight for a single behavioral feature."""
    name: str
    weight: float = 1.0        # current adaptive weight
    base_weight: float = 1.0   # default weight
    correlation: float = 0.0   # rolling correlation with successful outcomes
    success_count: int = 0
    fail_count: int = 0
    learning_rate: float = 0.05

    def update(self, feature_value: float, was_successful: bool) -> None:
        """Update weight based on feature value and outcome."""
        if was_successful:
            self.success_count += 1
            delta = feature_value * self.learning_rate
        else:
            self.fail_count += 1
            delta = -feature_value * self.learning_rate * 0.5

        self.weight = max(0.1, min(5.0, self.weight + delta))
        total = self.success_count + self.fail_count
        if total > 10:
            success_rate = self.success_count / total
            self.correlation = (self.correlation * 0.95) + (success_rate - 0.5) * 0.05

    @property
    def confidence(self) -> float:
        """How confident we are in this weight (0-1)."""
        total = self.success_count + self.fail_count
        return min(1.0, total / 50.0)


class AdaptiveConfidenceModel:
    """Dynamic confidence model that learns from breakout outcomes.

    Maintains per-feature adaptive weights based on historical
    correlation with successful breakout outcomes.
    """

    FEATURES = [
        "pressure_persistence",
        "grind_consistency",
        "reclaim_speed",
        "attacks_on_high",
        "absorption_score",
        "weak_pullback_score",
        "uptick_ratio",
        "score_velocity",
        "tps_multiplier",
        "buy_ratio_delta",
        "imbalance_strength",
    ]

    def __init__(self, export_dir: str = "data/behavioral/adaptive") -> None:
        self._features: dict[str, FeatureWeight] = {}
        for name in self.FEATURES:
            base = {
                "pressure_persistence": 3.0,
                "grind_consistency": 1.5,
                "reclaim_speed": 1.2,
                "attacks_on_high": 2.0,
                "absorption_score": 0.8,
                "weak_pullback_score": 0.6,
                "uptick_ratio": 0.5,
                "score_velocity": 1.1,
                "tps_multiplier": 1.0,
                "buy_ratio_delta": 0.4,
                "imbalance_strength": 0.3,
            }.get(name, 1.0)
            self._features[name] = FeatureWeight(name=name, weight=base, base_weight=base)

        self._export_dir = Path(export_dir)
        self._export_dir.mkdir(parents=True, exist_ok=True)
        self._total_outcomes: int = 0
        self._successful: int = 0
        self._calibration_curve: deque[tuple[float, float]] = deque(maxlen=500)
        self._last_update: float = 0.0

    # ------------------------------------------------------------------
    # Weight access
    # ------------------------------------------------------------------
    def get_weight(self, feature_name: str) -> float:
        fw = self._features.get(feature_name)
        return fw.weight if fw else 1.0

    def get_all_weights(self) -> dict[str, float]:
        return {n: fw.weight for n, fw in self._features.items()}

    def get_all_correlations(self) -> dict[str, float]:
        return {n: fw.correlation for n, fw in self._features.items()}

    # ------------------------------------------------------------------
    # Confidence computation
    # ------------------------------------------------------------------
    def compute_confidence(self, feature_values: dict[str, float]) -> float:
        """Compute adaptive confidence from feature values and learned weights.

        Returns confidence calibrated to 0-100.
        """
        raw = 0.0
        total_weight = 0.0
        for name, value in feature_values.items():
            fw = self._features.get(name)
            if fw is None or value <= 0:
                continue
            raw += value * fw.weight
            total_weight += fw.weight

        if total_weight == 0:
            return 0.0

        # Normalize: feature values are 0-1 range, weights sum ~8-15
        # Multiply by 100 to scale to 0-100 range
        normalized = raw / total_weight * 100.0

        # Apply calibration curve
        calibrated = self._apply_calibration(normalized)
        return max(0, min(100, calibrated))

    def _apply_calibration(self, raw_score: float) -> float:
        """Apply learned calibration from historical outcomes.

        If historically a score of 50 led to 60% success rate,
        calibrate accordingly.
        """
        if len(self._calibration_curve) < 20:
            return raw_score

        # Find nearest calibration point
        nearest_val = None
        nearest_dist = float("inf")
        for score, success_rate in self._calibration_curve:
            dist = abs(raw_score - score)
            if dist < nearest_dist:
                nearest_dist = dist
                nearest_val = success_rate

        if nearest_val is not None:
            # Boost if success rate is high, reduce if low
            adjustment = (nearest_val - 0.5) * 10.0
            return raw_score + adjustment
        return raw_score

    # ------------------------------------------------------------------
    # Learning
    # ------------------------------------------------------------------
    def record_outcome(
        self,
        feature_values: dict[str, float],
        was_successful: bool,
        confidence_before: float = 0.0,
    ) -> None:
        """Record a breakout outcome and update feature weights."""
        self._total_outcomes += 1
        if was_successful:
            self._successful += 1

        for name, value in feature_values.items():
            fw = self._features.get(name)
            if fw is not None:
                fw.update(value, was_successful)

        # Calibration curve
        if confidence_before > 0:
            bucket = round(confidence_before / 10.0) * 10
            self._calibration_curve.append((bucket, self.current_winrate))

        self._last_update = time.monotonic()

    @property
    def current_winrate(self) -> float:
        return self._successful / max(self._total_outcomes, 1)

    @property
    def total_outcomes(self) -> int:
        return self._total_outcomes

    # ------------------------------------------------------------------
    # Feature vector extraction
    # ------------------------------------------------------------------
    def extract_features(
        self,
        pressure: float,
        grind: float,
        reclaim_speed: float,
        attacks: int,
        absorption: float,
        weak_pullback: float,
        uptick_ratio: float,
        score_vel: float,
        tps_mult: float,
        buy_ratio: float,
        imbalance: float,
    ) -> dict[str, float]:
        """Normalize raw metrics into 0-1 feature values."""
        return {
            "pressure_persistence": min(pressure / 100.0, 1.0),
            "grind_consistency": min(grind, 1.0),
            "reclaim_speed": min(reclaim_speed / 2.0, 1.0),
            "attacks_on_high": min(attacks / 8.0, 1.0),
            "absorption_score": min(absorption, 1.0),
            "weak_pullback_score": min(weak_pullback, 1.0),
            "uptick_ratio": min(uptick_ratio, 1.0),
            "score_velocity": min(abs(score_vel) / 30.0, 1.0),
            "tps_multiplier": min(tps_mult / 3.0, 1.0),
            "buy_ratio_delta": min(max(buy_ratio - 0.5, 0) / 0.5, 1.0),
            "imbalance_strength": min(abs(imbalance), 1.0),
        }

    def compute_from_pb_signal(self, pb_signal: Any) -> float:
        """Convenience: compute adaptive confidence from PreBreakoutSignal."""
        features = self.extract_features(
            pressure=getattr(pb_signal, 'pressure_persistence', 0),
            grind=getattr(pb_signal, 'grind_consistency', 0),
            reclaim_speed=getattr(pb_signal, 'reclaim_speed', 0),
            attacks=getattr(pb_signal, 'attacks_on_high', 0),
            absorption=getattr(pb_signal, 'absorption_score', 0),
            weak_pullback=getattr(pb_signal, 'weak_pullback_score', 0),
            uptick_ratio=getattr(pb_signal, 'uptick_ratio', 0),
            score_vel=getattr(pb_signal, 'score_velocity_1s', 0),
            tps_mult=getattr(pb_signal, 'tps_multiplier', 0),
            buy_ratio=getattr(pb_signal, 'buy_ratio', 0.5),
            imbalance=getattr(pb_signal, 'imbalance_10', 0),
        )
        return self.compute_confidence(features)

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    def export_weights(self) -> str:
        data = {
            name: {
                "weight": fw.weight,
                "base_weight": fw.base_weight,
                "correlation": fw.correlation,
                "success_count": fw.success_count,
                "fail_count": fw.fail_count,
                "confidence": fw.confidence,
            }
            for name, fw in self._features.items()
        }
        data["_meta"] = {
            "total_outcomes": self._total_outcomes,
            "successful": self._successful,
            "winrate": self.current_winrate,
            "last_update": self._last_update,
        }
        path = self._export_dir / "adaptive_weights.json"
        path.write_text(json.dumps(data, indent=2))
        return str(path)

    def summary(self) -> dict[str, Any]:
        return {
            "total_outcomes": self._total_outcomes,
            "successful": self._successful,
            "winrate": f"{self.current_winrate:.1%}",
            "top_features": sorted(
                [(n, fw.weight, fw.correlation) for n, fw in self._features.items()],
                key=lambda x: x[1], reverse=True,
            )[:5],
        }
