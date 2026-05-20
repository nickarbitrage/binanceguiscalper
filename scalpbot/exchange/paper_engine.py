"""Paper trading engine — simulates fills, PnL, slippage, partial fills, latency, dynamic impact."""
from __future__ import annotations

import asyncio
import random
import time
from collections import deque
from dataclasses import dataclass, field


@dataclass
class PaperFill:
    price: float
    quantity: float
    timestamp: float
    is_partial: bool = False


@dataclass
class PaperPosition:
    symbol: str
    side: str  # LONG or SHORT
    entry_price: float  # volume-weighted average
    quantity: float
    entry_time: float
    highest_price: float
    lowest_price: float
    unrealized_pnl: float = 0.0
    realized_pnl: float = 0.0
    fills: list[PaperFill] = field(default_factory=list)
    is_open: bool = True

    @property
    def is_long(self) -> bool:
        return self.side == "LONG"

    @property
    def is_short(self) -> bool:
        return self.side == "SHORT"


@dataclass
class PaperTrade:
    symbol: str
    side: str
    entry_price: float
    exit_price: float
    quantity: float
    entry_time: float
    exit_time: float
    pnl: float
    reason: str
    fill_details: str = ""


class PaperEngine:
    def __init__(
        self,
        slippage_ticks: int = 2,
        tick_size: float = 0.0001,
        entry_latency_ms: int = 0,
        exit_latency_ms: int = 0,
        miss_fill_pct: float = 0.0,
        liquidity_impact: float = 0.0,
    ) -> None:
        self._slippage_ticks = slippage_ticks
        self._tick_size = tick_size
        self._entry_latency_ms = entry_latency_ms
        self._exit_latency_ms = exit_latency_ms
        self._miss_fill_pct = miss_fill_pct
        self._liquidity_impact = liquidity_impact
        self._position: PaperPosition | None = None
        self._trades: list[PaperTrade] = []
        self._realized_pnl: float = 0.0
        self._trades_count: int = 0
        self._wins: int = 0
        self._losses: int = 0
        self._balance: float = 1000.0
        self._equity_curve: deque[tuple[float, float]] = deque(maxlen=5000)

    @property
    def in_position(self) -> bool:
        return self._position is not None and self._position.is_open

    @property
    def position(self) -> PaperPosition | None:
        return self._position if self._position and self._position.is_open else None

    @property
    def trades(self) -> list[PaperTrade]:
        return list(self._trades)

    @property
    def realized_pnl(self) -> float:
        return self._realized_pnl

    @property
    def trades_count(self) -> int:
        return self._trades_count

    @property
    def balance(self) -> float:
        return self._balance

    @property
    def wins(self) -> int:
        return self._wins

    @property
    def losses(self) -> int:
        return self._losses

    @property
    def winrate(self) -> float:
        total = self._wins + self._losses
        return (self._wins / max(total, 1)) * 100.0

    @property
    def equity_curve(self) -> list[tuple[float, float]]:
        return list(self._equity_curve)

    def _random_slippage(self, qty: float = 0.0) -> int:
        slip = self._slippage_ticks
        if slip <= 0:
            return 0
        if random.random() < 0.15:
            slip = int(slip * random.uniform(1.5, 3.0))
        elif random.random() < 0.3:
            slip = max(1, int(slip * 0.5))
        if self._liquidity_impact > 0 and qty > 0:
            impact = int(qty * self._liquidity_impact / max(self._tick_size, 1e-12))
            slip += impact
        return slip

    def _should_miss(self) -> bool:
        if self._miss_fill_pct <= 0:
            return False
        return random.random() < self._miss_fill_pct / 100.0

    async def _simulate_latency(self, ms: int) -> None:
        if ms > 0:
            await asyncio.sleep(ms / 1000.0)

    def enter_long(
        self, symbol: str, quantity: float, ref_price: float,
    ) -> PaperPosition | None:
        if self.in_position:
            return None
        if self._should_miss():
            return None

        slip = self._random_slippage(quantity) * self._tick_size
        full_fill_px = ref_price + random.uniform(0, slip)

        partial = random.random() < 0.25
        if partial:
            parts = random.randint(2, 4)
            qty_per = quantity / parts
            fills: list[PaperFill] = []
            total_qty = 0.0
            vwap_sum = 0.0
            for i in range(parts):
                p_slip = self._random_slippage(quantity) * self._tick_size
                p_px = ref_price + random.uniform(0, p_slip)
                p_qty = qty_per * random.uniform(0.6, 1.0) if i < parts - 1 else quantity - total_qty
                fills.append(PaperFill(price=p_px, quantity=p_qty, timestamp=time.monotonic(), is_partial=True))
                vwap_sum += p_px * p_qty
                total_qty += p_qty
            fill_price = vwap_sum / total_qty if total_qty > 0 else full_fill_px
        else:
            fills = [PaperFill(price=full_fill_px, quantity=quantity, timestamp=time.monotonic())]
            fill_price = full_fill_px
            total_qty = quantity

        self._position = PaperPosition(
            symbol=symbol,
            side="LONG",
            entry_price=fill_price,
            quantity=total_qty,
            entry_time=time.monotonic(),
            highest_price=fill_price,
            lowest_price=fill_price,
            fills=fills,
        )
        self._equity_curve.append((time.monotonic(), self._balance))
        return self._position

    def enter_short(
        self, symbol: str, quantity: float, ref_price: float,
    ) -> PaperPosition | None:
        if self.in_position:
            return None
        if self._should_miss():
            return None

        slip = self._random_slippage(quantity) * self._tick_size
        full_fill_px = ref_price - random.uniform(0, slip)  # short sells into bid

        partial = random.random() < 0.25
        if partial:
            parts = random.randint(2, 4)
            qty_per = quantity / parts
            fills: list[PaperFill] = []
            total_qty = 0.0
            vwap_sum = 0.0
            for i in range(parts):
                p_slip = self._random_slippage(quantity) * self._tick_size
                p_px = ref_price - random.uniform(0, p_slip)
                p_qty = qty_per * random.uniform(0.6, 1.0) if i < parts - 1 else quantity - total_qty
                fills.append(PaperFill(price=p_px, quantity=p_qty, timestamp=time.monotonic(), is_partial=True))
                vwap_sum += p_px * p_qty
                total_qty += p_qty
            fill_price = vwap_sum / total_qty if total_qty > 0 else full_fill_px
        else:
            fills = [PaperFill(price=full_fill_px, quantity=quantity, timestamp=time.monotonic())]
            fill_price = full_fill_px
            total_qty = quantity

        self._position = PaperPosition(
            symbol=symbol,
            side="SHORT",
            entry_price=fill_price,
            quantity=total_qty,
            entry_time=time.monotonic(),
            highest_price=fill_price,
            lowest_price=fill_price,
            fills=fills,
        )
        self._equity_curve.append((time.monotonic(), self._balance))
        return self._position

    def update_mark_price(self, mark_price: float) -> None:
        if not self._position or not self._position.is_open:
            return
        if mark_price > self._position.highest_price:
            self._position.highest_price = mark_price
        if mark_price < self._position.lowest_price:
            self._position.lowest_price = mark_price
        if self._position.is_long:
            self._position.unrealized_pnl = (
                (mark_price - self._position.entry_price) * self._position.quantity
            )
        else:
            self._position.unrealized_pnl = (
                (self._position.entry_price - mark_price) * self._position.quantity
            )
        self._equity_curve.append((time.monotonic(), self._balance + self._position.unrealized_pnl))

    def exit_long(self, ref_price: float, reason: str = "manual") -> PaperTrade | None:
        if not self._position or not self._position.is_open or not self._position.is_long:
            return None
        slip = self._random_slippage(self._position.quantity) * self._tick_size
        fill_price = max(ref_price - random.uniform(0, slip), 0.0)

        partial = random.random() < 0.2
        if partial:
            fill_qty = self._position.quantity * random.uniform(0.5, 0.95)
        else:
            fill_qty = self._position.quantity

        pnl = (fill_price - self._position.entry_price) * fill_qty
        detail = f"partial({fill_qty:.4f}/{self._position.quantity:.4f})" if partial else "full_fill"

        trade = PaperTrade(
            symbol=self._position.symbol,
            side="LONG",
            entry_price=self._position.entry_price,
            exit_price=fill_price,
            quantity=fill_qty,
            entry_time=self._position.entry_time,
            exit_time=time.monotonic(),
            pnl=pnl,
            reason=reason,
            fill_details=detail,
        )
        self._finalize_trade(trade, fill_price, fill_qty, partial)
        return trade

    def exit_short(self, ref_price: float, reason: str = "manual") -> PaperTrade | None:
        if not self._position or not self._position.is_open or not self._position.is_short:
            return None
        slip = self._random_slippage(self._position.quantity) * self._tick_size
        fill_price = ref_price + random.uniform(0, slip)  # buy back at ask

        partial = random.random() < 0.2
        if partial:
            fill_qty = self._position.quantity * random.uniform(0.5, 0.95)
        else:
            fill_qty = self._position.quantity

        pnl = (self._position.entry_price - fill_price) * fill_qty
        detail = f"partial({fill_qty:.4f}/{self._position.quantity:.4f})" if partial else "full_fill"

        trade = PaperTrade(
            symbol=self._position.symbol,
            side="SHORT",
            entry_price=self._position.entry_price,
            exit_price=fill_price,
            quantity=fill_qty,
            entry_time=self._position.entry_time,
            exit_time=time.monotonic(),
            pnl=pnl,
            reason=reason,
            fill_details=detail,
        )
        self._finalize_trade(trade, fill_price, fill_qty, partial)
        return trade

    def _finalize_trade(self, trade: PaperTrade, fill_price: float, fill_qty: float, partial: bool) -> None:
        self._position.is_open = False
        self._position.realized_pnl = trade.pnl
        self._position.fills.append(PaperFill(
            price=fill_price, quantity=fill_qty, timestamp=time.monotonic(),
            is_partial=partial,
        ))
        self._trades.append(trade)
        self._realized_pnl += trade.pnl
        self._trades_count += 1
        if trade.pnl >= 0:
            self._wins += 1
        else:
            self._losses += 1
        self._balance += trade.pnl
        self._equity_curve.append((time.monotonic(), self._balance))

    def close_all(self, ref_price: float) -> list[PaperTrade]:
        if not self._position or not self._position.is_open:
            return []
        if self._position.is_long:
            t = self.exit_long(ref_price, reason="force_close")
        else:
            t = self.exit_short(ref_price, reason="force_close")
        return [t] if t else []

    def reset(self) -> None:
        self._position = None
        self._trades.clear()
        self._realized_pnl = 0.0
        self._trades_count = 0
        self._wins = 0
        self._losses = 0
        self._balance = 1000.0
        self._equity_curve.clear()
