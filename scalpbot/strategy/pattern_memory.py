"""Pattern memory system — long-term memory of elite behavioral setups.

Stores, ranks, and ages behavioral archetypes to remember what works best.
Maintains a library of elite patterns ranked by outcome quality.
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
class EliteArchetype:
    """A high-performing behavioral pattern archetype."""
    name: str
    feature_vector: dict[str, float]
    avg_confidence: float
    avg_quality_score: float
    success_rate: float
    occurrence_count: int
    first_seen: float
    last_seen: float
    archetype_id: str
    avg_pnl: float = 0.0

    def age_score(self, current_time: float, half_life: float = 86400) -> float:
        """Score decays over time; recent patterns are weighted higher."""
        elapsed = current_time - self.last_seen
        return math.exp(-elapsed / half_life)

    @property
    def combined_rank(self) -> float:
        """Rank combining success rate, quality, and count."""
        count_bonus = min(self.occurrence_count / 20.0, 1.0)
        return self.success_rate * 0.4 + (self.avg_quality_score / 100.0) * 0.3 + count_bonus * 0.3

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "feature_vector": self.feature_vector,
            "avg_confidence": self.avg_confidence,
            "avg_quality_score": self.avg_quality_score,
            "success_rate": self.success_rate,
            "occurrence_count": self.occurrence_count,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "archetype_id": self.archetype_id,
            "avg_pnl": self.avg_pnl,
            "combined_rank": self.combined_rank,
        }


@dataclass
class PatternMemorySnapshot:
    """Snapshot of current pattern memory state."""
    total_archetypes: int
    total_patterns_seen: int
    top_pattern: str
    best_success_rate: float
    memory_freshness: float
    total_successes: int
    total_failures: int

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__


class PatternMemory:
    """Long-term memory of high-performing behavioral patterns.

    Tracks elite archetypes, recurring pattern frequency, and
    best-performing behavioral structures. Patterns age and
    are ranked by combined success rate + quality + occurrence.
    """

    ARCHETYPE_PROTOTYPES = {
        "staircase_grind": "Steady pressure accumulation with structured pullbacks",
        "accelerating_reclaim": "Fast reclaim after each pullback, velocity increasing",
        "sustained_absorption": "High absorption with minimal price concession",
        "pressure_climax": "Rising pressure culminating in acceleration",
        "steady_velocity": "Consistent moderate velocity over extended buildup",
        "deep_consolidation": "Long consolidation with tight range and pressure building",
    }

    def __init__(
        self,
        max_archetypes: int = 50,
        export_dir: str = "data/behavioral/pattern_memory",
    ) -> None:
        self._archetypes: dict[str, EliteArchetype] = {}
        self._max_archetypes = max_archetypes
        self._total_patterns_seen: int = 0
        self._success_count: int = 0
        self._fail_count: int = 0
        self._recent_patterns: deque[str] = deque(maxlen=200)
        self._export_dir = Path(export_dir)
        self._export_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------
    def record_setup(
        self,
        feature_vector: dict[str, float],
        was_successful: bool,
        quality_score: float = 0.0,
        confidence: float = 0.0,
        pnl: float = 0.0,
    ) -> str:
        """Record a setup outcome and update archetype memory.

        Returns the matched archetype name.
        """
        self._total_patterns_seen += 1
        if was_successful:
            self._success_count += 1
        else:
            self._fail_count += 1

        # Find best matching archetype
        matched_archetype, match_score = self._match_archetype(feature_vector)
        archetype_id = matched_archetype or self._classify_new(feature_vector)

        # Update archetype
        now = time.time()
        if archetype_id in self._archetypes:
            arch = self._archetypes[archetype_id]
            n = arch.occurrence_count
            arch.avg_confidence = (arch.avg_confidence * n + confidence) / (n + 1)
            arch.avg_quality_score = (arch.avg_quality_score * n + quality_score) / (n + 1)
            arch.avg_pnl = (arch.avg_pnl * n + pnl) / (n + 1)
            arch.success_rate = (arch.success_rate * n + (1.0 if was_successful else 0.0)) / (n + 1)
            arch.occurrence_count += 1
            arch.last_seen = now
        else:
            arch = EliteArchetype(
                name=archetype_id,
                feature_vector=feature_vector,
                avg_confidence=confidence,
                avg_quality_score=quality_score,
                success_rate=1.0 if was_successful else 0.0,
                occurrence_count=1,
                first_seen=now,
                last_seen=now,
                archetype_id=archetype_id,
                avg_pnl=pnl,
            )
            self._archetypes[archetype_id] = arch

        self._recent_patterns.append(archetype_id)
        self._enforce_max()
        return archetype_id

    def _match_archetype(
        self,
        feature_vector: dict[str, float],
        threshold: float = 0.6,
    ) -> tuple[str | None, float]:
        """Find closest matching archetype by cosine similarity."""
        best_name = None
        best_score = threshold

        for name, arch in self._archetypes.items():
            score = self._cosine_similarity(feature_vector, arch.feature_vector)
            if score > best_score:
                best_score = score
                best_name = name

        return best_name, best_score

    def _classify_new(self, feature_vector: dict[str, float]) -> str:
        """Classify a new feature vector into the closest predefined archetype."""
        best_name = "generic"
        best_score = 0.3

        for proto_name in self.ARCHETYPE_PROTOTYPES:
            # Simplified prototype feature vectors
            proto_fv = self._make_prototype(proto_name)
            score = self._cosine_similarity(feature_vector, proto_fv)
            if score > best_score:
                best_score = score
                best_name = proto_name

        # Unique ID
        suffix = len([a for a in self._archetypes if a.startswith(best_name)]) + 1
        return f"{best_name}_{suffix}"

    def _make_prototype(self, name: str) -> dict[str, float]:
        """Generate idealized feature vector for an archetype."""
        prototypes = {
            "staircase_grind": {"grind_consistency": 0.8, "pressure_persistence": 0.7, "attacks_on_high": 0.5, "weak_pullback_score": 0.7, "reclaim_speed": 0.5, "absorption_score": 0.5, "score_velocity": 0.4, "uptick_ratio": 0.6},
            "accelerating_reclaim": {"grind_consistency": 0.5, "pressure_persistence": 0.6, "attacks_on_high": 0.6, "weak_pullback_score": 0.6, "reclaim_speed": 0.9, "absorption_score": 0.4, "score_velocity": 0.8, "uptick_ratio": 0.7},
            "sustained_absorption": {"grind_consistency": 0.6, "pressure_persistence": 0.6, "attacks_on_high": 0.4, "weak_pullback_score": 0.5, "reclaim_speed": 0.4, "absorption_score": 0.9, "score_velocity": 0.3, "uptick_ratio": 0.5},
            "pressure_climax": {"grind_consistency": 0.6, "pressure_persistence": 0.9, "attacks_on_high": 0.8, "weak_pullback_score": 0.6, "reclaim_speed": 0.6, "absorption_score": 0.5, "score_velocity": 0.7, "uptick_ratio": 0.6},
            "steady_velocity": {"grind_consistency": 0.7, "pressure_persistence": 0.5, "attacks_on_high": 0.4, "weak_pullback_score": 0.6, "reclaim_speed": 0.5, "absorption_score": 0.5, "score_velocity": 0.5, "uptick_ratio": 0.6},
            "deep_consolidation": {"grind_consistency": 0.5, "pressure_persistence": 0.5, "attacks_on_high": 0.3, "weak_pullback_score": 0.4, "reclaim_speed": 0.3, "absorption_score": 0.6, "score_velocity": 0.2, "uptick_ratio": 0.5},
        }
        return prototypes.get(name, {"pressure_persistence": 0.5, "grind_consistency": 0.5})

    def _cosine_similarity(
        self,
        vec_a: dict[str, float],
        vec_b: dict[str, float],
    ) -> float:
        dot = norm_a = norm_b = 0.0
        all_keys = set(vec_a) | set(vec_b)
        for key in all_keys:
            va = vec_a.get(key, 0)
            vb = vec_b.get(key, 0)
            dot += va * vb
            norm_a += va * va
            norm_b += vb * vb
        denom = math.sqrt(norm_a) * math.sqrt(norm_b)
        return dot / denom if denom > 1e-10 else 0.0

    def _enforce_max(self) -> None:
        if len(self._archetypes) <= self._max_archetypes:
            return
        # Remove archetype with lowest combined rank
        sorted_archs = sorted(self._archetypes.values(), key=lambda a: a.combined_rank)
        del self._archetypes[sorted_archs[0].archetype_id]

    # ------------------------------------------------------------------
    # Query
    # ------------------------------------------------------------------
    def top_archetypes(self, n: int = 5) -> list[EliteArchetype]:
        sorted_archs = sorted(
            self._archetypes.values(),
            key=lambda a: a.combined_rank,
            reverse=True,
        )
        return sorted_archs[:n]

    def best_archetype(self) -> EliteArchetype | None:
        sorted_archs = sorted(
            self._archetypes.values(),
            key=lambda a: a.combined_rank,
            reverse=True,
        )
        return sorted_archs[0] if sorted_archs else None

    def get_freshness(self) -> float:
        """Memory freshness — what fraction of patterns were seen recently."""
        if not self._recent_patterns:
            return 0.0
        now = time.time()
        recent_count = sum(
            1 for aid in self._recent_patterns
            if aid in self._archetypes
            and (now - self._archetypes[aid].last_seen) < 3600
        )
        return recent_count / len(self._recent_patterns)

    @property
    def total_archetypes(self) -> int:
        return len(self._archetypes)

    @property
    def total_setups_seen(self) -> int:
        return self._total_patterns_seen

    def snapshot(self) -> PatternMemorySnapshot:
        top = self.top_archetypes(1)
        return PatternMemorySnapshot(
            total_archetypes=self.total_archetypes,
            total_patterns_seen=self._total_patterns_seen,
            top_pattern=top[0].name if top else "none",
            best_success_rate=top[0].success_rate if top else 0.0,
            memory_freshness=self.get_freshness(),
            total_successes=self._success_count,
            total_failures=self._fail_count,
        )

    def trending_archetypes(self, window: int = 50) -> list[tuple[str, float]]:
        """Archetypes trending recently, with frequency."""
        recent = list(self._recent_patterns)[-window:]
        if not recent:
            return []
        from collections import Counter
        freq = Counter(recent)
        total = len(recent)
        return [(name, count / total) for name, count in freq.most_common(5)]

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    def export_memory(self) -> str:
        data = {
            "snapshot": self.snapshot().to_dict(),
            "archetypes": [a.to_dict() for a in self._archetypes.values()],
            "trending": self.trending_archetypes(),
        }
        path = self._export_dir / "pattern_memory.json"
        path.write_text(json.dumps(data, indent=2))
        return str(path)
