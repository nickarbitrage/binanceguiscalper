"""Snapshot exporter — captures complete market structure before explosive moves.

Stores full pre-breakout snapshots for replay, comparison, and training datasets.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any


@dataclass
class PreBreakoutSnapshot:
    """Complete market structure snapshot before a breakout or candidate event."""
    timestamp: float = 0.0
    symbol: str = ""
    price: float = 0.0
    high_5m: float = 0.0
    distance_to_high_pct: float = 0.0

    # Pressure intelligence
    pressure_persistence: float = 0.0
    breakout_confidence: float = 0.0
    candidate_state: str = ""
    score_velocity_1s: float = 0.0
    score_acceleration: float = 0.0

    # Attack/reclaim behavior
    attacks_on_high: int = 0
    reclaim_speed: float = 0.0
    reclaim_count: int = 0
    pullback_depth_avg: float = 0.0
    weak_pullback_score: float = 0.0

    # Grind structure
    grind_consistency: float = 0.0
    uptick_ratio: float = 0.0
    micro_higher_highs: int = 0
    micro_higher_lows: int = 0

    # Absorption
    absorption_score: float = 0.0
    absorption_duration: float = 0.0
    seller_failures: int = 0

    # Tape
    tps: float = 0.0
    tps_multiplier: float = 0.0
    vps: float = 0.0
    buy_ratio: float = 0.5
    tps_accelerating: bool = False
    burst_detected: bool = False

    # Delta
    delta_15s: float = 0.0
    delta_60s: float = 0.0
    delta_velocity: float = 0.0
    buy_pressure_15s: float = 0.0

    # Orderbook
    spread_bps: float = 0.0
    imbalance_10: float = 0.0
    weighted_imb: float = 0.0
    bid_vol_10: float = 0.0
    ask_vol_10: float = 0.0
    stacked_bids: bool = False

    # Regime
    regime: str = ""

    # Microstructure
    sweep_detected: bool = False
    absorption_detected: bool = False
    spoof_detected: bool = False

    # Outcome (filled after breakout resolves)
    outcome: str = "unknown"
    max_forward_excursion: float = 0.0
    pnl: float = 0.0

    # Tags
    tags: list[str] = field(default_factory=list)
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def quality_score(self) -> float:
        """Rate the quality of this setup (0-100)."""
        score = 0.0
        if self.pressure_persistence > 50: score += 20
        if self.breakout_confidence > 60: score += 20
        if self.attacks_on_high >= 3: score += 15
        if self.grind_consistency > 0.5: score += 15
        if self.weak_pullback_score > 0.6: score += 10
        if self.reclaim_speed > 2.0: score += 10
        if self.absorption_score > 0.4: score += 10
        return min(100, score)


class SnapshotExporter:
    """Captures and stores pre-breakout snapshots.

    Automatically triggers on:
    - candidate or ready state transitions
    - breakout events
    - strong confidence thresholds
    - periodic sampling during buildup
    """

    def __init__(self, export_dir: str = "data/behavioral/snapshots") -> None:
        self._export_dir = Path(export_dir)
        self._export_dir.mkdir(parents=True, exist_ok=True)
        self._snapshots: list[PreBreakoutSnapshot] = []
        self._last_snapshot_time: float = 0.0
        self._snapshot_cooldown: float = 2.0  # min seconds between snapshots
        self._symbol: str = ""
        self._snapshot_id: int = 0

    def set_symbol(self, symbol: str) -> None:
        self._symbol = symbol

    def maybe_capture(
        self,
        candidate_state: str,
        confidence: float,
        pressure: float,
        price: float,
        high_5m: float,
        dist_pct: float,
        attacks: int,
        reclaim_speed: float,
        reclaim_count: int,
        grind: float,
        pullback_depth: float,
        weak_pullback: float,
        absorption: float,
        absorption_dur: float,
        seller_fails: int,
        uptick_ratio: float,
        tps: float,
        tps_mult: float,
        vps: float,
        buy_ratio: float,
        delta_15s: float,
        delta_60s: float,
        delta_vel: float,
        buy_pressure: float,
        spread: float,
        imbalance: float,
        wimb: float,
        bid_vol: float,
        ask_vol: float,
        stacked: bool,
        regime: str,
        sweep: bool,
        abs_detected: bool,
        spoof: bool,
        score_vel: float,
        score_accel: float,
    ) -> PreBreakoutSnapshot | None:
        """Capture a snapshot if conditions are met."""
        now = time.monotonic()
        if now - self._last_snapshot_time < self._snapshot_cooldown:
            return None

        # Trigger conditions
        should_capture = (
            candidate_state in ("candidate", "ready")
            or confidence > 60
            or (confidence > 40 and attacks >= 3)
        )
        if not should_capture:
            return None

        self._snapshot_id += 1
        snap = PreBreakoutSnapshot(
            timestamp=now,
            symbol=self._symbol,
            price=price, high_5m=high_5m,
            distance_to_high_pct=dist_pct,
            pressure_persistence=pressure,
            breakout_confidence=confidence,
            candidate_state=candidate_state,
            score_velocity_1s=score_vel,
            score_acceleration=score_accel,
            attacks_on_high=attacks,
            reclaim_speed=reclaim_speed,
            reclaim_count=reclaim_count,
            pullback_depth_avg=pullback_depth,
            weak_pullback_score=weak_pullback,
            grind_consistency=grind,
            uptick_ratio=uptick_ratio,
            absorption_score=absorption,
            absorption_duration=absorption_dur,
            seller_failures=seller_fails,
            tps=tps, tps_multiplier=tps_mult,
            vps=vps, buy_ratio=buy_ratio,
            delta_15s=delta_15s, delta_60s=delta_60s,
            delta_velocity=delta_vel,
            buy_pressure_15s=buy_pressure,
            spread_bps=spread, imbalance_10=imbalance,
            weighted_imb=wimb, bid_vol_10=bid_vol,
            ask_vol_10=ask_vol, stacked_bids=stacked,
            regime=regime,
            sweep_detected=sweep, absorption_detected=abs_detected,
            spoof_detected=spoof,
        )
        self._snapshots.append(snap)
        self._last_snapshot_time = now

        # Auto-export
        self._export_snapshot(snap)
        return snap

    def update_outcome(self, pnl: float, max_excursion: float, tags: list[str] | None = None) -> None:
        """Update the most recent snapshot with outcome data."""
        if not self._snapshots:
            return
        snap = self._snapshots[-1]
        snap.outcome = "profitable" if pnl > 0 else "loss"
        snap.pnl = pnl
        snap.max_forward_excursion = max_excursion
        if tags:
            snap.tags.extend(tags)
        # Re-export with outcome
        self._export_snapshot(snap)

    def update_last_outcome(self, pnl: float, max_excursion: float, tags: list[str] | None = None) -> None:
        """Update outcome for the last snapshot (called post-exit)."""
        self.update_outcome(pnl, max_excursion, tags)

    # ------------------------------------------------------------------
    # Access
    # ------------------------------------------------------------------
    @property
    def snapshots(self) -> list[PreBreakoutSnapshot]:
        return list(self._snapshots)

    @property
    def snapshot_count(self) -> int:
        return len(self._snapshots)

    def top_snapshots(self, n: int = 10) -> list[PreBreakoutSnapshot]:
        """Return the highest quality snapshots."""
        sorted_snaps = sorted(self._snapshots, key=lambda s: s.quality_score, reverse=True)
        return sorted_snaps[:n]

    def snapshots_by_outcome(self, outcome: str) -> list[PreBreakoutSnapshot]:
        return [s for s in self._snapshots if s.outcome == outcome]

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    def _export_snapshot(self, snap: PreBreakoutSnapshot) -> str:
        """Export a single snapshot to JSON."""
        path = self._export_dir / f"snap_{int(snap.timestamp)}_{snap.candidate_state}_{self._snapshot_id}.json"
        path.write_text(json.dumps(snap.to_dict(), indent=2))
        return str(path)

    def export_all(self) -> int:
        """Export all unexported snapshots."""
        count = 0
        for snap in self._snapshots:
            if snap.outcome != "unknown":
                self._export_snapshot(snap)
                count += 1
        return count

    def export_training_dataset(self, path: str | None = None) -> str:
        """Export all snapshots as a flat JSONL training dataset."""
        if path is None:
            path = str(self._export_dir / "training_dataset.jsonl")
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w") as f:
            for snap in self._snapshots:
                f.write(json.dumps(snap.to_dict()) + "\n")
        return str(path)

    def clear(self) -> None:
        self._snapshots.clear()
