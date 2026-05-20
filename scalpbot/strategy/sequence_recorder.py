"""Behavioral sequence recorder — treats buildup as ordered event sequences.

Tracks attack→pullback→reclaim→compression→acceleration→absorption→ready→breakout
as ordered behavioral sequences for replay, clustering, and ML-ready export.
"""
from __future__ import annotations

import json
import time
from collections import deque
from dataclasses import dataclass, field, asdict
from enum import Enum, auto
from pathlib import Path
from typing import Any


class SequenceEventType(Enum):
    ATTACK = auto()
    PULLBACK = auto()
    RECLAIM = auto()
    COMPRESSION = auto()
    ACCELERATION = auto()
    ABSORPTION = auto()
    READY = auto()
    BREAKOUT = auto()
    FAILED_BREAKOUT = auto()
    ENTRY = auto()
    EXIT = auto()
    TRAP_RECOVERY = auto()
    PHASE_SHIFT = auto()


@dataclass
class SequenceEvent:
    event_type: SequenceEventType
    timestamp: float
    price: float
    confidence: float
    pressure: float
    delta_15s: float
    tps: float
    tps_multiplier: float
    buy_ratio: float
    spread_bps: float
    imbalance_10: float
    attacks_on_high: int
    reclaim_speed: float
    grind_consistency: float
    absorption_score: float
    weak_pullback_score: float
    score_velocity: float
    distance_to_high_pct: float
    candidate_state: str
    duration: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["event_type"] = self.event_type.name
        return d


@dataclass
class BehavioralSequence:
    """Complete buildup sequence from first observation to outcome."""
    id: str = ""
    symbol: str = ""
    start_time: float = 0.0
    end_time: float = 0.0
    duration: float = 0.0
    events: list[SequenceEvent] = field(default_factory=list)
    confidence_curve: list[tuple[float, float]] = field(default_factory=list)
    pressure_curve: list[tuple[float, float]] = field(default_factory=list)
    outcome: str = "unknown"  # breakout, failed, still_active
    max_confidence: float = 0.0
    max_pressure: float = 0.0
    entry_price: float = 0.0
    exit_price: float = 0.0
    pnl: float = 0.0
    tags: list[str] = field(default_factory=list)

    @property
    def event_types(self) -> list[str]:
        return [e.event_type.name for e in self.events]

    @property
    def event_count_by_type(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for e in self.events:
            counts[e.event_type.name] = counts.get(e.event_type.name, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "symbol": self.symbol,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "duration": self.duration,
            "events": [e.to_dict() for e in self.events],
            "confidence_curve": self.confidence_curve,
            "pressure_curve": self.pressure_curve,
            "outcome": self.outcome,
            "max_confidence": self.max_confidence,
            "max_pressure": self.max_pressure,
            "entry_price": self.entry_price,
            "exit_price": self.exit_price,
            "pnl": self.pnl,
            "tags": self.tags,
            "event_types": self.event_types,
            "event_count_by_type": self.event_count_by_type,
        }


class SequenceRecorder:
    """Records buildup sequences from the pressure tracker output.

    Treats each buildup cycle as an ordered behavioral sequence:
      attack → pullback → reclaim → compression → acceleration → ready → breakout
    """

    def __init__(self, max_sequences: int = 1000, export_dir: str = "data/behavioral/sequences") -> None:
        self._current_sequence: BehavioralSequence | None = None
        self._sequences: deque[BehavioralSequence] = deque(maxlen=max_sequences)
        self._export_dir = Path(export_dir)
        self._export_dir.mkdir(parents=True, exist_ok=True)
        self._last_event_time: float = 0.0
        self._event_cooldown: float = 0.3  # debounce events faster than 300ms
        self._sequence_id: int = 0
        self._symbol: str = ""

        # Confidence curve sampling
        self._confidence_samples: list[tuple[float, float]] = []
        self._pressure_samples: list[tuple[float, float]] = []

        # State tracking for event dedup
        self._last_state: str = ""
        self._last_attacks: int = 0
        self._last_reclaim_count: int = 0
        self._in_breakout: bool = False
        self._last_false_breakout_time: float = 0.0
        self._last_phase_shift_time: float = 0.0
        self._phase_shift_cooldown: float = 5.0  # max one PHASE_SHIFT per 5s

    def set_symbol(self, symbol: str) -> None:
        self._symbol = symbol

    def current_events_summary(self) -> str:
        """Return a compact summary of events in the current sequence."""
        if self._current_sequence is None:
            parts = []
            if self._last_state:
                parts.append(f"state={self._last_state}")
            return " ".join(parts) if parts else ""
        ev = self._current_sequence
        types = ev.event_types
        if not types:
            return ""
        # Compress consecutive types, limit to last 12 for readability
        compressed = []
        prev = None
        for t in types:
            if t != prev:
                compressed.append(t[:4].upper())
                prev = t
        display_events = compressed[-12:] if len(compressed) > 12 else compressed
        prefix = f"…({len(compressed)-12} older) " if len(compressed) > 12 else ""
        first_time = ev.start_time
        now = time.monotonic()
        dur = now - first_time if first_time else 0
        return f"ev={prefix}{'→'.join(display_events)} dur={dur:.0f}s evts={len(types)}"

    def reset_cycle(self) -> None:
        """Finalize current sequence and start a new one."""
        self._finalize_sequence()
        self._start_new_sequence()

    def record_frame(
        self,
        price: float,
        confidence: float,
        pressure: float,
        candidate_state: str,
        attacks_on_high: int,
        reclaim_speed: float,
        reclaim_count: int,
        grind_consistency: float,
        absorption_score: float,
        weak_pullback_score: float,
        score_velocity: float,
        delta_15s: float,
        tps: float,
        tps_multiplier: float,
        buy_ratio: float,
        spread_bps: float,
        imbalance_10: float,
        distance_to_high_pct: float,
        allow_entry: bool,
        false_breakout: bool,
        in_position: bool,
    ) -> None:
        """Record a single evaluation frame. Detects events automatically."""
        if self._current_sequence is None:
            self._start_new_sequence()

        now = time.monotonic()
        seq = self._current_sequence
        if seq is None:
            return

        # Sample confidence and pressure curves
        self._confidence_samples.append((now, confidence))
        self._pressure_samples.append((now, pressure))
        seq.confidence_curve = self._confidence_samples[-200:]
        seq.pressure_curve = self._pressure_samples[-200:]

        # Track maxes
        seq.max_confidence = max(seq.max_confidence, confidence)
        seq.max_pressure = max(seq.max_pressure, pressure)

        # ---- Event detection ----

        # Phase shift event (debounced: max once per 5s to prevent oscillation spam)
        now_ps = time.monotonic()
        ps_cooldown = (now_ps - self._last_phase_shift_time) > self._phase_shift_cooldown
        if candidate_state != self._last_state and self._last_state and ps_cooldown:
            self._last_phase_shift_time = now_ps
            self._emit_event(SequenceEventType.PHASE_SHIFT, price, confidence, pressure,
                             candidate_state=candidate_state,
                             delta_15s=delta_15s, tps=tps,
                             tps_multiplier=tps_multiplier, buy_ratio=buy_ratio,
                             spread_bps=spread_bps, imbalance_10=imbalance_10,
                             attacks_on_high=attacks_on_high, reclaim_speed=reclaim_speed,
                             grind_consistency=grind_consistency,
                             absorption_score=absorption_score,
                             weak_pullback_score=weak_pullback_score,
                             score_velocity=score_velocity,
                             distance_to_high_pct=distance_to_high_pct,
                             metadata={"from_state": self._last_state})

        # Attack event (new high attack)
        if attacks_on_high > self._last_attacks:
            self._emit_event(SequenceEventType.ATTACK, price, confidence, pressure,
                             candidate_state=candidate_state,
                             delta_15s=delta_15s, tps=tps, tps_multiplier=tps_multiplier,
                             buy_ratio=buy_ratio, spread_bps=spread_bps,
                             imbalance_10=imbalance_10,
                             attacks_on_high=attacks_on_high, reclaim_speed=reclaim_speed,
                             grind_consistency=grind_consistency,
                             absorption_score=absorption_score,
                             weak_pullback_score=weak_pullback_score,
                             score_velocity=score_velocity,
                             distance_to_high_pct=distance_to_high_pct)

        # Absorption event
        if absorption_score > 0.3 and absorption_score > self._last_absorption if hasattr(self, '_last_absorption') else False:
            self._emit_event(SequenceEventType.ABSORPTION, price, confidence, pressure,
                             candidate_state=candidate_state,
                             delta_15s=delta_15s, tps=tps, tps_multiplier=tps_multiplier,
                             buy_ratio=buy_ratio, spread_bps=spread_bps,
                             imbalance_10=imbalance_10,
                             attacks_on_high=attacks_on_high, reclaim_speed=reclaim_speed,
                             grind_consistency=grind_consistency,
                             absorption_score=absorption_score,
                             weak_pullback_score=weak_pullback_score,
                             score_velocity=score_velocity,
                             distance_to_high_pct=distance_to_high_pct)

        # Ready event
        if candidate_state == "ready" and self._last_state != "ready":
            self._emit_event(SequenceEventType.READY, price, confidence, pressure,
                             candidate_state=candidate_state,
                             delta_15s=delta_15s, tps=tps, tps_multiplier=tps_multiplier,
                             buy_ratio=buy_ratio, spread_bps=spread_bps,
                             imbalance_10=imbalance_10,
                             attacks_on_high=attacks_on_high, reclaim_speed=reclaim_speed,
                             grind_consistency=grind_consistency,
                             absorption_score=absorption_score,
                             weak_pullback_score=weak_pullback_score,
                             score_velocity=score_velocity,
                             distance_to_high_pct=distance_to_high_pct)

        # Entry event
        if allow_entry and not self._in_breakout:
            self._emit_event(SequenceEventType.BREAKOUT, price, confidence, pressure,
                             candidate_state=candidate_state,
                             delta_15s=delta_15s, tps=tps, tps_multiplier=tps_multiplier,
                             buy_ratio=buy_ratio, spread_bps=spread_bps,
                             imbalance_10=imbalance_10,
                             attacks_on_high=attacks_on_high, reclaim_speed=reclaim_speed,
                             grind_consistency=grind_consistency,
                             absorption_score=absorption_score,
                             weak_pullback_score=weak_pullback_score,
                             score_velocity=score_velocity,
                             distance_to_high_pct=distance_to_high_pct)
            self._in_breakout = True
            if seq:
                seq.entry_price = price

        # False breakout event (debounced: max once per 10s)
        now_fb = time.time()
        fb_cooldown = (now_fb - self._last_false_breakout_time) > 10.0
        if false_breakout and fb_cooldown:
            self._last_false_breakout_time = now_fb
            self._emit_event(SequenceEventType.FAILED_BREAKOUT, price, confidence, pressure,
                             candidate_state=candidate_state,
                             delta_15s=delta_15s, tps=tps, tps_multiplier=tps_multiplier,
                             buy_ratio=buy_ratio, spread_bps=spread_bps,
                             imbalance_10=imbalance_10,
                             attacks_on_high=attacks_on_high, reclaim_speed=reclaim_speed,
                             grind_consistency=grind_consistency,
                             absorption_score=absorption_score,
                             weak_pullback_score=weak_pullback_score,
                             score_velocity=score_velocity,
                             distance_to_high_pct=distance_to_high_pct)

        # In position tracking
        if in_position and seq and seq.entry_price == 0:
            seq.entry_price = price

        self._last_state = candidate_state
        self._last_attacks = attacks_on_high
        self._last_absorption = absorption_score

    def record_exit(self, price: float, pnl: float, reason: str = "") -> None:
        """Record exit event and finalize sequence."""
        if self._current_sequence is None:
            return
        now = time.monotonic()
        seq = self._current_sequence
        confidence = seq.max_confidence
        pressure = seq.max_pressure

        self._emit_event(SequenceEventType.EXIT, price, confidence, pressure,
                         candidate_state=self._last_state,
                         metadata={"reason": reason, "pnl": pnl})
        seq.exit_price = price
        seq.pnl = pnl
        seq.outcome = "profitable" if pnl > 0 else "loss"
        self._in_breakout = False
        self._finalize_sequence()

    def _emit_event(
        self,
        event_type: SequenceEventType,
        price: float,
        confidence: float,
        pressure: float,
        candidate_state: str = "",
        delta_15s: float = 0.0,
        tps: float = 0.0,
        tps_multiplier: float = 0.0,
        buy_ratio: float = 0.0,
        spread_bps: float = 0.0,
        imbalance_10: float = 0.0,
        attacks_on_high: int = 0,
        reclaim_speed: float = 0.0,
        grind_consistency: float = 0.0,
        absorption_score: float = 0.0,
        weak_pullback_score: float = 0.0,
        score_velocity: float = 0.0,
        distance_to_high_pct: float = 0.0,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Emit a sequence event with debouncing."""
        now = time.monotonic()
        if now - self._last_event_time < self._event_cooldown:
            return
        self._last_event_time = now

        if self._current_sequence is None:
            return

        # Calculate duration from last event
        duration = 0.0
        if self._current_sequence.events:
            duration = now - self._current_sequence.events[-1].timestamp

        event = SequenceEvent(
            event_type=event_type,
            timestamp=now,
            price=price,
            confidence=confidence,
            pressure=pressure,
            delta_15s=delta_15s,
            tps=tps,
            tps_multiplier=tps_multiplier,
            buy_ratio=buy_ratio,
            spread_bps=spread_bps,
            imbalance_10=imbalance_10,
            attacks_on_high=attacks_on_high,
            reclaim_speed=reclaim_speed,
            grind_consistency=grind_consistency,
            absorption_score=absorption_score,
            weak_pullback_score=weak_pullback_score,
            score_velocity=score_velocity,
            distance_to_high_pct=distance_to_high_pct,
            candidate_state=candidate_state,
            duration=duration,
            metadata=metadata or {},
        )
        self._current_sequence.events.append(event)

    def _start_new_sequence(self) -> None:
        """Begin recording a new buildup sequence."""
        self._sequence_id += 1
        seq = BehavioralSequence(
            id=f"{self._symbol}_{int(time.time())}_{self._sequence_id}",
            symbol=self._symbol,
            start_time=time.monotonic(),
        )
        self._current_sequence = seq
        self._confidence_samples = []
        self._pressure_samples = []
        self._last_state = ""
        self._last_attacks = 0
        self._last_absorption = 0.0
        self._in_breakout = False

    def _finalize_sequence(self) -> None:
        """Close current sequence and store it."""
        if self._current_sequence is None:
            return
        seq = self._current_sequence
        if not seq.events:
            return
        seq.end_time = time.monotonic()
        seq.duration = seq.end_time - seq.start_time
        self._sequences.append(seq)
        self._current_sequence = None

    # ------------------------------------------------------------------
    # Data access
    # ------------------------------------------------------------------
    @property
    def current_sequence(self) -> BehavioralSequence | None:
        return self._current_sequence

    @property
    def sequences(self) -> list[BehavioralSequence]:
        return list(self._sequences)

    @property
    def recent_sequences(self, n: int = 10) -> list[BehavioralSequence]:
        return list(self._sequences)[-n:]

    def sequences_with_outcome(self, outcome: str) -> list[BehavioralSequence]:
        return [s for s in self._sequences if s.outcome == outcome]

    def sequences_with_tag(self, tag: str) -> list[BehavioralSequence]:
        return [s for s in self._sequences if tag in s.tags]

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    def export_sequence(self, seq: BehavioralSequence) -> str:
        """Export a single sequence to JSON."""
        data = seq.to_dict()
        path = self._export_dir / f"{seq.id}.json"
        path.write_text(json.dumps(data, indent=2))
        return str(path)

    def export_all(self) -> int:
        """Export all completed sequences. Returns count."""
        count = 0
        for seq in self._sequences:
            if seq.outcome != "unknown":
                self.export_sequence(seq)
                count += 1
        return count

    def export_ml_dataset(self, path: str | None = None) -> str:
        """Export all sequences as a flat ML-ready JSONL dataset."""
        if path is None:
            path = str(self._export_dir / "ml_dataset.jsonl")
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w") as f:
            for seq in self._sequences:
                f.write(json.dumps(seq.to_dict()) + "\n")
        return str(out_path)

    def sequence_summary_stats(self) -> dict[str, Any]:
        """Return aggregate statistics about recorded sequences."""
        if not self._sequences:
            return {}
        outcomes = [s.outcome for s in self._sequences]
        breakout_count = sum(1 for s in self._sequences if s.outcome in ("profitable", "loss"))
        profitable = sum(1 for s in self._sequences if s.outcome == "profitable")
        return {
            "total_sequences": len(self._sequences),
            "breakouts": breakout_count,
            "profitable": profitable,
            "winrate": profitable / max(breakout_count, 1) * 100,
            "avg_duration": sum(s.duration for s in self._sequences) / max(len(self._sequences), 1),
            "avg_max_confidence": sum(s.max_confidence for s in self._sequences) / max(len(self._sequences), 1),
            "avg_max_pressure": sum(s.max_pressure for s in self._sequences) / max(len(self._sequences), 1),
            "outcome_distribution": {k: outcomes.count(k) for k in set(outcomes)},
        }

    def clear(self) -> None:
        self._sequences.clear()
        self._current_sequence = None
