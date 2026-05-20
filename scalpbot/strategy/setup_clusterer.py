"""Setup clustering engine — groups similar buildup structures automatically.

Uses behavioral similarity scoring to identify repeating pattern types
across different symbols and time periods. Supports nearest-neighbor search
for real-time pattern matching.
"""
from __future__ import annotations

import json
import time
from collections import defaultdict
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any


@dataclass
class ClusterDef:
    """Definition of a behavioral cluster with prototype vector."""
    name: str
    description: str
    prototype: list[float]  # feature vector
    members: list[str] = field(default_factory=list)  # sequence IDs
    avg_winrate: float = 0.0
    avg_pnl: float = 0.0
    count: int = 0


# Predefined cluster prototypes (can evolve over time)
DEFAULT_CLUSTERS: list[ClusterDef] = [
    ClusterDef(
        name="staircase_grind",
        description="Steady staircase grind with higher lows, shallow pullbacks, and consistent pressure",
        prototype=[0.8, 0.7, 0.9, 0.8, 0.3, 0.7, 0.6, 0.5],
    ),
    ClusterDef(
        name="vertical_spike",
        description="Sudden confidence spike with no pressure buildup, no grind — often fake",
        prototype=[0.9, 0.2, 0.1, 0.2, 0.1, 0.9, 0.2, 0.1],
    ),
    ClusterDef(
        name="slow_squeeze_absorption",
        description="Gradual absorption near high, sellers failing, pressure building over time",
        prototype=[0.5, 0.6, 0.7, 0.3, 0.9, 0.4, 0.5, 0.7],
    ),
    ClusterDef(
        name="fast_breakout",
        description="Quick acceleration through high with strong tape, minimal grind, immediate follow-through",
        prototype=[0.6, 0.3, 0.5, 0.9, 0.2, 0.8, 0.9, 0.3],
    ),
    ClusterDef(
        name="absorption_trap",
        description="Absorption detected but price fails to continue — hidden distribution",
        prototype=[0.4, 0.5, 0.3, 0.4, 0.8, 0.3, 0.4, 0.6],
    ),
    ClusterDef(
        name="low_pressure_rejection",
        description="Quick move to high with low pressure, immediate rejection, no reclaim",
        prototype=[0.2, 0.2, 0.1, 0.3, 0.1, 0.2, 0.1, 0.2],
    ),
]


class SetupClusterer:
    """Clusters buildup sequences by behavioral similarity.

    Feature vector (8 dimensions):
      0: grind_consistency
      1: weak_pullback_score
      2: attacks_on_high (normalized)
      3: reclaim_speed (normalized)
      4: absorption_score
      5: score_velocity (normalized)
      6: pressure_persistence (normalized)
      7: uptick_ratio
    """

    def __init__(self, export_dir: str = "data/behavioral/clusters") -> None:
        self._clusters: list[ClusterDef] = list(DEFAULT_CLUSTERS)
        self._export_dir = Path(export_dir)
        self._export_dir.mkdir(parents=True, exist_ok=True)
        self._feature_history: list[tuple[str, list[float]]] = []  # (seq_id, features)

    # ------------------------------------------------------------------
    # Feature extraction
    # ------------------------------------------------------------------
    def extract_features(
        self,
        grind_consistency: float,
        weak_pullback_score: float,
        attacks: int,
        reclaim_speed: float,
        absorption_score: float,
        score_velocity: float,
        pressure_persistence: float,
        uptick_ratio: float,
    ) -> list[float]:
        """Extract normalized feature vector from pressure metrics."""
        return [
            min(grind_consistency, 1.0),
            min(weak_pullback_score, 1.0),
            min(attacks / 10.0, 1.0),
            min(reclaim_speed / 5.0, 1.0),
            min(absorption_score, 1.0),
            min(max(score_velocity, 0) / 30.0, 1.0),
            min(pressure_persistence / 100.0, 1.0),
            min(uptick_ratio, 1.0),
        ]

    # ------------------------------------------------------------------
    # Similarity scoring
    # ------------------------------------------------------------------
    def cosine_similarity(self, a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b))
        mag_a = sum(x * x for x in a) ** 0.5
        mag_b = sum(y * y for y in b) ** 0.5
        if mag_a == 0 or mag_b == 0:
            return 0.0
        return dot / (mag_a * mag_b)

    def weighted_similarity(self, a: list[float], b: list[float], weights: list[float] | None = None) -> float:
        """Weighted similarity with configurable dimension importance."""
        if weights is None:
            weights = [1.0] * len(a)
        total_weight = sum(weights)
        if total_weight == 0:
            return 0.0
        weighted_dot = sum(w * x * y for w, x, y in zip(weights, a, b))
        weighted_mag_a = sum(w * x * x for w, x in zip(weights, a)) ** 0.5
        weighted_mag_b = sum(w * y * y for w, y in zip(weights, b)) ** 0.5
        if weighted_mag_a == 0 or weighted_mag_b == 0:
            return 0.0
        return weighted_dot / (weighted_mag_a * weighted_mag_b)

    # ------------------------------------------------------------------
    # Clustering
    # ------------------------------------------------------------------
    def classify(self, features: list[float]) -> tuple[str, float]:
        """Classify a feature vector into the best matching cluster.

        Returns (cluster_name, similarity_score).
        """
        best_name = "unknown"
        best_sim = 0.0
        for cluster in self._clusters:
            sim = self.cosine_similarity(features, cluster.prototype)
            if sim > best_sim:
                best_sim = sim
                best_name = cluster.name
        return (best_name, best_sim)

    def nearest_historical(self, features: list[float], n: int = 5) -> list[tuple[str, float]]:
        """Find the N most similar historical feature vectors.

        Returns list of (seq_id, similarity).
        """
        if not self._feature_history:
            return []
        scored = []
        for seq_id, hist_features in self._feature_history:
            sim = self.cosine_similarity(features, hist_features)
            scored.append((seq_id, sim))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:n]

    def add_to_history(self, seq_id: str, features: list[float]) -> None:
        """Store a feature vector for future nearest-neighbor search."""
        self._feature_history.append((seq_id, features))

    # ------------------------------------------------------------------
    # Cluster evolution
    # ------------------------------------------------------------------
    def recalculate_prototypes(self) -> None:
        """Recalculate cluster prototypes based on member features."""
        cluster_features: dict[str, list[list[float]]] = defaultdict(list)
        for seq_id, features in self._feature_history:
            name, _ = self.classify(features)
            cluster_features[name].append(features)

        for cluster in self._clusters:
            if cluster.name in cluster_features and cluster_features[cluster.name]:
                members = cluster_features[cluster.name]
                cluster.prototype = [
                    sum(dim for vec in members for dim in [vec[i]]) / len(members)
                    for i in range(len(members[0]))
                ]
                cluster.count = len(members)

    def update_cluster_stats(self, seq_id: str, pnl: float, outcome: str) -> None:
        """Update cluster performance statistics with trade outcome."""
        # Find which cluster this sequence belongs to
        for hist_id, features in self._feature_history:
            if hist_id == seq_id:
                name, _ = self.classify(features)
                for cluster in self._clusters:
                    if cluster.name == name:
                        cluster.members.append(seq_id)
                        cluster.count = len(cluster.members)
                        # Update winrate
                        winners = sum(1 for m in cluster.members if m.startswith("profitable"))
                        # Approximate: update running avg
                        if outcome == "profitable":
                            cluster.avg_pnl = (cluster.avg_pnl * (cluster.count - 1) + pnl) / cluster.count
                        break
                break

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    @property
    def clusters(self) -> list[ClusterDef]:
        return self._clusters

    def export_clusters(self) -> str:
        """Export cluster definitions to JSON."""
        data = [asdict(c) for c in self._clusters]
        path = self._export_dir / "clusters.json"
        path.write_text(json.dumps(data, indent=2))
        return str(path)

    def export_feature_history(self) -> str:
        """Export feature history for external analysis."""
        path = self._export_dir / "feature_history.jsonl"
        with path.open("w") as f:
            for seq_id, features in self._feature_history:
                record = {"seq_id": seq_id, "features": features}
                f.write(json.dumps(record) + "\n")
        return str(path)

    def clear(self) -> None:
        self._feature_history.clear()
