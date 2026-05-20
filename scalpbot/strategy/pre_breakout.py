"""Pre-breakout acceleration detector — delegates to HighPressureTracker.

Keeps backward-compatible PreBreakoutSignal for breakout_engine.py glue code.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field

from scalpbot.orderbook.reconstructor import OrderbookMetrics
from scalpbot.orderflow.delta import DeltaMetrics
from scalpbot.orderflow.liquidity import LiquidityMetrics
from scalpbot.strategy.tape_speed import TapeMetrics
from scalpbot.strategy.high_pressure_tracker import HighPressureTracker


class PreBreakoutPhase:
    IDLE = "idle"
    ACCUMULATING = "accumulating"
    COMPRESSING = "compressing"
    ACCELERATING = "accelerating"
    PRE_BREAKOUT = "pre_breakout"
    BREAKOUT = "breakout"
    IMPULSE = "impulse"
    EXHAUSTION = "exhaustion"


@dataclass
class PreBreakoutSignal:
    phase: str = PreBreakoutPhase.IDLE
    phase_description: str = ""

    near_high_5m: bool = False
    near_multi_candle_high: bool = False
    multi_candle_high: float = 0.0
    compression_detected: bool = False
    tps_accelerating: bool = False
    aggressive_buy_flow: bool = False
    ask_liquidity_pulling: bool = False
    false_breakout: bool = False

    distance_to_high_pct: float = 0.0
    high_5m: float = 0.0
    current_price: float = 0.0

    range_high: float = 0.0
    range_low: float = 0.0
    range_pct: float = 0.0
    spread_bps: float = 0.0
    higher_lows: bool = False

    tps_current: float = 0.0
    tps_baseline: float = 0.0
    tps_multiplier: float = 0.0
    buy_delta_15s: float = 0.0
    buy_ratio: float = 0.5
    delta_velocity: float = 0.0
    burst_detected: bool = False
    accel_score: float = 0.0

    bid_vol_10: float = 0.0
    ask_vol_10: float = 0.0
    top_ask_changed: bool = False
    ask_levels_count: int = 0
    stacked_bids: bool = False
    imbalance_10: float = 0.0
    weighted_imb: float = 0.0
    sweep_detected: bool = False
    absorption_detected: bool = False
    spoof_detected: bool = False

    confidence_pct: float = 0.0
    absorbed_breakout: bool = False
    cum_buy_vol: float = 0.0
    cum_delta: float = 0.0
    best_tps_multiplier: float = 0.0
    best_delta_15s: float = 0.0
    best_buy_ratio: float = 0.0
    max_confidence_15s: float = 0.0

    allow_entry: bool = False
    entry_side: str = "neutral"
    signal_strength: float = 0.0
    reject_reason: str = ""
    gates_detail: str = ""

    # New pressure metrics (populated from HighPressureTracker)
    pressure_persistence: float = 0.0
    breakout_confidence: float = 0.0
    score_velocity_1s: float = 0.0
    score_velocity_5s: float = 0.0
    score_acceleration: float = 0.0
    attacks_on_high: int = 0
    high_updates_count: int = 0
    time_near_high_pct: float = 0.0
    reclaim_speed: float = 0.0
    reclaim_count: int = 0
    grind_consistency: float = 0.0
    absorption_score: float = 0.0
    weak_pullback_score: float = 0.0
    uptick_ratio: float = 0.0
    candidate_state: str = ""


@dataclass
class PreBreakoutState:
    phase: str = PreBreakoutPhase.IDLE
    high_5m: float = 0.0
    low_5m: float = 0.0
    candle_open: float = 0.0
    last_phase_change: float = 0.0
    phases_in_cycle: list[str] = field(default_factory=list)
    entry_fired_this_cycle: bool = False
    range_highs: deque[float] = field(default_factory=lambda: deque(maxlen=10))
    range_lows: deque[float] = field(default_factory=lambda: deque(maxlen=10))
    last_signal: PreBreakoutSignal = field(default_factory=PreBreakoutSignal)
    setup_start_time: float = 0.0

    @property
    def setup_duration(self) -> float:
        if self.setup_start_time > 0:
            return time.monotonic() - self.setup_start_time
        return 0.0


class PreBreakoutDetector:
    """Thin wrapper around HighPressureTracker — backward-compatible interface."""

    def __init__(
        self,
        distance_to_high_pct: float = 0.15,
        tps_multiplier_min: float = 1.7,
        buy_ratio_min: float = 0.55,
        range_max_pct: float = 0.45,
        phase_hysteresis_sec: float = 2.0,
        memory_window_sec: float = 15.0,
        candle_high_lookback: int = 3,
        candle_maturity_sec: float = 15.0,
    ) -> None:
        self._tracker = HighPressureTracker(
            distance_to_high_pct=distance_to_high_pct,
            tps_multiplier_min=tps_multiplier_min,
            buy_ratio_min=buy_ratio_min,
            range_max_pct=range_max_pct,
            memory_window_sec=memory_window_sec,
            candle_high_lookback=candle_high_lookback,
            candle_maturity_sec=candle_maturity_sec,
        )
        self._state = PreBreakoutState()
        self._price_history: deque[float] = deque(maxlen=40)
        self._phase_hysteresis_sec = phase_hysteresis_sec
        self._phase_entered_at: float = 0.0
        self._range_max_pct = range_max_pct
        self._distance_to_high_pct = distance_to_high_pct
        self._tps_multiplier_min = tps_multiplier_min
        self._last_false_breakout_log: float = 0.0
        self._buy_ratio_min = buy_ratio_min
        self._candle_maturity_sec = candle_maturity_sec
        self._memory_window_sec = memory_window_sec

    @property
    def state(self) -> PreBreakoutState:
        return self._state

    @property
    def phase(self) -> str:
        return self._state.phase

    def on_kline(self, high: float, low: float, open_px: float, close: float) -> None:
        self._tracker.on_kline(high, low, open_px, close)
        self._state.high_5m = high
        self._state.low_5m = low
        self._state.candle_open = open_px

    def update_score(self, total_score: float) -> None:
        self._tracker.update_score(total_score)

    def score_velocity(self) -> tuple[float, float, float]:
        sig = self._tracker.last_signal
        return (sig.score_velocity_1s, sig.score_velocity_5s, sig.score_acceleration)

    def evaluate(
        self,
        price: float,
        tape: TapeMetrics,
        delta: DeltaMetrics,
        obm: OrderbookMetrics,
        liq: LiquidityMetrics,
        regime: str,
    ) -> PreBreakoutSignal:
        # Delegate to pressure tracker
        hp = self._tracker.evaluate(
            price=price, tape=tape, delta=delta, obm=obm, liq=liq, regime=regime,
        )

        # Map back to PreBreakoutSignal
        sig = PreBreakoutSignal()
        sig.current_price = price
        sig.high_5m = hp.current_5m_high
        sig.multi_candle_high = hp.multi_candle_high
        sig.distance_to_high_pct = hp.distance_to_high_pct
        sig.near_high_5m = hp.near_high
        sig.near_multi_candle_high = hp.near_high and hp.multi_candle_high > hp.current_5m_high

        # Derive backward-compat binary fields from pressure metrics
        sig.compression_detected = hp.grind_consistency > 0.3 or hp.weak_pullback_score > 0.5
        sig.higher_lows = hp.micro_higher_lows >= 1

        sig.tps_current = tape.trades_per_second
        sig.tps_baseline = tape.baseline_tps
        sig.tps_multiplier = tape.trades_per_second / max(tape.baseline_tps, 0.001) if tape.baseline_tps > 0 else 0.0
        sig.tps_accelerating = sig.tps_multiplier >= self._tps_multiplier_min or (
            tape.baseline_tps > 30 and sig.tps_multiplier >= 1.3
        )
        sig.buy_delta_15s = delta.delta_15s
        sig.buy_ratio = tape.buy_ratio
        sig.delta_velocity = delta.delta_velocity
        sig.aggressive_buy_flow = (
            (delta.buy_pressure_15s > 1.2 and delta.delta_15s > 0 and (tape.buy_ratio >= self._buy_ratio_min or delta.delta_velocity > 50))
            or (tape.buy_ratio >= 0.65 and tape.trades_per_second > 50)
        )

        sig.bid_vol_10 = obm.bid_vol_10
        sig.ask_vol_10 = obm.ask_vol_10
        sig.ask_levels_count = obm.ask_levels
        sig.stacked_bids = obm.stacked_bids
        sig.imbalance_10 = obm.imbalance_10
        sig.weighted_imb = obm.weighted_imb
        sig.ask_liquidity_pulling = obm.stacked_bids or (
            obm.bid_vol_10 > 0 and obm.ask_vol_10 > 0
            and obm.bid_vol_10 / max(obm.ask_vol_10, 1e-12) > 1.3
        ) or liq.ask_liquidity_shifting
        sig.spread_bps = obm.spread_bps

        sig.sweep_detected = liq.sweep_detected
        sig.absorption_detected = liq.absorption_detected
        sig.spoof_detected = liq.spoof_detected

        # False breakout (debounced: max once per 30s to prevent sticky flags)
        strong_buy = sig.buy_ratio >= 0.65 and sig.tps_multiplier > 1.0
        raw_false_breakout = liq.spoof_detected or (
            sig.near_high_5m and sig.distance_to_high_pct < -0.05
            and (delta.delta_15s < -50 or obm.imbalance_10 < -0.3)
            and not strong_buy
        )
        now_fb = time.time()
        if raw_false_breakout and (now_fb - self._last_false_breakout_log) > 30.0:
            sig.false_breakout = True
            self._last_false_breakout_log = now_fb
        else:
            sig.false_breakout = False
        sig.burst_detected = tape.burst_detected

        # Confidence / pressure
        sig.confidence_pct = hp.breakout_confidence
        sig.accel_score = self._tracker.accel_strength
        sig.signal_strength = hp.breakout_confidence
        sig.absorbed_breakout = hp.absorption_score > 0.4

        # Pressure-specific fields
        sig.pressure_persistence = hp.pressure_persistence
        sig.breakout_confidence = hp.breakout_confidence
        sig.score_velocity_1s = hp.score_velocity_1s
        sig.score_velocity_5s = hp.score_velocity_5s
        sig.score_acceleration = hp.score_acceleration
        sig.attacks_on_high = hp.attacks_on_high
        sig.high_updates_count = hp.high_updates_count
        sig.time_near_high_pct = hp.time_near_high_pct
        sig.reclaim_speed = hp.reclaim_speed
        sig.reclaim_count = hp.reclaim_count
        sig.grind_consistency = hp.grind_consistency
        sig.absorption_score = hp.absorption_score
        sig.weak_pullback_score = hp.weak_pullback_score
        sig.uptick_ratio = hp.uptick_ratio
        sig.candidate_state = hp.candidate_state

        # Phase (map from pressure phase)
        phase_map = {
            "observing": PreBreakoutPhase.IDLE,
            "accumulating": PreBreakoutPhase.ACCUMULATING,
            "compressing": PreBreakoutPhase.COMPRESSING,
            "accelerating": PreBreakoutPhase.ACCELERATING,
            "candidate": PreBreakoutPhase.ACCELERATING,
            "ready": PreBreakoutPhase.PRE_BREAKOUT,
        }
        sig.phase = phase_map.get(hp.candidate_state, PreBreakoutPhase.IDLE)
        sig.phase_description = hp.phase_description
        self._state.phase = sig.phase

        # Track setup start time (first non-IDLE phase)
        if sig.phase != PreBreakoutPhase.IDLE and self._state.setup_start_time == 0:
            self._state.setup_start_time = time.monotonic()

        # Entry decision
        sig.allow_entry = hp.allow_entry
        sig.entry_side = hp.entry_side
        sig.reject_reason = hp.reject_reason

        # Range (keep for backward compat)
        recent = list(self._price_history)
        self._price_history.append(price)
        if len(recent) >= 10:
            sig.range_high = max(recent)
            sig.range_low = min(recent)
            mid = price if price > 0 else 1
            sig.range_pct = (sig.range_high - sig.range_low) / mid * 100
        else:
            sig.range_pct = 999.0

        # Gates detail
        sig.gates_detail = hp.gates_detail

        # Momentum memory (best values)
        sig.best_tps_multiplier = hp.best_tps_recent
        sig.best_delta_15s = hp.best_delta_recent
        sig.best_buy_ratio = hp.best_buy_ratio_recent
        sig.max_confidence_15s = hp.best_confidence_recent

        self._state.last_signal = sig
        return sig

    def mark_entry_fired(self) -> None:
        self._tracker.mark_entry_fired()
        self._state.entry_fired_this_cycle = True

    def on_failed_breakout(self) -> None:
        self._tracker.on_failed_breakout()
        self._state.setup_start_time = 0.0

    def reset_cycle(self) -> None:
        self._state.setup_start_time = 0.0
