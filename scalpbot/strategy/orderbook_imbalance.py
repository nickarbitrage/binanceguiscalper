"""Orderbook imbalance and spread compression analysis."""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field


@dataclass
class OrderbookMetrics:
    bid: float = 0.0
    ask: float = 0.0
    spread: float = 0.0
    spread_bps: float = 0.0
    imbalance: float = 0.0  # +1 = all bids, -1 = all asks, 0 = balanced
    bid_volume: float = 0.0
    ask_volume: float = 0.0
    bid_contracts: int = 0
    ask_contracts: int = 0
    spread_compression_pct: float = 0.0
    baseline_spread: float = 0.0


class OrderbookImbalanceAnalyzer:
    def __init__(self, depth_levels: int = 10, baseline_period_sec: float = 60.0) -> None:
        self._depth_levels = depth_levels
        self._baseline_period_sec = baseline_period_sec
        self._bids: list[tuple[float, float]] = []
        self._asks: list[tuple[float, float]] = []
        self._best_bid: float = 0.0
        self._best_ask: float = 0.0
        self._spread_samples: deque[float] = deque(maxlen=1000)
        self._last_metrics = OrderbookMetrics()

    def update_depth(
        self, bids: list[tuple[float, float]], asks: list[tuple[float, float]]
    ) -> None:
        self._bids = bids[:self._depth_levels]
        self._asks = asks[:self._depth_levels]
        if bids and asks:
            self._best_bid = bids[0][0]
            self._best_ask = asks[0][0]
            spread = self._best_ask - self._best_bid
            self._spread_samples.append(spread)

    def update_bbo(self, bid: float, ask: float) -> None:
        self._best_bid = bid
        self._best_ask = ask
        spread = ask - bid
        if spread > 0:
            self._spread_samples.append(spread)

    def compute(self) -> OrderbookMetrics:
        m = OrderbookMetrics()
        m.bid = self._best_bid
        m.ask = self._best_ask
        m.spread = self._best_ask - self._best_bid
        if self._best_bid > 0:
            m.spread_bps = (m.spread / self._best_bid) * 10000

        bid_vol = sum(q for _, q in self._bids[:5])
        ask_vol = sum(q for _, q in self._asks[:5])
        m.bid_volume = bid_vol
        m.ask_volume = ask_vol
        m.bid_contracts = len(self._bids)
        m.ask_contracts = len(self._asks)

        total = bid_vol + ask_vol
        if total > 0:
            m.imbalance = (bid_vol - ask_vol) / total

        if self._spread_samples:
            m.baseline_spread = sum(self._spread_samples) / len(self._spread_samples)
            if m.baseline_spread > 0:
                m.spread_compression_pct = (
                    (m.baseline_spread - m.spread) / m.baseline_spread * 100.0
                )

        self._last_metrics = m
        return m

    @property
    def metrics(self) -> OrderbookMetrics:
        return self._last_metrics
