"""Multi-window cumulative delta engine — 1s/5s/15s/60s windows, velocity, bursts."""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field


@dataclass
class DeltaPoint:
    timestamp: float
    delta: float
    buy_volume: float
    sell_volume: float
    total_volume: float
    buy_trades: int
    sell_trades: int
    total_trades: int


@dataclass
class DeltaMetrics:
    cumulative_delta: float = 0.0
    delta_1s: float = 0.0
    delta_5s: float = 0.0
    delta_15s: float = 0.0
    delta_60s: float = 0.0
    buy_volume_1s: float = 0.0
    sell_volume_1s: float = 0.0
    buy_volume_5s: float = 0.0
    sell_volume_5s: float = 0.0
    buy_volume_15s: float = 0.0
    sell_volume_15s: float = 0.0
    buy_volume_60s: float = 0.0
    sell_volume_60s: float = 0.0
    total_volume_60s: float = 0.0
    delta_ratio_1s: float = 0.0
    delta_ratio_5s: float = 0.0
    delta_ratio_15s: float = 0.0
    delta_ratio_60s: float = 0.0
    buy_pressure_1s: float = 0.0
    buy_pressure_5s: float = 0.0
    buy_pressure_15s: float = 0.0
    buy_pressure_60s: float = 0.0
    aggression_pct_1s: float = 0.0
    aggression_pct_5s: float = 0.0
    aggression_pct_15s: float = 0.0
    aggression_pct_60s: float = 0.0
    delta_velocity: float = 0.0
    burst_detected: bool = False
    burst_side: str = ""
    burst_size: float = 0.0
    trade_rate: float = 0.0
    direction: str = "neutral"


class DeltaEngine:
    """Tracks cumulative delta across 1s/5s/15s/60s windows.

    Delta = buy_volume - sell_volume
    is_buyer_maker=True → taker is buying (buy volume)
    """

    _WINDOWS = (1.0, 5.0, 15.0, 60.0)

    def __init__(self) -> None:
        self._deltas: deque[DeltaPoint] = deque(maxlen=50000)
        self._cumulative_delta: float = 0.0
        self._last_reset: float = time.monotonic()
        self._last_metrics = DeltaMetrics()
        self._burst_window: deque[DeltaPoint] = deque(maxlen=500)

    def on_trade(self, price: float, quantity: float, is_buyer_maker: bool) -> None:
        now = time.monotonic()
        buy_vol = quantity if is_buyer_maker else 0.0
        sell_vol = quantity if not is_buyer_maker else 0.0

        dp = DeltaPoint(
            timestamp=now,
            delta=buy_vol - sell_vol,
            buy_volume=buy_vol,
            sell_volume=sell_vol,
            total_volume=quantity,
            buy_trades=1 if buy_vol > 0 else 0,
            sell_trades=1 if sell_vol > 0 else 0,
            total_trades=1,
        )
        self._deltas.append(dp)
        self._burst_window.append(dp)
        self._cumulative_delta += buy_vol - sell_vol

        # Prune burst window to 500ms
        cutoff = now - 0.5
        while self._burst_window and self._burst_window[0].timestamp < cutoff:
            self._burst_window.popleft()

    def reset_cumulative(self) -> None:
        self._cumulative_delta = 0.0
        self._last_reset = time.monotonic()
        self._burst_window.clear()

    def _window(self, sec: float) -> list[DeltaPoint]:
        cutoff = time.monotonic() - sec
        return [d for d in self._deltas if d.timestamp >= cutoff]

    @property
    def cumulative_delta(self) -> float:
        return self._cumulative_delta

    @property
    def delta(self) -> float:
        return self._windowed_sum("delta", 60.0)

    @property
    def buy_volume(self) -> float:
        return self._windowed_sum("buy_volume", 60.0)

    @property
    def sell_volume(self) -> float:
        return self._windowed_sum("sell_volume", 60.0)

    @property
    def total_volume(self) -> float:
        return self._windowed_sum("total_volume", 60.0)

    @property
    def delta_ratio(self) -> float:
        tv = self.total_volume
        return self.delta / tv if tv > 0 else 0.0

    @property
    def buy_pressure(self) -> float:
        sv = self.sell_volume
        return self.buy_volume / sv if sv > 0 else float('inf')

    @property
    def aggression(self) -> float:
        return abs(self.delta_ratio) * 100.0

    @property
    def direction(self) -> str:
        dr = self.delta_ratio
        if dr > 0.3:
            return "strong_buy"
        elif dr > 0.1:
            return "buy"
        elif dr < -0.3:
            return "strong_sell"
        elif dr < -0.1:
            return "sell"
        return "neutral"

    def _windowed_sum(self, attr: str, sec: float) -> float:
        return sum(getattr(d, attr) for d in self._window(sec))

    @property
    def metrics(self) -> DeltaMetrics:
        now = time.monotonic()
        m = DeltaMetrics(cumulative_delta=self._cumulative_delta)

        for sec in self._WINDOWS:
            w = self._window(sec)
            if not w:
                continue
            d = sum(dp.delta for dp in w)
            bv = sum(dp.buy_volume for dp in w)
            sv_ = sum(dp.sell_volume for dp in w)
            tv = sum(dp.total_volume for dp in w)
            dr = d / tv if tv > 0 else 0.0
            bp = bv / sv_ if sv_ > 0 else (float('inf') if bv > 0 else 0.0)
            ap = abs(dr) * 100.0

            s = int(sec)
            setattr(m, f"delta_{s}s", d)
            setattr(m, f"buy_volume_{s}s", bv)
            setattr(m, f"sell_volume_{s}s", sv_)
            setattr(m, f"delta_ratio_{s}s", dr)
            setattr(m, f"buy_pressure_{s}s", bp)
            setattr(m, f"aggression_pct_{s}s", ap)
            if sec == 60.0:
                m.total_volume_60s = tv

        # Delta velocity: rate of delta change (delta/s over 5s)
        w5 = self._window(5.0)
        if len(w5) >= 2:
            first = w5[0]
            last = w5[-1]
            elapsed = last.timestamp - first.timestamp
            if elapsed > 0:
                d5 = sum(dp.delta for dp in w5)
                m.delta_velocity = d5 / elapsed

        # Burst detection: high trade concentration in last 500ms vs 5s baseline
        if self._burst_window:
            burst_vol = sum(dp.total_volume for dp in self._burst_window)
            burst_trades = sum(dp.total_trades for dp in self._burst_window)
            burst_delta = sum(dp.delta for dp in self._burst_window)
            burst_time = min(0.5, self._burst_window[-1].timestamp - self._burst_window[0].timestamp + 0.001)

            w5_trades = sum(dp.total_trades for dp in w5)
            w5_time = min(5.0, (w5[-1].timestamp - w5[0].timestamp + 0.001) if len(w5) >= 2 else 5.0)

            burst_rate = burst_trades / burst_time if burst_time > 0 else 0
            baseline_rate = w5_trades / w5_time if w5_time > 0 else 0.001

            if burst_rate > baseline_rate * 3.0 and burst_rate > 10:
                m.burst_detected = True
                m.burst_side = "buy" if burst_delta > 0 else "sell"
                m.burst_size = burst_vol
                m.trade_rate = burst_rate

        # Direction from 15s window
        dr15 = m.delta_ratio_15s
        if dr15 > 0.3:
            m.direction = "strong_buy"
        elif dr15 > 0.1:
            m.direction = "buy"
        elif dr15 < -0.3:
            m.direction = "strong_sell"
        elif dr15 < -0.1:
            m.direction = "sell"
        else:
            m.direction = "neutral"

        self._last_metrics = m
        return m
