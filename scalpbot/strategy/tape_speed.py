"""Tape speed / aggression / burst analysis — multi-window velocity."""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field

from scalpbot.feeds.binance_trades import AggTrade


@dataclass
class TapeMetrics:
    trades_per_second: float = 0.0
    volume_per_second: float = 0.0
    aggressive_buy_volume: float = 0.0
    aggressive_sell_volume: float = 0.0
    buy_delta: float = 0.0
    avg_trade_size: float = 0.0
    buy_ratio: float = 0.5
    baseline_tps: float = 0.0
    baseline_vps: float = 0.0
    tps_multiplier: float = 1.0
    vps_multiplier: float = 1.0
    is_accelerating: bool = False
    # Multi-window
    tps_1s: float = 0.0
    tps_5s: float = 0.0
    tps_15s: float = 0.0
    vps_1s: float = 0.0
    vps_5s: float = 0.0
    vps_15s: float = 0.0
    buy_vol_1s: float = 0.0
    sell_vol_1s: float = 0.0
    buy_vol_5s: float = 0.0
    sell_vol_5s: float = 0.0
    buy_vol_15s: float = 0.0
    sell_vol_15s: float = 0.0
    # Acceleration
    accel_1s_vs_5s: float = 0.0  # ratio of 1s tps / 5s tps
    accel_5s_vs_15s: float = 0.0
    # Burst
    burst_detected: bool = False
    burst_trades: int = 0
    burst_volume: float = 0.0
    burst_rate: float = 0.0
    # Aggression
    aggressive_buy_ratio: float = 0.0
    aggressive_sell_ratio: float = 0.0
    buyer_dominance: str = "neutral"


class _TimedTrade:
    __slots__ = ("arrival", "trade")
    def __init__(self, trade: AggTrade) -> None:
        self.arrival = time.monotonic()
        self.trade = trade


class TapeSpeedAnalyzer:
    def __init__(self) -> None:
        self._trades: deque[_TimedTrade] = deque(maxlen=3000)
        self._baseline: deque[_TimedTrade] = deque(maxlen=12000)
        self._burst_window: deque[_TimedTrade] = deque(maxlen=200)
        self._last_metrics = TapeMetrics()
        self._baseline_sec = 60.0

    def on_trade(self, trade: AggTrade) -> None:
        tt = _TimedTrade(trade)
        now = tt.arrival
        self._trades.append(tt)
        self._baseline.append(tt)
        self._burst_window.append(tt)
        cutoff = now - 15.0
        while self._trades and self._trades[0].arrival < cutoff:
            self._trades.popleft()
        base_cutoff = now - self._baseline_sec
        while self._baseline and self._baseline[0].arrival < base_cutoff:
            self._baseline.popleft()

    def compute(self) -> TapeMetrics:
        now = time.monotonic()
        m = TapeMetrics()
        baseline = list(self._baseline)

        for sec, attr_tps, attr_vps, attr_buy, attr_sell in (
            (1.0, "tps_1s", "vps_1s", "buy_vol_1s", "sell_vol_1s"),
            (5.0, "tps_5s", "vps_5s", "buy_vol_5s", "sell_vol_5s"),
            (15.0, "tps_15s", "vps_15s", "buy_vol_15s", "sell_vol_15s"),
        ):
            w = [t for t in self._trades if t.arrival >= now - sec]
            if w:
                t_count = len(w)
                t_vol = sum(t.trade.quantity * t.trade.price for t in w)
                bv = sum(t.trade.quantity * t.trade.price for t in w if not t.trade.is_buyer_maker)
                sv_ = sum(t.trade.quantity * t.trade.price for t in w if t.trade.is_buyer_maker)
                setattr(m, attr_tps, t_count / sec)
                setattr(m, attr_vps, t_vol / sec)
                setattr(m, attr_buy, bv)
                setattr(m, attr_sell, sv_)

        # Main window (3s default for backward compat)
        recent = [t for t in self._trades if t.arrival >= now - 3.0]
        if recent:
            t_count = len(recent)
            t_volume = sum(t.trade.quantity * t.trade.price for t in recent)
            buy_vol = sum(t.trade.quantity * t.trade.price for t in recent if not t.trade.is_buyer_maker)
            sell_vol = sum(t.trade.quantity * t.trade.price for t in recent if t.trade.is_buyer_maker)
            m.trades_per_second = t_count / 3.0
            m.volume_per_second = t_volume / 3.0
            m.aggressive_buy_volume = buy_vol
            m.aggressive_sell_volume = sell_vol
            m.buy_delta = buy_vol - sell_vol
            m.avg_trade_size = t_volume / max(t_count, 1)
            total_vol = buy_vol + sell_vol
            m.buy_ratio = buy_vol / max(total_vol, 1e-12)
            m.aggressive_buy_ratio = buy_vol / max(total_vol, 1e-12)
            m.aggressive_sell_ratio = sell_vol / max(total_vol, 1e-12)
            m.buyer_dominance = "buyer" if m.buy_ratio > 0.6 else "seller" if m.buy_ratio < 0.4 else "neutral"

        # Baseline
        if baseline:
            b_count = len(baseline)
            b_volume = sum(t.trade.quantity * t.trade.price for t in baseline)
            period = min(self._baseline_sec, now - baseline[0].arrival)
            m.baseline_tps = b_count / max(period, 0.1)
            m.baseline_vps = b_volume / max(period, 0.1)
            m.tps_multiplier = m.trades_per_second / max(m.baseline_tps, 0.001)
            m.vps_multiplier = m.volume_per_second / max(m.baseline_vps, 0.001)
        else:
            m.tps_multiplier = 1.0
            m.vps_multiplier = 1.0

        m.is_accelerating = m.tps_multiplier > 1.5 or m.vps_multiplier > 1.5

        # Acceleration ratios
        m.accel_1s_vs_5s = m.tps_1s / max(m.tps_5s, 0.001) if m.tps_5s > 0 else 1.0
        m.accel_5s_vs_15s = m.tps_5s / max(m.tps_15s, 0.001) if m.tps_15s > 0 else 1.0

        # Burst detection: 500ms spike vs 5s rate
        burst = [t for t in self._burst_window if t.arrival >= now - 0.5]
        if burst and recent:
            burst_trades = len(burst)
            burst_vol = sum(t.trade.quantity * t.trade.price for t in burst)
            burst_rate = burst_trades / min(0.5, burst[-1].arrival - burst[0].arrival + 0.001)
            bg_rate = m.tps_5s
            if burst_rate > bg_rate * 4.0 and burst_rate > 8:
                m.burst_detected = True
                m.burst_trades = burst_trades
                m.burst_volume = burst_vol
                m.burst_rate = burst_rate

        self._last_metrics = m
        return m

    @property
    def metrics(self) -> TapeMetrics:
        return self._last_metrics
