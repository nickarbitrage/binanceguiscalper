"""Risk controls — max loss, max trades, cooldown, position sizing."""
from __future__ import annotations

import time
from dataclasses import dataclass

from scalpbot.exchange.binance_client import ContractDetail


@dataclass
class RiskState:
    can_trade: bool = True
    reason: str = ""
    cooldown_remaining: float = 0.0
    trades_today: int = 0
    session_pnl: float = 0.0


class RiskManager:
    def __init__(
        self,
        max_loss_usdt: float = 0.0,
        max_trades: int = 0,
        cooldown_sec: float = 3.0,
        sl_ticks: int = 5,
        trailing_retrace_ticks: int = 3,
        break_even_enabled: bool = True,
        break_even_trigger_ticks: int = 10,
        sl_spread_mult: float = 2.0,
        trail_spread_mult: float = 1.0,
    ) -> None:
        self._max_loss = max_loss_usdt
        self._max_trades = max_trades
        self._cooldown_sec = cooldown_sec
        self._sl_ticks = sl_ticks
        self._trailing_retrace_ticks = trailing_retrace_ticks
        self._break_even_enabled = break_even_enabled
        self._break_even_trigger_ticks = break_even_trigger_ticks
        self._sl_spread_mult = sl_spread_mult
        self._trail_spread_mult = trail_spread_mult

        self._trades_count = 0
        self._session_pnl = 0.0
        self._cooldown_until: float = 0.0
        self._last_state = RiskState()

    def set_pnl(self, realized_pnl: float) -> None:
        self._session_pnl = realized_pnl

    def set_trades(self, count: int) -> None:
        self._trades_count = count

    def start_cooldown(self) -> None:
        self._cooldown_until = time.monotonic() + self._cooldown_sec

    def check(self) -> RiskState:
        state = RiskState(
            trades_today=self._trades_count,
            session_pnl=self._session_pnl,
        )

        if self._max_trades > 0 and self._trades_count >= self._max_trades:
            state.can_trade = False
            state.reason = f"max_trades ({self._trades_count}/{self._max_trades})"
            self._last_state = state
            return state

        if self._max_loss > 0 and self._session_pnl <= -self._max_loss:
            state.can_trade = False
            state.reason = f"max_loss ({self._session_pnl:.2f} <= -{self._max_loss})"
            self._last_state = state
            return state

        cooldown_left = self._cooldown_until - time.monotonic()
        if cooldown_left > 0:
            state.can_trade = False
            state.reason = f"cooldown ({cooldown_left:.1f}s)"
            state.cooldown_remaining = cooldown_left
            self._last_state = state
            return state

        state.can_trade = True
        state.reason = "ready"
        self._last_state = state
        return state

    def _adaptive_sl_ticks(self, spread_ticks: float = 0.0) -> int:
        if spread_ticks <= 0 or self._sl_spread_mult <= 0:
            return self._sl_ticks
        return max(self._sl_ticks, int(spread_ticks * self._sl_spread_mult))

    def _adaptive_trail_ticks(self, spread_ticks: float = 0.0) -> int:
        if spread_ticks <= 0 or self._trail_spread_mult <= 0:
            return self._trailing_retrace_ticks
        return max(self._trailing_retrace_ticks, int(spread_ticks * self._trail_spread_mult))

    def should_exit_via_sl(
        self, entry_price: float, current_price: float, tick_size: float,
        is_long: bool = True, spread_ticks: float = 0.0,
    ) -> tuple[bool, str]:
        sl = self._adaptive_sl_ticks(spread_ticks)
        if sl <= 0:
            return False, ""
        if is_long:
            distance = entry_price - current_price
        else:
            distance = current_price - entry_price
        sl_distance = sl * tick_size
        if distance > sl_distance:
            return True, f"sl_hit ({sl}t)"
        return False, ""

    def should_exit_via_trailing(
        self,
        entry_price: float,
        extreme_price: float,
        current_price: float,
        tick_size: float,
        is_long: bool = True,
        spread_ticks: float = 0.0,
    ) -> tuple[bool, str]:
        tr = self._adaptive_trail_ticks(spread_ticks)
        if tr <= 0:
            return False, ""
        if is_long:
            if current_price <= entry_price:
                return False, ""
            retrace = extreme_price - current_price
        else:
            if current_price >= entry_price:
                return False, ""
            retrace = current_price - extreme_price
        retrace_ticks = retrace / max(tick_size, 1e-12)
        if retrace_ticks >= tr:
            return True, f"trailing_exit ({retrace_ticks:.1f}t retrace, threshold={tr}t)"
        return False, ""

    def should_break_even(
        self, entry_price: float, current_price: float, tick_size: float, is_long: bool = True
    ) -> bool:
        if not self._break_even_enabled or self._break_even_trigger_ticks <= 0:
            return False
        if is_long:
            move_ticks = (current_price - entry_price) / max(tick_size, 1e-12)
        else:
            move_ticks = (entry_price - current_price) / max(tick_size, 1e-12)
        return move_ticks >= self._break_even_trigger_ticks

    @property
    def last_state(self) -> RiskState:
        return self._last_state
