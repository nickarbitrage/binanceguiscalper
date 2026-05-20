"""Setup quality predictor — probabilistic pre-entry breakout quality estimation.

Estimates breakout QUALITY before entry using:
- Historical similarity matching
- Confidence velocity and acceleration profile
- Pressure persistence reliability
- False breakout risk from fingerprinter
- Sequence structure maturity
"""
from __future__ import annotations

import json
import math
import statistics
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class SetupQuality:
    """Probabilistic breakout quality estimate before entry."""
    breakout_quality_score: float        # 0-100 overall quality
    expected_followthrough: float        # expected continuation (0-1)
    fake_breakout_risk: float            # 0-100 risk of fakeout
    continuation_probability: float      # 0-1 probability of trend continuation
    expected_retrace_depth: float        # expected pullback depth (0-1, % of move)
    historical_similarity: float         # match quality to historical successes (0-1)
    trap_similarity: float               # match quality to historical traps (0-1)
    confidence_velocity_quality: float   # quality of confidence acceleration (0-1)
    buildup_maturity: float              # how mature the buildup is (0-1)
    score_components: dict[str, float]   # breakdown of individual scores


class SetupQualityPredictor:
    """Probabilistic setup quality evaluator.

    Combines adaptive confidence, historical similarity, false breakout
    risk, and pressure evolution into a pre-entry quality estimate.
    """

    def __init__(
        self,
        export_dir: str = "data/behavioral/quality_predictions",
    ) -> None:
        self._predictions: deque[dict[str, Any]] = deque(maxlen=500)
        self._calibration: dict[str, Any] = {
            "overconfident_count": 0,
            "underconfident_count": 0,
            "total_predictions": 0,
            "accuracy": 0.0,
        }
        self._export_dir = Path(export_dir)
        self._export_dir.mkdir(parents=True, exist_ok=True)

    def predict(
        self,
        pb_signal: Any = None,
        adaptive_confidence: float = 0.0,
        confidence_curve: list[float] | None = None,
        pressure_curve: list[float] | None = None,
        historical_match: float = 0.0,
        trap_risk: float = 0.0,
        setup_duration: float = 0.0,
        event_count: int = 0,
    ) -> SetupQuality:
        """Estimate breakout quality from current setup metrics.

        Uses multiple signals to produce a probabilistic quality score.
        """
        # --- Component scores (all 0-1) ---

        # 1. Confidence quality — based on level and velocity
        conf_quality = adaptive_confidence / 100.0

        # 2. Confidence velocity quality — fast sustained rise is bullish
        vel_quality = 0.5
        if confidence_curve and len(confidence_curve) >= 3:
            recent = confidence_curve[-3:]
            slope = (recent[-1] - recent[0]) / max(len(recent), 1)
            vel_quality = min(1.0, max(0, slope / 15.0))

        # 3. Pressure stability — consistent pressure is better than spiky
        pressure_stability = 0.5
        if pressure_curve and len(pressure_curve) >= 5:
            recent_p = pressure_curve[-5:]
            mean_p = statistics.mean(recent_p)
            if mean_p > 0:
                cv = statistics.stdev(recent_p) / mean_p
                pressure_stability = max(0, min(1, 1.0 - cv))
            else:
                pressure_stability = 0.3

        # 4. Historical similarity adjustment
        hist_boost = (historical_match - 0.5) * 0.3

        # 5. Trap risk suppression
        trap_penalty = trap_risk / 100.0 * 0.4

        # 6. Buildup maturity
        maturity = min(1.0, max(0.1, setup_duration / 120.0))
        if event_count >= 4:
            maturity = min(1.0, maturity + 0.2)

        # --- Composite quality ---
        raw_quality = (
            conf_quality * 0.25 +
            vel_quality * 0.20 +
            pressure_stability * 0.15 +
            hist_boost +
            maturity * 0.10
        ) - trap_penalty

        breakout_quality = max(0, min(100, raw_quality * 100))

        # --- Derived estimates ---
        fake_breakout_risk = max(0, min(100,
            30 * (1 - pressure_stability) +
            30 * trap_risk / 100.0 +
            20 * (1 - vel_quality) +
            20 * (1 - conf_quality)
        ))

        cont_prob = max(0, min(1,
            conf_quality * 0.30 +
            vel_quality * 0.25 +
            pressure_stability * 0.20 +
            hist_boost +
            maturity * 0.10 -
            trap_penalty * 0.5
        ))

        followthrough = max(0, min(1,
            cont_prob * 0.7 +
            vel_quality * 0.3
        ))

        retrace_depth = max(0, min(1,
            0.1 +
            0.4 * (1 - pressure_stability) +
            0.2 * (1 - vel_quality) +
            0.2 * trap_risk / 100.0 +
            0.1 * (1 - maturity)
        ))

        quality = SetupQuality(
            breakout_quality_score=round(breakout_quality, 1),
            expected_followthrough=round(followthrough, 3),
            fake_breakout_risk=round(fake_breakout_risk, 1),
            continuation_probability=round(cont_prob, 3),
            expected_retrace_depth=round(retrace_depth, 3),
            historical_similarity=round(historical_match, 3),
            trap_similarity=round(trap_risk / 100.0, 3),
            confidence_velocity_quality=round(vel_quality, 3),
            buildup_maturity=round(maturity, 3),
            score_components={
                "conf_quality": round(conf_quality, 3),
                "vel_quality": round(vel_quality, 3),
                "pressure_stability": round(pressure_stability, 3),
                "hist_boost": round(hist_boost, 3),
                "maturity": round(maturity, 3),
                "trap_penalty": round(trap_penalty, 3),
            },
        )
        return quality

    def record_actual_outcome(
        self,
        prediction: SetupQuality,
        was_successful: bool,
    ) -> None:
        """Record actual outcome to calibrate future predictions."""
        self._calibration["total_predictions"] += 1

        pred_quality = prediction.breakout_quality_score / 100.0
        pred_cont = prediction.continuation_probability

        # Calibrate — was the prediction accurate?
        if was_successful and pred_quality > 0.6:
            self._calibration["underconfident_count"] += 1
        elif not was_successful and pred_quality < 0.4:
            self._calibration["overconfident_count"] += 1

        total = self._calibration["total_predictions"]
        correct = total - (
            self._calibration["overconfident_count"] +
            self._calibration["underconfident_count"]
        )
        self._calibration["accuracy"] = correct / max(total, 1)

        # Store prediction record
        record = {
            "predicted_quality": prediction.breakout_quality_score,
            "predicted_continuation": prediction.continuation_probability,
            "predicted_fake_risk": prediction.fake_breakout_risk,
            "was_successful": was_successful,
            "accuracy_delta": pred_quality - (1.0 if was_successful else 0.0),
        }
        self._predictions.append(record)

    @property
    def prediction_accuracy(self) -> float:
        return self._calibration["accuracy"]

    def export_predictions(self) -> str:
        data = {
            "calibration": self._calibration,
            "recent_predictions": list(self._predictions)[-100:],
        }
        path = self._export_dir / "quality_predictions.json"
        path.write_text(json.dumps(data, indent=2))
        return str(path)
