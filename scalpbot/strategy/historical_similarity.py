"""Historical similarity engine — DTW and sequence matching for behavioral patterns.

Matches current live setup against historical sequences using:
- Cosine similarity on feature vectors
- Dynamic Time Warping on confidence/pressure curves
- Weighted sequence matching on event patterns
"""
from __future__ import annotations

import json
import math
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np


@dataclass
class SimilarityResult:
    """Result of matching a live setup against a historical record."""
    historical_id: str
    symbol: str
    similarity: float        # 0-1 combined similarity
    cosine_sim: float        # feature vector similarity
    dtw_distance: float      # curve similarity (lower = more similar, inverted)
    sequence_sim: float      # event sequence similarity
    was_successful: bool     # historical outcome
    quality_score: float     # historical quality (0-100)
    setup_time: float        # when the historical setup occurred


class DynamicTimeWarp:
    """Dynamic Time Warping for comparing confidence/pressure curves.

    Compares sequences of different lengths with temporal elasticity.
    """

    @staticmethod
    def distance(seq_a: list[float], seq_b: list[float]) -> float:
        """Compute DTW distance between two sequences.

        Returns normalized distance (0 = identical).
        """
        if not seq_a or not seq_b:
            return 1.0

        n, m = len(seq_a), len(seq_b)
        dtw = np.full((n + 1, m + 1), np.inf)
        dtw[0, 0] = 0.0

        for i in range(1, n + 1):
            for j in range(1, m + 1):
                cost = abs(seq_a[i - 1] - seq_b[j - 1])
                dtw[i, j] = cost + min(
                    dtw[i - 1, j],      # insertion
                    dtw[i, j - 1],      # deletion
                    dtw[i - 1, j - 1],  # match
                )

        # Normalize by path length
        path_cost = dtw[n, m]
        max_cost = max(max(seq_a) - min(seq_a), max(seq_b) - min(seq_b), 0.01)
        return path_cost / (max_cost * max(n, m))


@dataclass
class BehavioralSequenceRecord:
    """Record of a historical behavioral sequence for similarity matching."""
    id: str
    symbol: str
    timestamp: float
    confidence_curve: list[float]
    pressure_curve: list[float]
    event_types: list[str]
    feature_vector: dict[str, float]
    was_successful: bool
    quality_score: float
    outcome_pnl: float = 0.0
    setup_duration: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "symbol": self.symbol,
            "timestamp": self.timestamp,
            "confidence_curve": self.confidence_curve,
            "pressure_curve": self.pressure_curve,
            "event_types": self.event_types,
            "feature_vector": self.feature_vector,
            "was_successful": self.was_successful,
            "quality_score": self.quality_score,
            "outcome_pnl": self.outcome_pnl,
            "setup_duration": self.setup_duration,
        }


class HistoricalSimilarityEngine:
    """Matches live behavioral setups against historical patterns.

    Supports:
    - Cosine similarity on feature vectors (8+ dimensions)
    - DTW distance on confidence & pressure curves
    - Event sequence alignment
    - Weighted combination scoring
    """

    # Feature dimensions for vector comparison
    FEATURE_KEYS = [
        "pressure_persistence",
        "grind_consistency",
        "reclaim_speed",
        "attacks_on_high",
        "absorption_score",
        "weak_pullback_score",
        "score_velocity",
        "uptick_ratio",
    ]

    def __init__(
        self,
        max_records: int = 2000,
        similarity_threshold: float = 0.5,
        export_dir: str = "data/behavioral/similarity",
    ) -> None:
        self._records: dict[str, BehavioralSequenceRecord] = {}
        self._recent_matches: deque[SimilarityResult] = deque(maxlen=100)
        self._max_records = max_records
        self._threshold = similarity_threshold
        self._export_dir = Path(export_dir)
        self._export_dir.mkdir(parents=True, exist_ok=True)

        # Per-symbol indices for fast matching
        self._symbol_index: dict[str, list[str]] = {}

    # ------------------------------------------------------------------
    # Record management
    # ------------------------------------------------------------------
    def add_record(self, record: BehavioralSequenceRecord) -> None:
        self._records[record.id] = record
        self._symbol_index.setdefault(record.symbol, []).append(record.id)

        # Enforce max
        if len(self._records) > self._max_records:
            # Remove oldest
            oldest = min(self._records.items(), key=lambda x: x[1].timestamp)
            del self._records[oldest[0]]
            sym_list = self._symbol_index.get(oldest[1].symbol, [])
            if oldest[0] in sym_list:
                sym_list.remove(oldest[0])

    def add_from_sequence(self, sequence: Any) -> None:
        """Add a BehavioralSequence as a similarity record."""
        if not sequence or not sequence.events:
            return
        confidence_curve = sequence.confidence_curve or []
        pressure_curve = sequence.pressure_curve or []
        event_types = [e.event_type for e in sequence.events]
        feature_vector = sequence.feature_vector or {}

        record = BehavioralSequenceRecord(
            id=sequence.id,
            symbol=sequence.symbol,
            timestamp=sequence.start_time,
            confidence_curve=confidence_curve,
            pressure_curve=pressure_curve,
            event_types=event_types,
            feature_vector=feature_vector,
            was_successful=sequence.was_successful,
            quality_score=sequence.quality_score,
            outcome_pnl=sequence.outcome_pnl,
            setup_duration=sequence.duration,
        )
        self.add_record(record)

    # ------------------------------------------------------------------
    # Similarity computation
    # ------------------------------------------------------------------
    def _cosine_similarity(
        self,
        vec_a: dict[str, float],
        vec_b: dict[str, float],
    ) -> float:
        """Cosine similarity between two feature vectors (0-1)."""
        dot = 0.0
        norm_a = 0.0
        norm_b = 0.0
        for key in self.FEATURE_KEYS:
            va = vec_a.get(key, 0)
            vb = vec_b.get(key, 0)
            dot += va * vb
            norm_a += va * va
            norm_b += vb * vb
        denom = math.sqrt(norm_a) * math.sqrt(norm_b)
        if denom < 1e-10:
            return 0.0
        return dot / denom

    def _sequence_similarity(
        self,
        events_a: list[str],
        events_b: list[str],
    ) -> float:
        """Compare event sequence similarity using longest common subsequence.

        Returns normalized score 0-1.
        """
        if not events_a or not events_b:
            return 0.0

        # LCS-based similarity
        n, m = len(events_a), len(events_b)
        dp = [[0] * (m + 1) for _ in range(n + 1)]
        for i in range(1, n + 1):
            for j in range(1, m + 1):
                if events_a[i - 1] == events_b[j - 1]:
                    dp[i][j] = dp[i - 1][j - 1] + 1
                else:
                    dp[i][j] = max(dp[i - 1][j], dp[i][j - 1])

        lcs_len = dp[n][m]
        return lcs_len / max(max(n, m), 1)

    def find_similar(
        self,
        feature_vector: dict[str, float],
        confidence_curve: list[float] | None = None,
        event_types: list[str] | None = None,
        symbol: str | None = None,
        top_n: int = 5,
        min_score: float = 0.3,
    ) -> list[SimilarityResult]:
        """Find most similar historical setups.

        Args:
            feature_vector: Current setup feature dict.
            confidence_curve: Optional confidence progression.
            event_types: Optional event sequence.
            symbol: Filter by symbol.
            top_n: Max results.
            min_score: Minimum similarity to include.

        Returns:
            Sorted list of SimilarityResult (highest similarity first).
        """
        candidates = self._records.values()
        if symbol:
            ids = self._symbol_index.get(symbol, [])
            candidates = [self._records[i] for i in ids if i in self._records]

        results: list[SimilarityResult] = []
        for rec in candidates:
            cos_sim = self._cosine_similarity(feature_vector, rec.feature_vector)
            if cos_sim < min_score:
                continue

            dtw_dist = 1.0
            if confidence_curve and rec.confidence_curve:
                dtw_dist = DynamicTimeWarp.distance(
                    confidence_curve, rec.confidence_curve
                )

            seq_sim = 0.0
            if event_types and rec.event_types:
                seq_sim = self._sequence_similarity(event_types, rec.event_types)

            # Combined score: cosine primary, DTW/sequence adjust
            dtw_sim = max(0, 1.0 - dtw_dist * 0.5)
            combined = (
                cos_sim * 0.5 +
                dtw_sim * 0.3 +
                seq_sim * 0.2
            )

            if combined >= min_score:
                result = SimilarityResult(
                    historical_id=rec.id,
                    symbol=rec.symbol,
                    similarity=combined,
                    cosine_sim=cos_sim,
                    dtw_distance=dtw_dist,
                    sequence_sim=seq_sim,
                    was_successful=rec.was_successful,
                    quality_score=rec.quality_score,
                    setup_time=rec.timestamp,
                )
                results.append(result)

        results.sort(key=lambda r: r.similarity, reverse=True)
        self._recent_matches.extend(results[:top_n])
        return results[:top_n]

    def find_similar_from_pb_signal(
        self,
        pb_signal: Any,
        symbol: str | None = None,
        top_n: int = 5,
    ) -> list[SimilarityResult]:
        """Convenience: find similar from PreBreakoutSignal."""
        fv = {
            "pressure_persistence": getattr(pb_signal, 'pressure_persistence', 0) / 100.0,
            "grind_consistency": getattr(pb_signal, 'grind_consistency', 0),
            "reclaim_speed": getattr(pb_signal, 'reclaim_speed', 0) / 5.0,
            "attacks_on_high": getattr(pb_signal, 'attacks_on_high', 0) / 8.0,
            "absorption_score": getattr(pb_signal, 'absorption_score', 0),
            "weak_pullback_score": getattr(pb_signal, 'weak_pullback_score', 0),
            "score_velocity": abs(getattr(pb_signal, 'score_velocity_1s', 0)) / 30.0,
            "uptick_ratio": getattr(pb_signal, 'uptick_ratio', 0),
        }
        return self.find_similar(
            feature_vector=fv,
            symbol=symbol,
            top_n=top_n,
        )

    # ------------------------------------------------------------------
    # Stats & export
    # ------------------------------------------------------------------
    @property
    def total_records(self) -> int:
        return len(self._records)

    @property
    def recent_matches(self) -> list[SimilarityResult]:
        return list(self._recent_matches)

    def successful_match_rate(self) -> float:
        """Rate at which recent matches were historically successful."""
        if not self._recent_matches:
            return 0.0
        successes = sum(1 for r in self._recent_matches if r.was_successful)
        return successes / len(self._recent_matches)

    def export_records(self) -> str:
        data = {
            rid: rec.to_dict()
            for rid, rec in self._records.items()
        }
        path = self._export_dir / "similarity_records.json"
        path.write_text(json.dumps(data, indent=2))
        return str(path)
