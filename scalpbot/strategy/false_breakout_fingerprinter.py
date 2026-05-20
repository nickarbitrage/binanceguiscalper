"""False breakout fingerprinting — learns behavioral signatures of traps.

Builds profiles from failed breakouts to identify trap behavior early.
Uses weighted similarity scoring against known false breakout patterns.
"""
from __future__ import annotations

import json
import time
from collections import deque
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any


@dataclass
class FalseBreakoutProfile:
    """Signature profile of a false breakout event."""
    timestamp: float = 0.0
    symbol: str = ""

    # Pre-breakout metrics
    avg_pressure_before: float = 0.0
    avg_confidence_before: float = 0.0
    attacks_before: int = 0
    reclaim_speed_before: float = 0.0
    grind_consistency_before: float = 0.0
    absorption_before: float = 0.0
    score_velocity_before: float = 0.0

    # Breakout failure metrics
    rejection_depth_pct: float = 0.0       # how far price fell back
    rejection_speed: float = 0.0            # how fast it fell
    reclaim_attempted: bool = False
    reclaim_failed: bool = False
    delta_collapse: float = 0.0            # delta_15s drop
    tps_collapse: float = 0.0              # tps multiplier drop
    imbalance_reversal: float = 0.0        # how fast imbalance flipped
    liquidity_collapse: bool = False       # bid volume disappeared

    # Classification
    pattern_type: str = "unknown"           # vertical_spike, grind_fail, absorption_trap, etc.
    severity: float = 0.0                  # 0-1 how clearly defined the trap was

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class FalseBreakoutFingerprinter:
    """Detects, fingerprints, and classifies false breakout events.

    Maintains a library of known trap patterns and scores current
    setups against them for early warning.
    """

    PATTERN_TYPES = {
        "vertical_spike": "Price spiked through high with no grind, immediately rejected",
        "grind_fail": "Staircase grind broke down, no acceleration at breakout",
        "absorption_trap": "Price absorbed selling then failed to continue upward",
        "liquidity_sweep": "Stop hunt above high, immediate reversal",
        "low_pressure_spike": "Sudden confidence spike with no pressure buildup",
        "delta_divergence": "Price up, delta negative — fake breakout",
    }

    def __init__(self, max_profiles: int = 500, export_dir: str = "data/behavioral/profiles") -> None:
        self._current_profile: FalseBreakoutProfile | None = None
        self._profiles: deque[FalseBreakoutProfile] = deque(maxlen=max_profiles)
        self._export_dir = Path(export_dir)
        self._export_dir.mkdir(parents=True, exist_ok=True)

        # Pre-breakout metric buffers for profile building
        self._pressure_buffer: deque[float] = deque(maxlen=10)
        self._confidence_buffer: deque[float] = deque(maxlen=10)
        self._score_vel_buffer: deque[float] = deque(maxlen=10)
        self._delta_buffer: deque[float] = deque(maxlen=5)

        # False breakout scores for current setup
        self._is_monitoring: bool = False
        self._monitor_start_time: float = 0.0
        self._price_at_monitor_start: float = 0.0

        # Symbol tracking
        self._symbol: str = ""

    def set_symbol(self, symbol: str) -> None:
        self._symbol = symbol

    # ------------------------------------------------------------------
    # Monitoring lifecycle
    # ------------------------------------------------------------------
    def start_monitoring(self, price: float, pressure: float, confidence: float) -> None:
        """Begin monitoring a setup for potential false breakout."""
        self._is_monitoring = True
        self._monitor_start_time = time.monotonic()
        self._price_at_monitor_start = price
        self._pressure_buffer.clear()
        self._confidence_buffer.clear()
        self._score_vel_buffer.clear()
        self._delta_buffer.clear()
        self.record_frame(pressure, confidence, 0, 0, 0.5)

    def stop_monitoring(self) -> None:
        self._is_monitoring = False
        self._current_profile = None

    @property
    def is_monitoring(self) -> bool:
        return self._is_monitoring

    # ------------------------------------------------------------------
    # Frame recording
    # ------------------------------------------------------------------
    def record_frame(
        self,
        pressure: float,
        confidence: float,
        score_velocity: float,
        delta_15s: float,
        buy_ratio: float,
    ) -> None:
        """Record a frame of pre-breakout or breakout metrics."""
        self._pressure_buffer.append(pressure)
        self._confidence_buffer.append(confidence)
        self._score_vel_buffer.append(score_velocity)
        self._delta_buffer.append(delta_15s)

    # ------------------------------------------------------------------
    # Fingerprint creation
    # ------------------------------------------------------------------
    def create_profile(
        self,
        price_before: float,
        price_after: float,
        confidence_before: float,
        pressure_before: float,
        attacks: int,
        reclaim_speed: float,
        grind_consistency: float,
        absorption: float,
        score_velocity: float,
        delta_before: float,
        delta_after: float,
        tps_before: float,
        tps_after: float,
        imbalance_before: float,
        imbalance_after: float,
        bid_vol_before: float,
        bid_vol_after: float,
        reclaim_attempted: bool,
        reclaim_succeeded: bool,
    ) -> FalseBreakoutProfile:
        """Build a false breakout profile from before/after metrics."""
        rejection_depth = abs(price_after - price_before) / max(price_before, 1e-12) * 100
        rejection_speed_val = rejection_depth / max(time.monotonic() - self._monitor_start_time, 0.001)

        profile = FalseBreakoutProfile(
            timestamp=time.monotonic(),
            symbol=self._symbol,
            avg_pressure_before=pressure_before,
            avg_confidence_before=confidence_before,
            attacks_before=attacks,
            reclaim_speed_before=reclaim_speed,
            grind_consistency_before=grind_consistency,
            absorption_before=absorption,
            score_velocity_before=score_velocity,
            rejection_depth_pct=rejection_depth,
            rejection_speed=rejection_speed_val,
            reclaim_attempted=reclaim_attempted,
            reclaim_failed=not reclaim_succeeded,
            delta_collapse=delta_before - delta_after,
            tps_collapse=tps_before - tps_after,
            imbalance_reversal=imbalance_before - imbalance_after,
            liquidity_collapse=bid_vol_after < bid_vol_before * 0.5,
        )

        # Classify pattern type
        profile.pattern_type = self._classify_pattern(profile)
        profile.severity = self._compute_severity(profile)
        self._current_profile = profile
        self._profiles.append(profile)
        return profile

    # ------------------------------------------------------------------
    # Real-time false breakout scoring
    # ------------------------------------------------------------------
    def evaluate_false_breakout_risk(
        self,
        pressure: float,
        confidence: float,
        attacks: int,
        grind_consistency: float,
        absorption: float,
        reclaim_speed: float,
        score_velocity: float,
        price: float,
        high_5m: float,
        distance_to_high_pct: float,
    ) -> dict[str, Any]:
        """Score current setup against known false breakout profiles.

        Returns risk assessment dict with:
          risk_score: 0-100 (higher = more likely false)
          similar_pattern: matched pattern type
          similarity: 0-1 match confidence
          warning_flags: list of triggered warnings
        """
        risk = 50  # neutral baseline

        # 1. Low pressure with high confidence = suspicious
        if confidence > 60 and pressure < 30:
            risk += 15

        # 2. High confidence with no grind = vertical spike risk
        if confidence > 60 and grind_consistency < 0.3:
            risk += 12

        # 3. No attacks before high confidence = no buildup
        if attacks < 2 and confidence > 55:
            risk += 10

        # 4. Price above high but no reclaim structure = fake
        if distance_to_high_pct < 0 and reclaim_speed < 0.5:
            risk += 10

        # 5. High absorption but no pressure = absorption trap
        if absorption > 0.5 and pressure < 40:
            risk += 8

        # 6. Negative or flat score velocity
        if score_velocity < 0:
            risk += 8

        # 7. Compare against historical profiles
        similar_pattern, similarity = self._find_similar_profile(
            pressure, confidence, attacks, grind_consistency, absorption, reclaim_speed
        )
        if similarity > 0.7:
            risk += 12
        elif similarity > 0.5:
            risk += 5

        risk = min(100, max(0, risk))

        # Build warnings
        warnings = []
        if risk > 70:
            warnings.append("high false breakout risk")
        if confidence > 60 and pressure < 30:
            warnings.append("no pressure buildup")
        if grind_consistency < 0.3 and confidence > 55:
            warnings.append("no grind structure")
        if attacks < 2:
            warnings.append("no repeated attacks")
        if score_velocity < 0:
            warnings.append("negative score velocity")
        if similarity > 0.7:
            warnings.append(f"matches known trap ({similar_pattern})")

        return {
            "risk_score": risk,
            "is_high_risk": risk > 65,
            "similar_pattern": similar_pattern,
            "pattern_similarity": similarity,
            "warnings": warnings,
        }

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _classify_pattern(self, p: FalseBreakoutProfile) -> str:
        """Classify the false breakout into a known pattern type."""
        if p.grind_consistency_before < 0.2 and p.rejection_depth_pct > 0.05:
            return "vertical_spike"
        if p.grind_consistency_before > 0.4 and p.reclaim_failed:
            return "grind_fail"
        if p.absorption_before > 0.4 and p.reclaim_failed:
            return "absorption_trap"
        if p.score_velocity_before > 10 and p.avg_pressure_before < 20:
            return "low_pressure_spike"
        if p.delta_collapse > 50 and p.rejection_depth_pct > 0.03:
            return "delta_divergence"
        if p.liquidity_collapse:
            return "liquidity_sweep"
        return "unknown"

    def _compute_severity(self, p: FalseBreakoutProfile) -> float:
        """Compute how clearly defined the trap pattern is (0-1)."""
        severity = 0.5
        # Deep rejection = more severe
        severity += min(p.rejection_depth_pct / 0.5, 0.2)
        # Fast rejection = more severe
        severity += min(p.rejection_speed / 5.0, 0.15)
        # Delta collapse = more severe
        severity += min(abs(p.delta_collapse) / 200.0, 0.15)
        return min(1.0, severity)

    def _find_similar_profile(
        self,
        pressure: float,
        confidence: float,
        attacks: int,
        grind: float,
        absorption: float,
        reclaim_speed: float,
    ) -> tuple[str, float]:
        """Find the most similar historical false breakout profile.

        Returns (pattern_type, similarity_score).
        """
        if not self._profiles:
            return ("unknown", 0.0)

        query = (pressure, confidence, attacks, grind, absorption, reclaim_speed)
        best_sim = 0.0
        best_pattern = "unknown"

        for p in list(self._profiles)[-50:]:  # check last 50 profiles
            profile_vec = (
                p.avg_pressure_before,
                p.avg_confidence_before,
                p.attacks_before,
                p.grind_consistency_before,
                p.absorption_before,
                p.reclaim_speed_before,
            )
            sim = self._cosine_similarity(query, profile_vec)
            if sim > best_sim:
                best_sim = sim
                best_pattern = p.pattern_type

        return (best_pattern, best_sim)

    def _cosine_similarity(self, a: tuple[float, ...], b: tuple[float, ...]) -> float:
        """Compute cosine similarity between two vectors."""
        dot = sum(x * y for x, y in zip(a, b))
        mag_a = sum(x * x for x in a) ** 0.5
        mag_b = sum(y * y for y in b) ** 0.5
        if mag_a == 0 or mag_b == 0:
            return 0.0
        return dot / (mag_a * mag_b)

    # ------------------------------------------------------------------
    # Profile library
    # ------------------------------------------------------------------
    @property
    def profiles(self) -> list[FalseBreakoutProfile]:
        return list(self._profiles)

    @property
    def profile_count(self) -> int:
        return len(self._profiles)

    def pattern_distribution(self) -> dict[str, int]:
        """Return count of each pattern type in the library."""
        counts: dict[str, int] = {}
        for p in self._profiles:
            counts[p.pattern_type] = counts.get(p.pattern_type, 0) + 1
        return counts

    def export_profiles(self) -> int:
        """Export all profiles as JSON. Returns count."""
        count = 0
        for p in self._profiles:
            path = self._export_dir / f"profile_{int(p.timestamp)}_{p.pattern_type}.json"
            path.write_text(json.dumps(p.to_dict(), indent=2))
            count += 1
        return count

    def clear(self) -> None:
        self._profiles.clear()
        self._current_profile = None
        self._is_monitoring = False
