"""Entry quality tracking — records every pre-breakout evaluation for scoring calibration."""
from __future__ import annotations

import statistics
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Any


@dataclass
class QualityRecord:
    timestamp: float = 0.0
    score: float = 0.0
    breakdown: dict[str, float] = field(default_factory=dict)
    phase: str = ""
    near_high_5m: bool = False
    compression_detected: bool = False
    tps_accelerating: bool = False
    aggressive_buy_flow: bool = False
    ask_liquidity_pulling: bool = False
    false_breakout: bool = False
    allow_entry: bool = False
    score_passed: bool = False
    reject_reason: str = ""
    regime: str = ""
    distance_to_high_pct: float = 0.0
    tps_multiplier: float = 0.0
    range_pct: float = 0.0
    buy_delta_15s: float = 0.0
    buy_ratio: float = 0.5
    # Pressure metrics
    pressure_persistence: float = 0.0
    breakout_confidence: float = 0.0
    attacks_on_high: int = 0
    reclaim_speed: float = 0.0
    reclaim_count: int = 0
    grind_consistency: float = 0.0
    absorption_score: float = 0.0
    weak_pullback_score: float = 0.0
    uptick_ratio: float = 0.0
    candidate_state: str = ""
    score_velocity: float = 0.0


@dataclass
class QualitySummary:
    total_records: int = 0
    entries_fired: int = 0
    skips: int = 0
    entry_score_mean: float = 0.0
    entry_score_median: float = 0.0
    entry_score_min: float = 0.0
    entry_score_max: float = 0.0
    skip_score_mean: float = 0.0
    skip_score_median: float = 0.0
    skip_score_min: float = 0.0
    skip_score_max: float = 0.0
    condition_hit_rates: dict[str, float] = field(default_factory=dict)
    top_reject_reasons: list[tuple[str, int]] = field(default_factory=list)
    phase_distribution: dict[str, int] = field(default_factory=dict)
    regime_distribution: dict[str, int] = field(default_factory=dict)
    # Correlation analysis
    avg_score_by_regime: dict[str, float] = field(default_factory=dict)
    common_failed_gates: list[tuple[str, int]] = field(default_factory=list)
    gate_correlation: dict[str, float] = field(default_factory=dict)  # how often each gate is met in entries vs skips


class EntryQualityTracker:
    def __init__(self, max_records: int = 10000) -> None:
        self._all: deque[QualityRecord] = deque(maxlen=max_records)
        self._entries: deque[QualityRecord] = deque(maxlen=max_records // 2)
        self._skips: deque[QualityRecord] = deque(maxlen=max_records)

    @property
    def total_records(self) -> int:
        return len(self._all)

    @property
    def entries_fired(self) -> int:
        return len(self._entries)

    @property
    def skips(self) -> int:
        return len(self._skips)

    def record(
        self,
        score: float,
        breakdown: dict[str, float],
        phase: str,
        near_high_5m: bool,
        compression_detected: bool,
        tps_accelerating: bool,
        aggressive_buy_flow: bool,
        ask_liquidity_pulling: bool,
        false_breakout: bool,
        allow_entry: bool,
        score_passed: bool,
        reject_reason: str,
        regime: str,
        distance_to_high_pct: float,
        tps_multiplier: float,
        range_pct: float,
        buy_delta_15s: float,
        buy_ratio: float,
        # Pressure metrics (optional, 0 defaults)
        pressure_persistence: float = 0.0,
        breakout_confidence: float = 0.0,
        attacks_on_high: int = 0,
        reclaim_speed: float = 0.0,
        reclaim_count: int = 0,
        grind_consistency: float = 0.0,
        absorption_score: float = 0.0,
        weak_pullback_score: float = 0.0,
        uptick_ratio: float = 0.0,
        candidate_state: str = "",
        score_velocity: float = 0.0,
    ) -> None:
        rec = QualityRecord(
            timestamp=time.monotonic(),
            score=score,
            breakdown=breakdown,
            phase=phase,
            near_high_5m=near_high_5m,
            compression_detected=compression_detected,
            tps_accelerating=tps_accelerating,
            aggressive_buy_flow=aggressive_buy_flow,
            ask_liquidity_pulling=ask_liquidity_pulling,
            false_breakout=false_breakout,
            allow_entry=allow_entry,
            score_passed=score_passed,
            reject_reason=reject_reason,
            regime=regime,
            distance_to_high_pct=distance_to_high_pct,
            tps_multiplier=tps_multiplier,
            range_pct=range_pct,
            buy_delta_15s=buy_delta_15s,
            buy_ratio=buy_ratio,
            pressure_persistence=pressure_persistence,
            breakout_confidence=breakout_confidence,
            attacks_on_high=attacks_on_high,
            reclaim_speed=reclaim_speed,
            reclaim_count=reclaim_count,
            grind_consistency=grind_consistency,
            absorption_score=absorption_score,
            weak_pullback_score=weak_pullback_score,
            uptick_ratio=uptick_ratio,
            candidate_state=candidate_state,
            score_velocity=score_velocity,
        )
        self._all.append(rec)
        if allow_entry and score_passed:
            self._entries.append(rec)
        else:
            self._skips.append(rec)

    def summary(self) -> QualitySummary:
        s = QualitySummary(
            total_records=self.total_records,
            entries_fired=self.entries_fired,
            skips=self.skips,
        )

        entry_scores = [r.score for r in self._entries]
        skip_scores = [r.score for r in self._skips]

        if entry_scores:
            s.entry_score_mean = statistics.mean(entry_scores)
            s.entry_score_median = statistics.median(entry_scores)
            s.entry_score_min = min(entry_scores)
            s.entry_score_max = max(entry_scores)

        if skip_scores:
            s.skip_score_mean = statistics.mean(skip_scores)
            s.skip_score_median = statistics.median(skip_scores)
            s.skip_score_min = min(skip_scores)
            s.skip_score_max = max(skip_scores)

        # Condition hit rates (across all records with a phase)
        if self._all:
            active = [r for r in self._all if r.phase in ("accelerating", "pre_breakout")]
            n = len(active)
            if n:
                s.condition_hit_rates = {
                    "near_high_5m": sum(r.near_high_5m for r in active) / n * 100,
                    "compression_detected": sum(r.compression_detected for r in active) / n * 100,
                    "tps_accelerating": sum(r.tps_accelerating for r in active) / n * 100,
                    "aggressive_buy_flow": sum(r.aggressive_buy_flow for r in active) / n * 100,
                    "ask_liquidity_pulling": sum(r.ask_liquidity_pulling for r in active) / n * 100,
                    "false_breakout_clean": sum(not r.false_breakout for r in active) / n * 100,
                    "all_gates_passed": sum(
                        r.near_high_5m and r.compression_detected and r.tps_accelerating
                        and r.aggressive_buy_flow and r.ask_liquidity_pulling and not r.false_breakout
                        for r in active
                    ) / n * 100,
                }

            # Top reject reasons
            reasons: list[str] = []
            for r in self._skips:
                if r.reject_reason:
                    # Normalize: strip dynamic values like distances
                    base = r.reject_reason.split("(")[0].strip()
                    reasons.append(base)
            s.top_reject_reasons = Counter(reasons).most_common(5)

            # Phase distribution
            s.phase_distribution = dict(Counter(r.phase for r in self._all).most_common())

            # Regime distribution
            s.regime_distribution = dict(Counter(r.regime for r in self._all).most_common())

            # Average score by regime
            regime_scores: dict[str, list[float]] = {}
            for r in self._all:
                regime_scores.setdefault(r.regime, []).append(r.score)
            s.avg_score_by_regime = {k: statistics.mean(v) for k, v in regime_scores.items()}

            # Most common failed gate combinations (in skips with phase accelerating/pre_breakout)
            gate_fails: list[str] = []
            for r in self._skips:
                if r.phase in ("accelerating", "pre_breakout") and not (r.allow_entry and r.score_passed):
                    fails = []
                    if not r.near_high_5m: fails.append("high")
                    if not r.compression_detected: fails.append("comp")
                    if not r.tps_accelerating: fails.append("tps")
                    if not r.aggressive_buy_flow: fails.append("buy")
                    if not r.ask_liquidity_pulling: fails.append("ask")
                    if r.false_breakout: fails.append("spoof")
                    if fails:
                        gate_fails.append("+".join(fails))
            s.common_failed_gates = Counter(gate_fails).most_common(5)

            # Gate correlation: % of entries that pass each gate vs % of skips
            if self._entries:
                n_entry = len(self._entries)
                n_skip = len(self._skips) or 1
                entry_gate_rates = {
                    "near_high": sum(r.near_high_5m for r in self._entries) / n_entry * 100,
                    "compression": sum(r.compression_detected for r in self._entries) / n_entry * 100,
                    "tps_accel": sum(r.tps_accelerating for r in self._entries) / n_entry * 100,
                    "buy_flow": sum(r.aggressive_buy_flow for r in self._entries) / n_entry * 100,
                    "ask_pull": sum(r.ask_liquidity_pulling for r in self._entries) / n_entry * 100,
                    "no_spoof": sum(not r.false_breakout for r in self._entries) / n_entry * 100,
                }
                skip_gate_rates = {
                    "near_high": sum(r.near_high_5m for r in self._skips) / n_skip * 100,
                    "compression": sum(r.compression_detected for r in self._skips) / n_skip * 100,
                    "tps_accel": sum(r.tps_accelerating for r in self._skips) / n_skip * 100,
                    "buy_flow": sum(r.aggressive_buy_flow for r in self._skips) / n_skip * 100,
                    "ask_pull": sum(r.ask_liquidity_pulling for r in self._skips) / n_skip * 100,
                    "no_spoof": sum(not r.false_breakout for r in self._skips) / n_skip * 100,
                }
                s.gate_correlation = {
                    k: entry_gate_rates.get(k, 0) - skip_gate_rates.get(k, 0)
                    for k in entry_gate_rates
                }

        return s

    def calibration_suggestions(self) -> list[str]:
        """Analyze collected data and suggest parameter adjustments."""
        if self.total_records < 500:
            return []
        s = self.summary()
        suggestions = []

        # 1. If "not near high" is top reject, consider widening proximity
        if s.top_reject_reasons:
            top_reason, top_count = s.top_reject_reasons[0]
            top_pct = top_count / max(len(self._skips), 1) * 100
            if "not near high" in top_reason and top_pct > 20:
                suggestions.append(f"HIGH: increase distance_to_high_pct ({top_pct:.0f}% skips = not near high)")

        # 2. If compression is often the failed gate
        comp_fails = 0
        for reason, count in s.common_failed_gates:
            if "comp" in reason:
                comp_fails += count
        if comp_fails > 100:
            suggestions.append(f"COMPRESSION: {comp_fails} skips fail compression — increase range_max_pct?")

        # 3. If TPS is a top gate failure in active phases
        tps_fails = 0
        for reason, count in s.common_failed_gates:
            if "tps" in reason:
                tps_fails += count
        if tps_fails > 100:
            suggestions.append(f"TPS: {tps_fails} skips fail tps_accel — decrease tps_multiplier_min?")

        # 4. If buy flow is a common gate failure
        buy_fails = 0
        for reason, count in s.common_failed_gates:
            if "buy" in reason:
                buy_fails += count
        if buy_fails > 100:
            suggestions.append(f"BUY FLOW: {buy_fails} skips fail buy_flow — decrease buy_ratio_min?")

        # 5. Gate correlation: if entries DO have a condition less than skips, that condition is too strict
        for gate, diff in s.gate_correlation.items():
            if diff < -10:
                suggestions.append(f"GATE {gate}: entries have {abs(diff):.0f}% LESS than skips — may be too strict")

        # 6. Score gap between entries and skips
        if s.entries_fired > 3 and s.skips > 100:
            gap = s.entry_score_mean - s.skip_score_mean
            if gap < 5:
                suggestions.append(f"SCORE: entry={s.entry_score_mean:.0f} vs skip={s.skip_score_mean:.0f} (gap={gap:.1f}) — raise threshold?")
            elif gap > 30:
                suggestions.append(f"SCORE: good separation entry={s.entry_score_mean:.0f} vs skip={s.skip_score_mean:.0f}")

        return suggestions

    def clear(self) -> None:
        self._all.clear()
        self._entries.clear()
        self._skips.clear()
