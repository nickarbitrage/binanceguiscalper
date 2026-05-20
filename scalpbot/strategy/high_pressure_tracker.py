"""High-pressure breakout tracker — persistent pressure & continuous high attack detection.

Replaces rigid binary gate logic with a continuous pressure persistence model.
Thinks like a discretionary tape trader, not a static condition checker.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field

from scalpbot.orderbook.reconstructor import OrderbookMetrics
from scalpbot.orderflow.delta import DeltaMetrics
from scalpbot.orderflow.liquidity import LiquidityMetrics
from scalpbot.strategy.tape_speed import TapeMetrics


# ---------------------------------------------------------------------------
# Soft phases — overlapping, probabilistic, no hard sequential requirement
# ---------------------------------------------------------------------------
class PressurePhase:
    OBSERVING = "observing"
    ACCUMULATING = "accumulating"
    COMPRESSING = "compressing"
    ACCELERATING = "accelerating"
    CANDIDATE = "candidate"
    READY = "ready"


# ---------------------------------------------------------------------------
# Output signal — everything the breakout engine needs to decide
# ---------------------------------------------------------------------------
@dataclass
class HighPressureSignal:
    # --- Core confidence (0-100) ---
    pressure_persistence: float = 0.0      # stored energy, decays slowly
    breakout_confidence: float = 0.0       # final weighted entry confidence
    score_velocity_1s: float = 0.0
    score_velocity_3s: float = 0.0
    score_velocity_5s: float = 0.0
    score_acceleration: float = 0.0        # change of velocity

    # --- High attack tracking ---
    attacks_on_high: int = 0
    high_updates_count: int = 0
    high_refresh_frequency: float = 0.0
    time_near_high_pct: float = 0.0
    consecutive_micro_highs: int = 0
    time_since_last_rejection: float = 0.0
    rejection_strength_decay: float = 0.0

    # --- Pullback quality ---
    pullback_depth_avg: float = 0.0
    pullback_depth_last: float = 0.0
    pullback_speed: float = 0.0
    pullback_delta: float = 0.0
    pullback_tps: float = 0.0
    weak_pullback_score: float = 0.0    # 0-1: higher = weaker (bullish)

    # --- Reclaim ---
    reclaim_speed: float = 0.0
    reclaim_consistency: float = 0.0    # 0-1
    reclaim_count: int = 0

    # --- Grind / staircase ---
    grind_consistency: float = 0.0      # 0-1
    staircase_angle: float = 0.0
    uptick_ratio: float = 0.0
    micro_higher_highs: int = 0
    micro_higher_lows: int = 0

    # --- Absorption ---
    absorption_score: float = 0.0       # 0-1
    absorption_duration: float = 0.0
    seller_failures: int = 0

    # --- Momentum memory (rolling bests over 15s) ---
    best_pressure_recent: float = 0.0
    best_confidence_recent: float = 0.0
    best_tps_recent: float = 0.0
    best_delta_recent: float = 0.0
    best_buy_ratio_recent: float = 0.0

    # --- High info ---
    current_5m_high: float = 0.0
    multi_candle_high: float = 0.0
    distance_to_high_pct: float = 0.0
    near_high: bool = False

    # --- Entry state ---
    candidate_state: str = PressurePhase.OBSERVING
    allow_entry: bool = False
    entry_side: str = "neutral"
    reject_reason: str = ""

    # --- Legacy compat for glue code ---
    phase: str = "idle"
    phase_description: str = ""
    signal_strength: float = 0.0
    gates_detail: str = ""


@dataclass
class _PressureState:
    """Internal tracker state — not exposed outside the module."""
    candidate_state: str = PressurePhase.OBSERVING
    last_phase_change: float = 0.0
    entry_fired_this_cycle: bool = False
    high_5m: float = 0.0
    multi_candle_high: float = 0.0
    has_candle: bool = False


def _ema(current: float, target: float, alpha: float) -> float:
    return current + alpha * (target - current)


class HighPressureTracker:
    """Tracks persistent breakout pressure like a discretionary tape trader.

    Core philosophy:
      PERSISTENCE + PRESSURE + RECLAIM + CONTINUITY
      over
      STATIC FILTERS
    """

    def __init__(
        self,
        distance_to_high_pct: float = 0.15,
        tps_multiplier_min: float = 1.7,
        buy_ratio_min: float = 0.55,
        range_max_pct: float = 0.45,
        memory_window_sec: float = 15.0,
        candle_high_lookback: int = 3,
        candle_maturity_sec: float = 15.0,
        pressure_decay_rate: float = 0.15,
        reclaim_window_sec: float = 3.0,
    ) -> None:
        self._distance_to_high_pct = distance_to_high_pct
        self._tps_multiplier_min = tps_multiplier_min
        self._buy_ratio_min = buy_ratio_min
        self._range_max_pct = range_max_pct
        self._memory_window_sec = memory_window_sec
        self._candle_maturity_sec = candle_maturity_sec
        self._pressure_decay_rate = pressure_decay_rate      # how fast pressure fades
        self._reclaim_window_sec = reclaim_window_sec

        # --- Price / high tracking ---
        self._high_5m: float = 0.0
        self._candle_highs: deque[float] = deque(maxlen=candle_high_lookback)
        self._multi_candle_high: float = 0.0
        self._candle_start_time: float = 0.0
        self._price_history: deque[float] = deque(maxlen=40)

        # --- Micro price tracking for grind / staircase ---
        self._micro_prices: deque[float] = deque(maxlen=200)
        self._micro_times: deque[float] = deque(maxlen=200)

        # --- High attack tracking ---
        self._high_updates_count: int = 0
        self._last_high_update_time: float = 0.0
        self._high_refresh_times: deque[float] = deque(maxlen=20)
        self._consecutive_micro_highs: int = 0
        self._last_micro_high: float = 0.0
        self._attacks_on_high: int = 0
        self._last_attack_time: float = 0.0
        self._attack_times: deque[float] = deque(maxlen=30)
        self._time_near_high_start: float = 0.0
        self._total_time_near_high: float = 0.0
        self._total_eval_time: float = 0.001

        # --- Pullback tracking ---
        self._pullback_depths: deque[float] = deque(maxlen=10)
        self._pullback_speeds: deque[float] = deque(maxlen=10)
        self._pullback_deltas: deque[float] = deque(maxlen=10)
        self._pullback_tps_values: deque[float] = deque(maxlen=10)
        self._in_pullback: bool = False
        self._pullback_start_price: float = 0.0
        self._pullback_start_time: float = 0.0
        self._local_high_before_pullback: float = 0.0

        # --- Reclaim tracking ---
        self._reclaim_speeds: deque[float] = deque(maxlen=10)
        self._reclaim_count: int = 0
        self._last_reclaim_time: float = 0.0
        self._reclaim_times: deque[float] = deque(maxlen=10)

        # --- Rejection tracking ---
        self._last_rejection_time: float = 0.0
        self._rejection_strengths: deque[float] = deque(maxlen=5)

        # --- Grind / staircase ---
        self._uptick_count: int = 0
        self._downtick_count: int = 0
        self._micro_higher_highs: int = 0
        self._micro_higher_lows: int = 0
        self._last_micro_low: float = 0.0
        self._segment_lows: deque[float] = deque(maxlen=10)
        self._segment_highs: deque[float] = deque(maxlen=10)

        # --- Absorption ---
        self._absorption_start_time: float = 0.0
        self._absorption_score: float = 0.0
        self._seller_failures: int = 0
        self._consecutive_buy_pressure: int = 0
        self._absorption_events: int = 0

        # --- Persistence ---
        self._pressure_persistence: float = 0.0

        # --- Score velocity ---
        self._score_history: deque[tuple[float, float]] = deque(maxlen=60)

        # --- Momentum memory (rolling bests) ---
        self._metric_memory: deque[tuple[float, float, float, float, float]] = deque(maxlen=300)

        # --- Accel strength ---
        self._accel_strength: float = 0.0

        # --- Trap recovery ---
        self._reclaim_after_fail: bool = False
        self._reclaim_fail_time: float = 0.0
        self._failed_breakout_time: float = 0.0
        self._last_fail_reason: str = ""
        self._last_fail_score: float = 0.0

        # Phase rank for hysteresis (higher = more advanced)
        self._phase_rank = {
            PressurePhase.OBSERVING: 0,
            PressurePhase.ACCUMULATING: 1,
            PressurePhase.COMPRESSING: 2,
            PressurePhase.ACCELERATING: 3,
            PressurePhase.CANDIDATE: 4,
            PressurePhase.READY: 5,
        }

        # --- State ---
        self._state = _PressureState()
        self._last_signal: HighPressureSignal = HighPressureSignal()
        self._init_time: float = time.monotonic()
        self._eval_count: int = 0

    # ------------------------------------------------------------------
    # Public properties
    # ------------------------------------------------------------------
    @property
    def state(self) -> _PressureState:
        return self._state

    @property
    def candidate_state(self) -> str:
        return self._state.candidate_state

    @property
    def last_signal(self) -> HighPressureSignal:
        return self._last_signal

    @property
    def accel_strength(self) -> float:
        return self._accel_strength

    # ------------------------------------------------------------------
    # Data feed
    # ------------------------------------------------------------------
    def on_kline(self, high: float, low: float, open_px: float, close: float) -> None:
        self._high_5m = high
        self._candle_highs.append(high)
        self._multi_candle_high = max(self._candle_highs)
        self._state.high_5m = high
        self._state.multi_candle_high = self._multi_candle_high
        self._state.has_candle = True
        self._candle_start_time = time.monotonic()

        # Count high updates
        self._high_updates_count += 1
        now = time.monotonic()
        if self._last_high_update_time > 0:
            self._high_refresh_times.append(now - self._last_high_update_time)
        self._last_high_update_time = now

    def update_score(self, total_score: float) -> None:
        self._score_history.append((time.monotonic(), total_score))

    # ------------------------------------------------------------------
    # Core evaluation
    # ------------------------------------------------------------------
    def evaluate(
        self,
        price: float,
        tape: TapeMetrics,
        delta: DeltaMetrics,
        obm: OrderbookMetrics,
        liq: LiquidityMetrics,
        regime: str,
    ) -> HighPressureSignal:
        sig = HighPressureSignal()
        now = time.monotonic()
        self._eval_count += 1
        self._total_eval_time = now - self._init_time

        # Track micro price movements
        self._price_history.append(price)
        self._micro_prices.append(price)
        self._micro_times.append(now)

        # ==============================================================
        # 1. HIGH ATTACK & PROXIMITY TRACKING
        # ==============================================================
        near_high = False
        if self._high_5m > 0:
            dist_pct = (self._high_5m - price) / max(self._high_5m, 1e-12) * 100
            near_high = dist_pct <= self._distance_to_high_pct and price > 0
        else:
            dist_pct = 999.0

        # Multi-candle high check
        multi_near_high = False
        if self._multi_candle_high > 0 and self._multi_candle_high > self._high_5m:
            mdist = (self._multi_candle_high - price) / max(self._multi_candle_high, 1e-12) * 100
            multi_near_high = mdist <= self._distance_to_high_pct and price > 0
        effective_near_high = near_high or multi_near_high

        sig.distance_to_high_pct = dist_pct
        sig.near_high = effective_near_high
        sig.current_5m_high = self._high_5m
        sig.multi_candle_high = self._multi_candle_high

        # Micro high tracking — every time price ticks up near high
        if effective_near_high and price > self._last_micro_high * 0.9999:
            self._consecutive_micro_highs += 1
        elif not effective_near_high:
            self._consecutive_micro_highs = 0
        self._last_micro_high = price
        sig.consecutive_micro_highs = self._consecutive_micro_highs

        # High attack detection — price approaches near proximity then pulls back
        if effective_near_high and (now - self._last_attack_time) > 0.5:
            self._attacks_on_high += 1
            self._attack_times.append(now)
            self._last_attack_time = now
        sig.attacks_on_high = self._attacks_on_high

        # High refresh frequency
        if self._high_refresh_times:
            sig.high_refresh_frequency = 1.0 / max(
                sum(self._high_refresh_times) / len(self._high_refresh_times), 0.001
            )
        sig.high_updates_count = self._high_updates_count

        # Time near high tracking
        if effective_near_high:
            if self._time_near_high_start == 0:
                self._time_near_high_start = now
        else:
            if self._time_near_high_start > 0:
                self._total_time_near_high += now - self._time_near_high_start
                self._time_near_high_start = 0
        total_near = self._total_time_near_high
        if self._time_near_high_start > 0:
            total_near += now - self._time_near_high_start
        sig.time_near_high_pct = total_near / max(self._total_eval_time, 0.001) * 100

        # ==============================================================
        # 2. PULLBACK DETECTION & QUALITY
        # ==============================================================
        recent_prices = list(self._price_history)
        local_high = max(recent_prices[-5:]) if len(recent_prices) >= 5 else price
        local_low = min(recent_prices[-5:]) if len(recent_prices) >= 5 else price

        # Detect pullback: price drops from local high while near high
        if effective_near_high and not self._in_pullback:
            # Starting a pullback check
            self._local_high_before_pullback = local_high
            self._pullback_start_price = price
            self._pullback_start_time = now
            self._in_pullback = True
            self._last_micro_low = price

        elif self._in_pullback:
            pullback_depth = (self._local_high_before_pullback - price) / max(
                self._local_high_before_pullback, 1e-12
            ) * 100
            pullback_elapsed = now - self._pullback_start_time

            if pullback_depth > 0.01 and pullback_elapsed > 0.1:
                # This is a real pullback
                self._pullback_depths.append(pullback_depth)
                self._pullback_speeds.append(pullback_depth / max(pullback_elapsed, 0.001))
                self._pullback_deltas.append(delta.delta_15s)
                self._pullback_tps_values.append(tape.trades_per_second)

                # Check if it was rejected
                self._last_rejection_time = now
                rejection_strength = pullback_depth * tape.buy_ratio  # deeper + more buys = less severe
                self._rejection_strengths.append(rejection_strength)
                sig.rejection_strength_decay = (
                    statistics.mean(self._rejection_strengths) if len(self._rejection_strengths) >= 3
                    else rejection_strength
                )

                # Reset pullback state
                self._in_pullback = False
                self._segment_lows.append(local_low)
                self._segment_highs.append(local_high)

            elif not effective_near_high and pullback_elapsed > 0.5:
                # Price moved away from high — not a pullback, just a rejection
                self._in_pullback = False
                self._last_rejection_time = now
                rej = (self._local_high_before_pullback - price) / max(self._local_high_before_pullback, 1e-12) * 100
                self._rejection_strengths.append(rej)

        if self._pullback_depths:
            sig.pullback_depth_avg = sum(self._pullback_depths) / len(self._pullback_depths)
            sig.pullback_depth_last = self._pullback_depths[-1]
        if self._pullback_speeds:
            sig.pullback_speed = sum(self._pullback_speeds) / len(self._pullback_speeds)
        if self._pullback_deltas:
            sig.pullback_delta = sum(self._pullback_deltas) / len(self._pullback_deltas)
        if self._pullback_tps_values:
            sig.pullback_tps = sum(self._pullback_tps_values) / len(self._pullback_tps_values)

        # Weak pullback score: shallower + slower + positive delta = weaker = bullish
        if self._pullback_depths:
            avg_depth = sig.pullback_depth_avg
            avg_speed = sig.pullback_speed
            avg_delta = sig.pullback_delta
            depth_score = max(0, 1.0 - avg_depth / 0.5) if avg_depth > 0 else 1.0
            speed_score = max(0, 1.0 - avg_speed / 1.0) if avg_speed > 0 else 1.0
            delta_score = 1.0 if avg_delta > 0 else max(0, 1.0 + avg_delta / 100)
            sig.weak_pullback_score = (depth_score + speed_score + delta_score) / 3.0

        # ==============================================================
        # 3. RECLAIM SPEED
        # ==============================================================
        if self._last_rejection_time > 0 and effective_near_high:
            reclaim_delay = now - self._last_rejection_time
            if reclaim_delay > 0.05 and reclaim_delay < 5.0:
                self._reclaim_speeds.append(1.0 / max(reclaim_delay, 0.001))
                self._reclaim_count += 1
                self._last_reclaim_time = now
                self._reclaim_times.append(now)

        if self._reclaim_speeds:
            sig.reclaim_speed = sum(self._reclaim_speeds) / len(self._reclaim_speeds)
        sig.reclaim_count = self._reclaim_count
        if len(self._reclaim_speeds) >= 3:
            recent_3 = list(self._reclaim_speeds)[-3:]
            sig.reclaim_consistency = 1.0 - (
                max(recent_3) - min(recent_3)) / max(max(recent_3), 0.001) / 2.0
        elif self._reclaim_speeds:
            sig.reclaim_consistency = 0.5

        # ==============================================================
        # 4. GRIND / STAIRCASE DETECTION
        # ==============================================================
        micro_list = list(self._micro_prices)
        if len(micro_list) >= 10:
            # Uptick / downtick ratio
            ups = sum(1 for i in range(1, len(micro_list)) if micro_list[i] > micro_list[i-1] * 1.00001)
            downs = sum(1 for i in range(1, len(micro_list)) if micro_list[i] < micro_list[i-1] * 0.99999)
            total_ticks = ups + downs
            sig.uptick_ratio = ups / max(total_ticks, 1)

            # Micro higher highs / higher lows
            seg_highs = list(self._segment_highs)
            seg_lows = list(self._segment_lows)
            if len(seg_highs) >= 2:
                sig.micro_higher_highs = sum(
                    1 for i in range(1, len(seg_highs)) if seg_highs[i] > seg_highs[i-1]
                )
            if len(seg_lows) >= 2:
                sig.micro_higher_lows = sum(
                    1 for i in range(1, len(seg_lows)) if seg_lows[i] > seg_lows[i-1]
                )

            # Grind consistency: steady uptick ratio + higher lows + shallow pullbacks
            grind_factors = []
            if sig.uptick_ratio > 0.55:
                grind_factors.append(min((sig.uptick_ratio - 0.55) / 0.3, 1.0))
            if sig.micro_higher_lows >= 1:
                grind_factors.append(min(sig.micro_higher_lows / 3.0, 1.0))
            if sig.weak_pullback_score > 0.5:
                grind_factors.append(sig.weak_pullback_score)
            if len(self._reclaim_speeds) >= 2:
                grind_factors.append(min(len(self._reclaim_speeds) / 5.0, 1.0))
            sig.grind_consistency = sum(grind_factors) / max(len(grind_factors), 1) if grind_factors else 0.0

            # Staircase angle: rate of higher lows over time
            if len(seg_lows) >= 3:
                first_low = seg_lows[0]
                last_low = seg_lows[-1]
                if last_low > first_low:
                    sig.staircase_angle = (last_low - first_low) / first_low * 100

        # ==============================================================
        # 5. ABSORPTION DETECTION
        # ==============================================================
        aggressive_buy = (
            (delta.buy_pressure_15s > 1.2 and delta.delta_15s > 0
             and (tape.buy_ratio >= self._buy_ratio_min or delta.delta_velocity > 50))
            or (tape.buy_ratio >= 0.65 and tape.trades_per_second > 50)
        )
        # Absorption: buying pressure but price stalls near high
        price_stalled = (
            sig.near_high and len(recent_prices) >= 5
            and abs(recent_prices[-1] - recent_prices[-5]) / max(recent_prices[-5], 1e-12) * 100 < 0.05
        )
        is_absorbing = aggressive_buy and price_stalled and sig.near_high

        if is_absorbing:
            if self._absorption_start_time == 0:
                self._absorption_start_time = now
            self._consecutive_buy_pressure += 1
            self._absorption_score = min(1.0, self._absorption_score + 0.02)
        else:
            self._absorption_start_time = 0
            self._consecutive_buy_pressure = 0
            self._absorption_score = max(0.0, self._absorption_score - 0.005)

        if self._absorption_start_time > 0:
            sig.absorption_duration = now - self._absorption_start_time
        sig.absorption_score = self._absorption_score
        sig.seller_failures = self._seller_failures

        # Detect seller failure: aggressive buy + no pullback after sustained pressure
        if self._absorption_score > 0.3 and aggressive_buy and not self._in_pullback:
            self._seller_failures += 1
            self._absorption_events += 1
        sig.seller_failures = self._seller_failures

        # ==============================================================
        # 6. TAPE / DELTA CONDITION CHECKS (for pressure accumulation)
        # ==============================================================
        tps_accelerating = False
        if tape.baseline_tps > 0:
            tps_mult = tape.trades_per_second / tape.baseline_tps
            if tape.baseline_tps > 30:
                adaptive_tps_min = max(1.3, self._tps_multiplier_min - 0.4)
            else:
                adaptive_tps_min = self._tps_multiplier_min
            tps_accelerating = (
                (tps_mult >= adaptive_tps_min and tape.trades_per_second > 0)
                or (tape.trades_per_second > 100 and tps_mult > 1.0)
            )
        else:
            tps_mult = 0.0
            tps_accelerating = tape.trades_per_second > 5

        if tps_accelerating:
            self._accel_strength = min(5.0, self._accel_strength + 1.0)
        else:
            self._accel_strength = max(0.0, self._accel_strength - 0.3)

        buy_flow = aggressive_buy
        ask_pulling = (
            obm.stacked_bids
            or (obm.bid_vol_10 > 0 and obm.ask_vol_10 > 0
                and obm.bid_vol_10 / max(obm.ask_vol_10, 1e-12) > 1.3)
            or liq.ask_liquidity_shifting
        )

        # ==============================================================
        # 7. PRESSURE PERSISTENCE — the core accumulated score
        # ==============================================================
        pressure_increment = 0.0

        # Near high + buying = strongest pressure source
        if sig.near_high and buy_flow:
            pressure_increment += 1.5
        elif sig.near_high and tps_accelerating:
            pressure_increment += 1.0
        elif sig.near_high:
            pressure_increment += 0.3

        # Reclaim = pressure building
        if sig.reclaim_speed > 0:
            pressure_increment += min(sig.reclaim_speed / 5.0, 1.0)

        # Weak pullbacks increase pressure (sellers failing)
        if sig.weak_pullback_score > 0.6:
            pressure_increment += sig.weak_pullback_score * 0.8

        # Grind = persistent pressure
        if sig.grind_consistency > 0.4:
            pressure_increment += sig.grind_consistency * 1.2

        # Absorption = stored energy
        if sig.absorption_score > 0.3:
            pressure_increment += sig.absorption_score * 1.0

        # Multiple high attacks = persistent pressure
        if self._attacks_on_high >= 2:
            pressure_increment += min(self._attacks_on_high / 5.0, 1.0)

        # Apply pressure increment with cap
        self._pressure_persistence = min(100.0, self._pressure_persistence + pressure_increment)

        # Decay — slow when pressure is low, slower when pressure is high
        decay_alpha = self._pressure_decay_rate * (1.0 - self._pressure_persistence / 200.0)
        self._pressure_persistence = max(0.0, self._pressure_persistence - decay_alpha)

        sig.pressure_persistence = self._pressure_persistence

        # ==============================================================
        # 8. SCORE VELOCITY
        # ==============================================================
        hist = list(self._score_history)
        if len(hist) >= 2:
            current_score = hist[-1][1]
            for ts, sc in reversed(hist):
                if now - ts >= 1.0:
                    sig.score_velocity_1s = current_score - sc
                    break
            for ts, sc in reversed(hist):
                if now - ts >= 3.0:
                    sig.score_velocity_3s = current_score - sc
                    break
            for ts, sc in reversed(hist):
                if now - ts >= 5.0:
                    sig.score_velocity_5s = current_score - sc
                    break
            # Acceleration: how fast the velocity is increasing
            if len(hist) >= 4:
                v1_now = hist[-1][1] - hist[-2][1]
                v1_before = hist[-3][1] - hist[-4][1]
                sig.score_acceleration = v1_now - v1_before
            elif len(hist) >= 3:
                sig.score_acceleration = (hist[-1][1] - hist[-2][1]) - (hist[-2][1] - hist[-3][1])

        # ==============================================================
        # 9. MOMENTUM MEMORY — rolling best values
        # ==============================================================
        self._metric_memory.append((now, tps_mult, delta.delta_15s, tape.buy_ratio, self._pressure_persistence))
        cutoff = now - self._memory_window_sec
        best_tps = 0.0
        best_delta = 0.0
        best_ratio = 0.0
        best_pressure = 0.0
        for ts, tm, d15, br, pp in self._metric_memory:
            if ts < cutoff:
                continue
            best_tps = max(best_tps, tm)
            best_delta = max(best_delta, d15)
            best_ratio = max(best_ratio, br)
            best_pressure = max(best_pressure, pp)

        sig.best_tps_recent = best_tps
        sig.best_delta_recent = best_delta
        sig.best_buy_ratio_recent = best_ratio
        sig.best_pressure_recent = best_pressure
        sig.best_confidence_recent = best_pressure  # will be overwritten after confidence calc

        # ==============================================================
        # 10. WEIGHTED CONFIDENCE MODEL (replaces rigid gates)
        # ==============================================================
        components = []

        # Pressure persistence contribution (0-30)
        components.append(min(self._pressure_persistence / 100.0, 1.0) * 30)

        # Acceleration contribution (0-15)
        components.append(min(self._accel_strength / 5.0, 1.0) * 15)

        # TPS expansion (0-12)
        if tape.baseline_tps > 0:
            tps_contrib = min(tps_mult / 3.0, 1.0) * 12
        else:
            tps_contrib = min(tape.trades_per_second / 50.0, 1.0) * 12
        components.append(tps_contrib)

        # Delta persistence (0-10)
        delta_contrib = 0.0
        if delta.delta_15s > 0:
            delta_contrib = min(delta.delta_15s / 100.0, 1.0) * 5
        if delta.buy_pressure_15s > 1.0:
            delta_contrib += min(delta.buy_pressure_15s / 5.0, 1.0) * 5
        components.append(delta_contrib)

        # Buy aggression (0-10)
        ratio_contrib = min(max(0, tape.buy_ratio - 0.5) / 0.5, 1.0) * 10
        components.append(ratio_contrib)

        # Reclaim speed (0-8)
        if sig.reclaim_speed > 0:
            reclaim_contrib = min(sig.reclaim_speed / 5.0, 1.0) * 8
        else:
            reclaim_contrib = 0
        components.append(reclaim_contrib)

        # Grind consistency (0-5)
        components.append(sig.grind_consistency * 5)

        # Absorption (0-5)
        components.append(sig.absorption_score * 5)

        # Score velocity acceleration (0-5)
        if sig.score_acceleration > 0:
            accel_contrib = min(sig.score_acceleration / 30.0, 1.0) * 5
        else:
            accel_contrib = 0
        components.append(accel_contrib)

        instant_confidence = min(100, sum(components))

        # Gradual candle maturity penalty (smooth, not hard -20)
        candle_age = now - self._candle_start_time if self._candle_start_time > 0 else 999.0
        maturity_ratio = min(candle_age / max(self._candle_maturity_sec, 1), 1.0) if self._candle_maturity_sec > 0 else 1.0
        penalty = (1.0 - maturity_ratio) * 10  # max 10 penalty, gradual
        instant_confidence = max(0, instant_confidence - penalty)

        # Momentum floor: confidence cannot fall below 75% of recent best pressure
        # This prevents tiny pullbacks from destroying confidence
        momentum_floor = sig.best_pressure_recent * 0.75
        breakout_confidence = max(instant_confidence, momentum_floor)
        breakout_confidence = min(100, breakout_confidence)

        sig.breakout_confidence = breakout_confidence

        # Update best confidence in momentum memory
        sig.best_confidence_recent = 0.0
        for ts, tm, d15, br, pp in self._metric_memory:
            if ts < cutoff:
                continue
            # Reconstruct approximate confidence for memory (simplified)
            sig.best_confidence_recent = max(sig.best_confidence_recent, pp)

        # ==============================================================
        # 11. CANDIDATE STATE (soft phase)
        # ==============================================================
        # Determine candidate state from confidence + pressure
        prev_state = self._state.candidate_state

        if breakout_confidence >= 75 and self._pressure_persistence > 40:
            target = PressurePhase.READY
        elif breakout_confidence >= 55 and self._pressure_persistence > 25:
            target = PressurePhase.CANDIDATE
        elif breakout_confidence >= 40 and self._accel_strength > 1.5:
            target = PressurePhase.ACCELERATING
        elif breakout_confidence >= 30 and sig.grind_consistency > 0.3:
            target = PressurePhase.COMPRESSING
        elif breakout_confidence >= 15 or tps_accelerating or buy_flow:
            target = PressurePhase.ACCUMULATING
        else:
            target = PressurePhase.OBSERVING

        # Soft transitions — hysteresis + hold timer
        PHASE_HOLD_SEC = 2.0  # minimum time before allowing phase downgrade
        elapsed_since_change = now - self._state.last_phase_change if self._state.last_phase_change else 999.0

        if target != prev_state:
            # Downgrade protection: require hold time + confidence drop margin
            is_downgrade = self._phase_rank.get(target, 0) < self._phase_rank.get(prev_state, 0)
            if is_downgrade and elapsed_since_change < PHASE_HOLD_SEC:
                target = prev_state  # hold current phase
            elif is_downgrade and prev_state in (PressurePhase.CANDIDATE, PressurePhase.READY):
                if target == PressurePhase.OBSERVING:
                    target = prev_state  # never drop directly from candidate/ready to observing
                elif target == PressurePhase.ACCUMULATING:
                    target = PressurePhase.COMPRESSING  # soften: drop only one level
                elif target == PressurePhase.COMPRESSING and breakout_confidence >= 30:
                    target = prev_state  # hold if confidence still respectable

        if target != prev_state:
            self._state.last_phase_change = now
        self._state.candidate_state = target
        sig.candidate_state = target

        phase_map = {
            PressurePhase.OBSERVING: "idle",
            PressurePhase.ACCUMULATING: "accumulating",
            PressurePhase.COMPRESSING: "compressing",
            PressurePhase.ACCELERATING: "accelerating",
            PressurePhase.CANDIDATE: "candidate",
            PressurePhase.READY: "pre_breakout",
        }
        sig.phase = phase_map.get(target, "idle")
        sig.phase_description = {
            PressurePhase.OBSERVING: "No setup",
            PressurePhase.ACCUMULATING: "Building activity",
            PressurePhase.COMPRESSING: "Grinding under high",
            PressurePhase.ACCELERATING: "Accelerating into resistance",
            PressurePhase.CANDIDATE: "Strong setup — watching trigger",
            PressurePhase.READY: "READY — persistent pressure confirmed",
        }.get(target, "")

        # ==============================================================
        # 12. ENTRY DECISION
        # ==============================================================
        # Trap recovery: if we're in reclaim-after-fail mode
        if self._reclaim_after_fail:
            if effective_near_high and tps_accelerating and buy_flow:
                self._reclaim_after_fail = False
                self._failed_breakout_time = 0.0
            elif (now - self._reclaim_fail_time) > 10.0:
                self._reclaim_after_fail = False

        # Cooldown
        base_cooldown = 15.0
        cooldown = 5.0 if self._reclaim_after_fail else base_cooldown
        failed_cooldown = (now - self._failed_breakout_time) < cooldown

        # Entry: READY phase + high confidence + no cooldown + not fired this cycle
        can_enter = (
            target == PressurePhase.READY
            and breakout_confidence >= 75
            and not self._state.entry_fired_this_cycle
            and not failed_cooldown
            and not self._reclaim_after_fail
        )

        if can_enter:
            sig.allow_entry = True
            sig.entry_side = "long"
            sig.reject_reason = ""
            self._reclaim_after_fail = False
        elif failed_cooldown:
            sig.reject_reason = f"cooldown ({now - self._failed_breakout_time:.0f}s)"
        elif self._reclaim_after_fail:
            sig.reject_reason = "awaiting reclaim"
        elif target != PressurePhase.READY:
            sig.reject_reason = f"state={target} conf={breakout_confidence:.0f} press={self._pressure_persistence:.0f}"
        elif self._state.entry_fired_this_cycle:
            sig.reject_reason = "entry fired this cycle"
        elif breakout_confidence < 75:
            sig.reject_reason = f"confidence too low ({breakout_confidence:.0f})"
        else:
            sig.reject_reason = "unknown"

        sig.signal_strength = breakout_confidence

        # ==============================================================
        # 13. GATES DETAIL (diagnostic string)
        # ==============================================================
        sig.gates_detail = (
            f"press={self._pressure_persistence:.0f} "
            f"conf={breakout_confidence:.0f} "
            f"accel={self._accel_strength:.1f} "
            f"tps_mult={tps_mult:.1f}x "
            f"buy_r={tape.buy_ratio:.2f} "
            f"reclaim={sig.reclaim_speed:.1f} "
            f"grind={sig.grind_consistency:.2f} "
            f"absorb={sig.absorption_score:.2f} "
            f"attacks={self._attacks_on_high} "
            f"reclaims={self._reclaim_count} "
            f"dist={dist_pct:.3f}% "
            f"state={target} "
            f"entry={'ALLOW' if sig.allow_entry else 'BLOCK:' + sig.reject_reason}"
        )

        self._last_signal = sig
        return sig

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def mark_entry_fired(self) -> None:
        self._state.entry_fired_this_cycle = True
        self._failed_breakout_time = 0.0

    def on_failed_breakout(self) -> None:
        now = time.monotonic()
        if self._failed_breakout_time > 0 and (now - self._failed_breakout_time) < 0.5:
            return
        self._failed_breakout_time = now
        self._reclaim_after_fail = True
        self._reclaim_fail_time = now
        self._last_fail_score = self._pressure_persistence

    def reset_cycle(self) -> None:
        """Gentle cycle reset — retains memory, does NOT destroy behavioral state."""
        self._state.entry_fired_this_cycle = False
        # Retain 60% of pressure to preserve behavioral momentum across cycles
        self._pressure_persistence = max(0.0, self._pressure_persistence * 0.6)
        # Decay accel gradually instead of hard zero
        self._accel_strength = max(0.0, self._accel_strength * 0.3)
        self._failed_breakout_time = 0.0
        self._reclaim_after_fail = False
        # Decay counters rather than hard reset
        self._attacks_on_high = max(0, self._attacks_on_high - 3)
        self._reclaim_count = max(0, self._reclaim_count - 2)
        self._seller_failures = max(0, self._seller_failures - 2)
        self._absorption_events = max(0, self._absorption_events - 2)


import statistics
