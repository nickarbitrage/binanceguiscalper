"""Pre-breakout scoring — evaluates signal quality for 5m high breakout entries."""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field

from scalpbot.orderbook.reconstructor import OrderbookMetrics
from scalpbot.orderflow.delta import DeltaMetrics
from scalpbot.orderflow.liquidity import LiquidityMetrics
from scalpbot.strategy.pre_breakout import PreBreakoutSignal


@dataclass
class ScoreContext:
    pre_breakout: PreBreakoutSignal = field(default_factory=PreBreakoutSignal)
    delta: DeltaMetrics = field(default_factory=DeltaMetrics)
    orderbook: OrderbookMetrics = field(default_factory=OrderbookMetrics)
    liquidity: LiquidityMetrics = field(default_factory=LiquidityMetrics)
    tape_tps: float = 0.0
    tape_baseline_tps: float = 0.0
    tape_vps: float = 0.0
    tape_buy_ratio: float = 0.5
    tape_accel_1s_vs_5s: float = 1.0
    regime: str = "neutral"
    mid: float = 0.0


@dataclass
class ScoreResult:
    total: float = 0.0
    passed: bool = False
    side: str = "neutral"
    threshold: float = 20.0
    details: str = ""
    long_score: float = 0.0
    short_score: float = 0.0
    long_breakdown: dict[str, float] = field(default_factory=dict)
    short_breakdown: dict[str, float] = field(default_factory=dict)
    regime_info: str = ""
    pre_breakout: PreBreakoutSignal = field(default_factory=PreBreakoutSignal)
    # Score velocity
    score_delta_1s: float = 0.0
    score_delta_5s: float = 0.0
    score_acceleration: float = 0.0


class ScoringEngine:
    def __init__(self, threshold: float = 20.0) -> None:
        self._threshold = threshold
        self._last = ScoreResult()
        self._score_history: deque[tuple[float, float]] = deque(maxlen=120)

    @property
    def last_result(self) -> ScoreResult:
        return self._last

    def evaluate(self, ctx: ScoreContext) -> ScoreResult:
        pb = ctx.pre_breakout
        d = ctx.delta
        ob = ctx.orderbook
        liq = ctx.liquidity

        sig = pb
        breakdown: dict[str, float] = {}
        total = 0.0

        if sig.near_high_5m:
            dist_score = max(0, 20 - abs(sig.distance_to_high_pct) * 50)
            breakdown["near_high"] = dist_score
            total += dist_score

        if sig.compression_detected:
            comp_score = max(0, 10 - sig.range_pct * 10)
            breakdown["compression"] = max(3, comp_score)
            total += max(3, comp_score)
        elif sig.range_pct < 1.0:
            partial = max(1, 5 - sig.range_pct * 5)
            breakdown["compression_partial"] = partial
            total += partial

        if sig.tps_accelerating:
            tps_score = min(15, sig.tps_multiplier * 5)
            breakdown["tps_accel"] = max(5, tps_score)
            total += max(5, tps_score)
        elif sig.tps_multiplier > 1.0:
            partial = min(8, sig.tps_multiplier * 3)
            breakdown["tps_partial"] = partial
            total += partial

        if sig.aggressive_buy_flow:
            buy_score = min(15, sig.buy_delta_15s / 100 * 5)
            breakdown["buy_flow"] = max(5, buy_score)
            total += max(5, buy_score)
        elif sig.buy_delta_15s > 0 or sig.buy_ratio > 0.5:
            partial = min(8, sig.buy_ratio * 8)
            breakdown["buy_partial"] = partial
            total += partial

        if sig.ask_liquidity_pulling:
            breakdown["ask_pull"] = 8
            total += 8

        if sig.accel_score >= 1.0:
            breakdown["accel_score"] = min(5, sig.accel_score * 1.5)
            total += min(5, sig.accel_score * 1.5)

        if sig.stacked_bids:
            breakdown["stacked_bids"] = 8
            total += 8
        if ob.weighted_imb > 0.15:
            breakdown["weighted_imb"] = 6
            total += 6

        if liq.sweep_detected and liq.sweep_side == "ask":
            breakdown["ask_sweep"] = 10
            total += 10

        if liq.spoof_detected:
            breakdown["spoof_penalty"] = -15
            total -= 15
        if liq.absorption_detected:
            breakdown["absorption_penalty"] = -10
            total -= 10
        if ob.spread_bps > 8.0:
            breakdown["wide_spread"] = -5
            total -= 5
        if getattr(ob, 'spread_expansion', 0) > 30:
            breakdown["spread_expanding"] = -5
            total -= 5

        if ctx.regime in ("trend", "momentum_continuation", "breakout_prep"):
            breakdown["trend_bonus"] = 8
            total += 8
        elif ctx.regime == "squeeze":
            breakdown["squeeze_bonus"] = 5
            total += 5
        elif ctx.regime == "panic":
            breakdown["panic_penalty"] = -10
            total -= 10

        # --- Score velocity ---
        now = time.monotonic()
        self._score_history.append((now, total))
        hist = list(self._score_history)
        delta_1s = 0.0
        delta_5s = 0.0
        accel = 0.0
        if len(hist) >= 2:
            current = hist[-1][1]
            # 1s delta: score change between last two records
            delta_1s = current - hist[-2][1]
            # 5s delta: score change over ~5s
            for ts, sc in reversed(hist):
                if now - ts >= 5.0:
                    delta_5s = current - sc
                    break
            # Acceleration: change in velocity
            if len(hist) >= 4:
                v1 = hist[-1][1] - hist[-2][1]
                v3 = hist[-3][1] - hist[-4][1] if len(hist) >= 4 else 0.0
                accel = v1 - v3

        # Build result
        parts = [f"{k}={v:+.0f}" for k, v in sorted(breakdown.items(), key=lambda x: -abs(x[1])) if v != 0]
        passed = total >= self._threshold and sig.allow_entry
        side = sig.entry_side if passed else "neutral"

        result = ScoreResult(
            total=total,
            passed=passed,
            side=side,
            threshold=self._threshold,
            details=", ".join(parts) if parts else "no signals",
            long_score=total if side == "long" else 0,
            short_score=0,
            long_breakdown=breakdown,
            short_breakdown={},
            regime_info=ctx.regime,
            pre_breakout=sig,
            score_delta_1s=delta_1s,
            score_delta_5s=delta_5s,
            score_acceleration=accel,
        )
        self._last = result
        return result
