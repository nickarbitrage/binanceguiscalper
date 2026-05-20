"""Behavioral analytics storage — persistence layer for all behavioral modules.

Manages the data/behavioral/ directory with indexed metadata for fast querying.
Provides unified access to sequences, replays, snapshots, clusters, and profiles.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any


@dataclass
class BehavioralIndex:
    """Index entry for a stored behavioral artifact."""
    artifact_type: str  # sequence, replay, snapshot, profile, cluster
    artifact_id: str
    symbol: str
    timestamp: float
    outcome: str
    quality: float
    path: str
    tags: list[str] = None

    def __post_init__(self) -> None:
        if self.tags is None:
            self.tags = []

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        return d


class BehavioralStore:
    """Central storage for all behavioral analytics artifacts.

    Directory structure:
      data/behavioral/
        index.json          — master index of all artifacts
        sequences/           — sequence exports (JSON)
        replays/             — replay session exports (JSON)
        snapshots/           — pre-breakout snapshot exports (JSON)
        profiles/            — false breakout profiles (JSON)
        clusters/            — cluster definitions (JSON)
        export/              — ML-ready datasets (JSONL)
    """

    def __init__(self, base_dir: str = "data/behavioral") -> None:
        self._base = Path(base_dir)
        self._dirs = ["sequences", "replays", "snapshots", "profiles", "clusters", "export"]
        for d in self._dirs:
            (self._base / d).mkdir(parents=True, exist_ok=True)

        self._index_path = self._base / "index.json"
        self._index: list[BehavioralIndex] = []
        self._load_index()

    # ------------------------------------------------------------------
    # Index management
    # ------------------------------------------------------------------
    def _load_index(self) -> None:
        if self._index_path.exists():
            try:
                data = json.loads(self._index_path.read_text())
                self._index = [BehavioralIndex(**d) for d in data]
            except Exception:
                self._index = []

    def _save_index(self) -> None:
        data = [e.to_dict() for e in self._index]
        self._index_path.write_text(json.dumps(data, indent=2))

    def add_entry(self, entry: BehavioralIndex) -> None:
        self._index.append(entry)
        self._save_index()

    def query(
        self,
        artifact_type: str | None = None,
        symbol: str | None = None,
        outcome: str | None = None,
        min_quality: float = 0.0,
        limit: int = 100,
        offset: int = 0,
        sort_by: str = "timestamp",
        ascending: bool = False,
    ) -> list[BehavioralIndex]:
        """Query the behavioral index with filters."""
        results = list(self._index)

        if artifact_type:
            results = [r for r in results if r.artifact_type == artifact_type]
        if symbol:
            results = [r for r in results if r.symbol == symbol]
        if outcome:
            results = [r for r in results if r.outcome == outcome]
        results = [r for r in results if r.quality >= min_quality]

        # Sort
        reverse = not ascending
        if sort_by == "timestamp":
            results.sort(key=lambda r: r.timestamp, reverse=reverse)
        elif sort_by == "quality":
            results.sort(key=lambda r: r.quality, reverse=reverse)

        return results[offset:offset + limit]

    @property
    def stats(self) -> dict[str, Any]:
        """Return aggregate storage statistics."""
        types = [e.artifact_type for e in self._index]
        outcomes = [e.outcome for e in self._index if e.outcome != "unknown"]
        return {
            "total_artifacts": len(self._index),
            "by_type": {t: types.count(t) for t in set(types)},
            "by_outcome": {o: outcomes.count(o) for o in set(outcomes)},
            "avg_quality": sum(e.quality for e in self._index) / max(len(self._index), 1),
            "last_updated": time.time(),
        }

    # ------------------------------------------------------------------
    # Path helpers
    # ------------------------------------------------------------------
    def dir_for(self, artifact_type: str) -> Path:
        return self._base / artifact_type

    def path_for(self, artifact_type: str, artifact_id: str) -> Path:
        return self.dir_for(artifact_type) / f"{artifact_id}.json"

    # ------------------------------------------------------------------
    # Export management
    # ------------------------------------------------------------------
    def export_ml_dataset(self, artifact_type: str | None = None) -> str:
        """Export all artifacts of a given type as a JSONL dataset."""
        path = self._base / "export" / f"dataset_{int(time.time())}.jsonl"
        entries = self.query(artifact_type=artifact_type) if artifact_type else self._index
        with path.open("w") as f:
            for entry in entries:
                artifact_path = self.path_for(entry.artifact_type, entry.artifact_id)
                if artifact_path.exists():
                    data = json.loads(artifact_path.read_text())
                    f.write(json.dumps(data) + "\n")
        return str(path)

    def clear(self) -> None:
        self._index.clear()
        self._save_index()
