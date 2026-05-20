"""Replay engine — records and replays full buildup behavior frame-by-frame.

Stores compressed frames with all metrics for debugging, analysis, and comparison.
Supports play/pause, step, speed control, and jump-to-breakout.
"""
from __future__ import annotations

import json
import time
from collections import deque
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Callable


@dataclass
class ReplayFrame:
    """Single evaluation frame — complete market + pressure snapshot."""
    timestamp: float = 0.0
    elapsed: float = 0.0
    price: float = 0.0
    bid: float = 0.0
    ask: float = 0.0
    spread_bps: float = 0.0

    # Pressure metrics
    pressure_persistence: float = 0.0
    breakout_confidence: float = 0.0
    score_velocity_1s: float = 0.0
    score_acceleration: float = 0.0
    candidate_state: str = ""

    # Tape
    tps: float = 0.0
    tps_multiplier: float = 0.0
    vps: float = 0.0
    buy_ratio: float = 0.5
    burst_detected: bool = False

    # Delta
    delta_15s: float = 0.0
    delta_velocity: float = 0.0
    buy_pressure_15s: float = 0.0

    # Orderbook
    imbalance_10: float = 0.0
    weighted_imb: float = 0.0
    bid_vol_10: float = 0.0
    ask_vol_10: float = 0.0
    stacked_bids: bool = False

    # High tracking
    attacks_on_high: int = 0
    reclaim_speed: float = 0.0
    reclaim_count: int = 0
    grind_consistency: float = 0.0
    absorption_score: float = 0.0
    weak_pullback_score: float = 0.0
    uptick_ratio: float = 0.0
    distance_to_high_pct: float = 0.0
    high_5m: float = 0.0

    # Microstructure
    sweep: bool = False
    absorption: bool = False
    spoof: bool = False
    regime: str = ""

    # Entry
    allow_entry: bool = False
    entry_side: str = ""
    reject_reason: str = ""

    def to_compact(self) -> str:
        """Serialize to a compact JSON line."""
        d = asdict(self)
        return json.dumps(d, separators=(",", ":"))


@dataclass
class ReplaySession:
    """Complete replay session with frames and metadata."""
    id: str = ""
    symbol: str = ""
    start_time: float = 0.0
    end_time: float = 0.0
    frame_count: int = 0
    duration_sec: float = 0.0
    breakout_frame: int = -1
    failed_breakout_frames: list[int] = field(default_factory=list)
    frames: list[ReplayFrame] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "symbol": self.symbol,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "frame_count": self.frame_count,
            "duration_sec": self.duration_sec,
            "breakout_frame": self.breakout_frame,
            "failed_breakout_frames": self.failed_breakout_frames,
        }

    def frame_at(self, index: int) -> ReplayFrame | None:
        if 0 <= index < len(self.frames):
            return self.frames[index]
        return None

    def frames_between(self, start: int, end: int) -> list[ReplayFrame]:
        return self.frames[start:end]


class ReplayEngine:
    """Records realtime evaluation frames and replays them.

    Recording: automatically captures frames from the evaluation pipeline.
    Replay: frame-by-frame navigation with play/pause/step/speed control.
    """

    def __init__(self, max_frames: int = 50000, export_dir: str = "data/behavioral/replays") -> None:
        self._current_session: ReplaySession | None = None
        self._max_frames = max_frames
        self._export_dir = Path(export_dir)
        self._export_dir.mkdir(parents=True, exist_ok=True)
        self._session_id: int = 0
        self._symbol: str = ""

        # Replay state
        self._replay_index: int = 0
        self._replay_speed: float = 1.0
        self._replay_paused: bool = False
        self._replay_cb: Callable[[ReplayFrame], None] | None = None
        self._replay_task: Any = None  # asyncio task reference

        # Frame counters for indexing
        self._total_frames_recorded: int = 0
        self._breakout_detected: bool = False

    def set_symbol(self, symbol: str) -> None:
        self._symbol = symbol

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------
    def start_recording(self) -> None:
        """Begin a new recording session."""
        self._session_id += 1
        self._current_session = ReplaySession(
            id=f"{self._symbol}_{int(time.time())}_{self._session_id}",
            symbol=self._symbol,
            start_time=time.monotonic(),
        )
        self._total_frames_recorded = 0
        self._breakout_detected = False

    def stop_recording(self) -> ReplaySession | None:
        """Stop recording and return the session."""
        if self._current_session:
            self._current_session.end_time = time.monotonic()
            self._current_session.duration_sec = (
                self._current_session.end_time - self._current_session.start_time
            )
        session = self._current_session
        self._current_session = None
        return session

    def record_frame(
        self,
        price: float,
        bid: float,
        ask: float,
        spread_bps: float,
        pressure: float,
        confidence: float,
        score_velocity: float,
        score_acceleration: float,
        candidate_state: str,
        tps: float,
        tps_multiplier: float,
        vps: float,
        buy_ratio: float,
        burst_detected: bool,
        delta_15s: float,
        delta_velocity: float,
        buy_pressure: float,
        imbalance_10: float,
        weighted_imb: float,
        bid_vol: float,
        ask_vol: float,
        stacked_bids: bool,
        attacks: int,
        reclaim_speed: float,
        reclaim_count: int,
        grind_consistency: float,
        absorption_score: float,
        weak_pullback_score: float,
        uptick_ratio: float,
        distance_to_high_pct: float,
        high_5m: float,
        sweep: bool,
        absorption: bool,
        spoof: bool,
        regime: str,
        allow_entry: bool,
        entry_side: str,
        reject_reason: str,
    ) -> None:
        """Record a single evaluation frame."""
        if self._current_session is None:
            return
        if len(self._current_session.frames) >= self._max_frames:
            return

        now = time.monotonic()
        frame = ReplayFrame(
            timestamp=now,
            elapsed=now - self._current_session.start_time,
            price=price, bid=bid, ask=ask, spread_bps=spread_bps,
            pressure_persistence=pressure,
            breakout_confidence=confidence,
            score_velocity_1s=score_velocity,
            score_acceleration=score_acceleration,
            candidate_state=candidate_state,
            tps=tps, tps_multiplier=tps_multiplier,
            vps=vps, buy_ratio=buy_ratio, burst_detected=burst_detected,
            delta_15s=delta_15s, delta_velocity=delta_velocity,
            buy_pressure_15s=buy_pressure,
            imbalance_10=imbalance_10, weighted_imb=weighted_imb,
            bid_vol_10=bid_vol, ask_vol_10=ask_vol,
            stacked_bids=stacked_bids,
            attacks_on_high=attacks, reclaim_speed=reclaim_speed,
            reclaim_count=reclaim_count,
            grind_consistency=grind_consistency,
            absorption_score=absorption_score,
            weak_pullback_score=weak_pullback_score,
            uptick_ratio=uptick_ratio,
            distance_to_high_pct=distance_to_high_pct,
            high_5m=high_5m,
            sweep=sweep, absorption=absorption, spoof=spoof,
            regime=regime,
            allow_entry=allow_entry, entry_side=entry_side,
            reject_reason=reject_reason,
        )
        self._current_session.frames.append(frame)
        self._total_frames_recorded += 1

        # Index breakout frames
        if allow_entry and not self._breakout_detected:
            self._current_session.breakout_frame = len(self._current_session.frames) - 1
            self._breakout_detected = True

    @property
    def total_frames(self) -> int:
        return self._total_frames_recorded

    @property
    def is_recording(self) -> bool:
        return self._current_session is not None

    # ------------------------------------------------------------------
    # Replay
    # ------------------------------------------------------------------
    def load_session(self, session: ReplaySession) -> None:
        """Load a session for replay."""
        self._current_session = session
        self._replay_index = 0
        self._replay_paused = False
        self._replay_speed = 1.0

    def load_from_file(self, path: str) -> ReplaySession | None:
        """Load a replay session from a JSON file."""
        p = Path(path)
        if not p.exists():
            return None
        data = json.loads(p.read_text())
        session = ReplaySession(
            id=data["id"],
            symbol=data.get("symbol", ""),
            start_time=data.get("start_time", 0),
            end_time=data.get("end_time", 0),
            frame_count=len(data.get("frames", [])),
            duration_sec=data.get("duration_sec", 0),
            breakout_frame=data.get("breakout_frame", -1),
        )
        for fd in data.get("frames", []):
            session.frames.append(ReplayFrame(**fd))
        self.load_session(session)
        return session

    @property
    def current_frame(self) -> ReplayFrame | None:
        if self._current_session and 0 <= self._replay_index < len(self._current_session.frames):
            return self._current_session.frames[self._replay_index]
        return None

    @property
    def replay_index(self) -> int:
        return self._replay_index

    @property
    def total_replay_frames(self) -> int:
        if self._current_session:
            return len(self._current_session.frames)
        return 0

    @property
    def replay_speed(self) -> float:
        return self._replay_speed

    @property
    def is_paused(self) -> bool:
        return self._replay_paused

    def play(self) -> None:
        self._replay_paused = False

    def pause(self) -> None:
        self._replay_paused = True

    def toggle_pause(self) -> None:
        self._replay_paused = not self._replay_paused

    def step_forward(self) -> ReplayFrame | None:
        """Advance one frame."""
        if self._current_session is None:
            return None
        if self._replay_index < len(self._current_session.frames) - 1:
            self._replay_index += 1
        return self.current_frame

    def step_backward(self) -> ReplayFrame | None:
        """Go back one frame."""
        self._replay_index = max(0, self._replay_index - 1)
        return self.current_frame

    def set_speed(self, speed: float) -> None:
        self._replay_speed = max(0.1, min(10.0, speed))

    def jump_to_frame(self, index: int) -> ReplayFrame | None:
        if self._current_session and 0 <= index < len(self._current_session.frames):
            self._replay_index = index
        return self.current_frame

    def jump_to_breakout(self) -> ReplayFrame | None:
        if self._current_session and self._current_session.breakout_frame >= 0:
            self._replay_index = self._current_session.breakout_frame
        return self.current_frame

    def jump_to_failed(self, n: int = 0) -> ReplayFrame | None:
        """Jump to the Nth failed breakout frame."""
        if self._current_session:
            fails = self._current_session.failed_breakout_frames
            if 0 <= n < len(fails):
                self._replay_index = fails[n]
        return self.current_frame

    def frames_around(self, center: int, window: int = 30) -> list[ReplayFrame]:
        """Get frames centered around an index."""
        if self._current_session is None:
            return []
        start = max(0, center - window)
        end = min(len(self._current_session.frames), center + window)
        return self._current_session.frames[start:end]

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    def export_session(self, session: ReplaySession | None = None) -> str:
        """Export a replay session to compressed JSON."""
        s = session or self._current_session
        if s is None:
            return ""
        data = s.to_dict()
        data["frames"] = [f.to_compact() for f in s.frames]
        path = self._export_dir / f"{s.id}.json"
        path.write_text(json.dumps(data, separators=(",", ":")))
        return str(path)

    def clear(self) -> None:
        self._current_session = None
