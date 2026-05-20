"""False breakout suppression — actively traps fake setups before entry.

Uses false breakout fingerprinter profiles + real-time feature analysis
to suppress confidence when the current setup resembles historical traps.

Replaces passive fingerprinting with active entry suppression.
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
class SuppressionState:
    """Current suppression state for a live setup."""
    trap_confidence: float              # 0-100, how confident this is a trap
    trap_similarity: float              # 0-1 similarity to historical traps
    suppression_factor: float           # 0-1, multiplier on confidence (1 = no suppress)
    dominant_trap_type: str             # name of most similar trap pattern
    suppression_reason: str             # human-readable reason
    similarity_details: dict[str, float]  # per-pattern similarity scores


class FalseBreakoutSuppression:
    """Actively suppresses confidence when trap patterns are detected.

    Combines fingerprinter profiles with live feature analysis
    to reduce entry confidence on trap-like setups.
    """

    # Trap pattern definitions with detection heuristics
    TRAP_PATTERNS = {
        "vertical_spike": {
            "weight": 0.30,
            "features": {
                "velocity_spike": 1.5,
                "pressure_drop": 1.3,
                "thin_liquidity": 1.2,
            },
        },
        "grind_fail": {
            "weight": 0.25,
            "features": {
                "slow_reclaim": 1.4,
                "pressure_decay": 1.3,
                "attack_decrease": 1.1,
            },
        },
        "absorption_trap": {
            "weight": 0.20,
            "features": {
                "ask_stacking": 1.5,
                "no_followthrough": 1.3,
                "delta_stalling": 1.2,
            },
        },
        "low_pressure_spike": {
            "weight": 0.15,
            "features": {
                "low_persistence": 1.5,
                "low_attacks": 1.2,
                "high_velocity": 0.8,
            },
        },
        "delta_divergence": {
            "weight": 0.05,
            "features": {
                "delta_negative": 1.5,
                "price_up": 0.8,
                "bid_weakness": 1.2,
            },
        },
        "liquidity_sweep": {
            "weight": 0.05,
            "features": {
                "depth_collapse": 1.5,
                "spread_widening": 1.3,
                "quick_reversal": 1.2,
            },
        },
    }

    # Decay thresholds
    MINIMUM_SETUP_DURATION = 15.0       # seconds before suppression is active
    MINIMUM_ATTACKS = 2
    MINIMUM_PRESSURE = 15.0

    def __init__(
        self,
        fingerprinter: Any = None,
        export_dir: str = "data/behavioral/suppression",
    ) -> None:
        self._fingerprinter = fingerprinter
        self._state: SuppressionState | None = None
        self._suppression_history: deque[dict] = deque(maxlen=200)
        self._export_dir = Path(export_dir)
        self._export_dir.mkdir(parents=True, exist_ok=True)
        self._setup_start: float = 0.0
        self._last_suppression_snapshot: dict | None = None

    def evaluate(
        self,
        pb_signal: Any = None,
        confidence: float = 0.0,
        historical_trap_similarity: float = 0.0,
        fingerprinter_risk: float = 0.0,
        setup_duration: float = 0.0,
    ) -> SuppressionState:
        """Evaluate current setup and compute suppression state.

        Returns SuppressionState with suppression_factor (0=full suppression,
        1=no suppression). Apply as: adjusted_conf = confidence * suppression_factor.
        """
        # Extract features
        pressure = getattr(pb_signal, 'pressure_persistence', 0)
        attacks = getattr(pb_signal, 'attacks_on_high', 0)
        grind = getattr(pb_signal, 'grind_consistency', 0)
        velocity = getattr(pb_signal, 'score_velocity_1s', 0)
        absorption = getattr(pb_signal, 'absorption_score', 0)
        reclaim = getattr(pb_signal, 'reclaim_speed', 0)
        delta = getattr(pb_signal, 'cumulative_delta_10', 0)
        uptick = getattr(pb_signal, 'uptick_ratio', 0)

        # Compute per-pattern similarity
        pattern_scores: dict[str, float] = {}
        trap_similarity = 0.0

        for pattern_name, pattern_def in self.TRAP_PATTERNS.items():
            score = self._score_pattern(
                pattern_name,
                pattern_def,
                pressure=pressure,
                attacks=attacks,
                grind=grind,
                velocity=velocity,
                absorption=absorption,
                reclaim=reclaim,
                delta=delta,
                uptick_ratio=uptick,
                setup_duration=setup_duration,
            )
            pattern_scores[pattern_name] = score
            trap_similarity = max(trap_similarity, score)

        # Merge with fingerprinter risk and historical similarity
        if fingerprinter_risk > 0:
            trap_similarity = max(trap_similarity, fingerprinter_risk / 100.0)
        if historical_trap_similarity > 0:
            trap_similarity = max(trap_similarity, historical_trap_similarity)

        # Find dominant trap type
        dominant_type = max(pattern_scores, key=pattern_scores.get)
        max_score = pattern_scores[dominant_type]

        # Compute trap confidence (0-100)
        if setup_duration < self.MINIMUM_SETUP_DURATION:
            trap_confidence = 0  # Too early to tell
        elif pressure < self.MINIMUM_PRESSURE and attacks < self.MINIMUM_ATTACKS:
            trap_confidence = 60 + trap_similarity * 30  # Likely noise
        else:
            # Real setup — suppression depends on pattern match quality
            trap_confidence = trap_similarity * 70

        # Suppression factor — how much to reduce confidence
        # If trap_confidence < 30: no suppression
        # If trap_confidence > 70: heavy suppression
        if trap_confidence < 20:
            suppression_factor = 1.0
        elif trap_confidence < 40:
            suppression_factor = 1.0 - (trap_confidence - 20) / 20 * 0.2
        elif trap_confidence < 60:
            suppression_factor = 0.8 - (trap_confidence - 40) / 20 * 0.3
        elif trap_confidence < 80:
            suppression_factor = 0.5 - (trap_confidence - 60) / 20 * 0.3
        else:
            suppression_factor = 0.2 - (trap_confidence - 80) / 20 * 0.15

        suppression_factor = max(0.05, min(1.0, suppression_factor))

        # Reason
        reason = self._build_reason(dominant_type, max_score, trap_confidence)

        state = SuppressionState(
            trap_confidence=round(trap_confidence, 1),
            trap_similarity=round(trap_similarity, 3),
            suppression_factor=round(suppression_factor, 3),
            dominant_trap_type=dominant_type,
            suppression_reason=reason,
            similarity_details=pattern_scores,
        )
        self._state = state
        self._last_suppression_snapshot = {
            "t": time.monotonic(),
            "confidence": confidence,
            "adjusted": round(confidence * suppression_factor, 1),
            **state.__dict__,
        }
        return state

    def _score_pattern(
        self,
        pattern_name: str,
        pattern_def: dict,
        **features: Any,
    ) -> float:
        """Score current setup against a trap pattern (0-1)."""
        score = 0.0
        total_weight = 0.0

        for feat_name, feat_weight in pattern_def.get("features", {}).items():
            if feat_name == "velocity_spike":
                val = min(abs(features.get("velocity", 0)) / 50.0, 1.0) if abs(features.get("velocity", 0)) > 15 else 0
            elif feat_name == "pressure_drop":
                val = 1.0 - min(features.get("pressure", 0) / 100.0, 1.0)
            elif feat_name == "thin_liquidity":
                val = 1.0 - features.get("absorption", 0)
            elif feat_name == "slow_reclaim":
                val = 1.0 - min(features.get("reclaim", 0) / 5.0, 1.0)
            elif feat_name == "pressure_decay":
                val = 1.0 - min(features.get("grind", 0), 1.0)
            elif feat_name == "attack_decrease":
                val = 1.0 - min(features.get("attacks", 0) / 8.0, 1.0)
            elif feat_name == "ask_stacking":
                val = 1.0 - features.get("uptick_ratio", 0.5)
            elif feat_name == "no_followthrough":
                val = 1.0 - min(abs(features.get("velocity", 0)) / 20.0, 1.0)
            elif feat_name == "delta_stalling":
                val = 1.0 - min(abs(features.get("delta", 0)) / 100.0, 1.0)
            elif feat_name == "low_persistence":
                val = 1.0 - min(features.get("pressure", 0) / 100.0, 1.0)
            elif feat_name == "low_attacks":
                val = 1.0 - min(features.get("attacks", 0) / 4.0, 1.0)
            elif feat_name == "high_velocity":
                val = min(abs(features.get("velocity", 0)) / 40.0, 1.0)
            elif feat_name == "delta_negative":
                val = max(0, -features.get("delta", 0) / 50.0) if features.get("delta", 0) < 0 else 0
            elif feat_name == "price_up":
                val = 1.0
            elif feat_name == "bid_weakness":
                val = 1.0 - features.get("uptick_ratio", 0.5)
            elif feat_name == "depth_collapse":
                val = 1.0 - features.get("absorption", 0)
            elif feat_name == "spread_widening":
                val = 1.0 - features.get("grind", 0)
            elif feat_name == "quick_reversal":
                val = 1.0 - min(features.get("setup_duration", 0) / 60.0, 1.0)
            else:
                val = 0.0

            score += val * feat_weight
            total_weight += feat_weight

        if total_weight == 0:
            return 0.0

        normalized = score / total_weight
        return normalized * pattern_def.get("weight", 0.2)

    def _build_reason(self, pattern: str, score: float, confidence: float) -> str:
        if score < 0.3:
            return "No trap pattern detected"
        if confidence < 30:
            return f"Minor {pattern.replace('_', ' ')} signals (score={score:.2f})"
        if confidence < 60:
            reasons = {
                "vertical_spike": "Vertical spike — low persistence, high velocity",
                "grind_fail": "Grind failing — slow reclaim, pressure decaying",
                "absorption_trap": "Absorption trap — ask stacking, no followthrough",
                "low_pressure_spike": "Low pressure spike — insufficient buildup",
                "delta_divergence": "Delta divergence — price up but delta negative",
                "liquidity_sweep": "Liquidity sweep — depth collapse, quick reversal",
            }
            return reasons.get(pattern, f"Trap pattern: {pattern}")
        return f"STRONG {pattern.replace('_', ' ').upper()} — highly suspect setup"

    @property
    def state(self) -> SuppressionState | None:
        return self._state

    def adjusted_confidence(self, raw_confidence: float) -> float:
        """Apply suppression to a raw confidence value."""
        if self._state is None:
            return raw_confidence
        return raw_confidence * self._state.suppression_factor

    def is_trap_likely(self, threshold: float = 50.0) -> bool:
        """Quick check: is the current setup likely a trap?"""
        if self._state is None:
            return False
        return self._state.trap_confidence >= threshold

    def export_suppression_log(self) -> str:
        data = {
            "recent": list(self._suppression_history)[-100:],
            "last_snapshot": self._last_suppression_snapshot,
        }
        path = self._export_dir / "suppression_log.json"
        path.write_text(json.dumps(data, indent=2))
        return str(path)
