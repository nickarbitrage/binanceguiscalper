"""Order execution — dispatches to real Binance or paper engine.
Supports LONG and SHORT entries and exits.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from scalpbot.exchange.binance_client import (
    BinanceClient,
    BinanceError,
    Side,
    TimeInForce,
)
from scalpbot.exchange.paper_engine import PaperEngine, PaperTrade


@dataclass
class ExecutionResult:
    success: bool
    order_id: str = ""
    fill_price: float = 0.0
    filled_qty: float = 0.0
    error: str = ""
    raw: dict[str, Any] | None = None


class ExecutionEngine:
    def __init__(
        self,
        client: BinanceClient | None = None,
        paper: PaperEngine | None = None,
        paper_mode: bool = True,
        slippage_ticks: int = 2,
        entry_latency_ms: int = 0,
        exit_latency_ms: int = 0,
    ) -> None:
        self._client = client
        self._paper = paper or PaperEngine(slippage_ticks=slippage_ticks)
        self._paper_mode = paper_mode
        self._slippage_ticks = slippage_ticks
        self._entry_latency_ms = entry_latency_ms
        self._exit_latency_ms = exit_latency_ms

    @property
    def paper(self) -> PaperEngine:
        return self._paper

    @property
    def in_position(self) -> bool:
        return self._paper.in_position

    @property
    def position(self):
        return self._paper.position

    @property
    def is_paper(self) -> bool:
        return self._paper_mode

    # ---- LONG ----

    async def enter_long(
        self,
        symbol: str,
        quantity: float,
        price: float,
        order_type: str = "IOC-LIMIT",
        leverage: int = 20,
    ) -> ExecutionResult:
        return await self._enter(
            symbol=symbol, quantity=quantity, price=price,
            order_type=order_type, side=Side.BUY,
            paper_enter=self._paper.enter_long,
        )

    async def exit_long(
        self,
        symbol: str,
        quantity: float,
        price: float,
        order_type: str = "MARKET",
        reduce_only: bool = True,
    ) -> ExecutionResult:
        return await self._exit(
            symbol=symbol, quantity=quantity, price=price,
            order_type=order_type, side=Side.SELL,
            paper_exit=lambda p, **kw: self._paper.exit_long(p, kw.get("reason", "manual")),
            reduce_only=reduce_only,
        )

    # ---- SHORT ----

    async def enter_short(
        self,
        symbol: str,
        quantity: float,
        price: float,
        order_type: str = "IOC-LIMIT",
        leverage: int = 20,
    ) -> ExecutionResult:
        return await self._enter(
            symbol=symbol, quantity=quantity, price=price,
            order_type=order_type, side=Side.SELL,
            paper_enter=self._paper.enter_short,
        )

    async def exit_short(
        self,
        symbol: str,
        quantity: float,
        price: float,
        order_type: str = "MARKET",
        reduce_only: bool = True,
    ) -> ExecutionResult:
        return await self._exit(
            symbol=symbol, quantity=quantity, price=price,
            order_type=order_type, side=Side.BUY,
            paper_exit=lambda p, **kw: self._paper.exit_short(p, kw.get("reason", "manual")),
            reduce_only=reduce_only,
        )

    # ---- generic helpers ----

    async def _enter(
        self,
        symbol: str,
        quantity: float,
        price: float,
        order_type: str,
        side: Side,
        paper_enter,
    ) -> ExecutionResult:
        if self._paper_mode:
            if self._entry_latency_ms > 0:
                await asyncio.sleep(self._entry_latency_ms / 1000.0)
            pos = paper_enter(symbol, quantity, price)
            if pos:
                return ExecutionResult(
                    success=True, fill_price=pos.entry_price,
                    filled_qty=pos.quantity, raw={},
                )
            return ExecutionResult(success=False, error="already in position")

        if self._client is None:
            return ExecutionResult(success=False, error="no live client configured")

        try:
            raw = await self._place_order(symbol, side, quantity, price, order_type)
            status = raw.get("status", "")
            fill_price = float(raw.get("avgPrice", 0) or raw.get("price", 0))
            filled_qty = float(raw.get("executedQty", 0))
            return ExecutionResult(
                success=status in ("FILLED", "PARTIALLY_FILLED", "NEW"),
                order_id=str(raw.get("orderId", "")),
                fill_price=fill_price,
                filled_qty=filled_qty,
                raw=raw,
            )
        except BinanceError as e:
            return ExecutionResult(success=False, error=str(e))

    async def _exit(
        self,
        symbol: str,
        quantity: float,
        price: float,
        order_type: str,
        side: Side,
        paper_exit,
        reduce_only: bool = True,
    ) -> ExecutionResult:
        if self._paper_mode:
            if self._exit_latency_ms > 0:
                await asyncio.sleep(self._exit_latency_ms / 1000.0)
            t = paper_exit(price, reason="tp_sl")
            if t:
                return ExecutionResult(
                    success=True, fill_price=t.exit_price,
                    filled_qty=t.quantity,
                )
            return ExecutionResult(success=False, error="no position to exit")

        if self._client is None:
            return ExecutionResult(success=False, error="no live client configured")

        try:
            raw = await self._place_order(symbol, side, quantity, price, order_type, reduce_only)
            status = raw.get("status", "")
            fill_price = float(raw.get("avgPrice", 0) or raw.get("price", 0))
            filled_qty = float(raw.get("executedQty", 0))
            return ExecutionResult(
                success=status in ("FILLED", "PARTIALLY_FILLED", "NEW"),
                order_id=str(raw.get("orderId", "")),
                fill_price=fill_price,
                filled_qty=filled_qty,
                raw=raw,
            )
        except BinanceError as e:
            return ExecutionResult(success=False, error=str(e))

    async def _place_order(
        self,
        symbol: str,
        side: Side,
        quantity: float,
        price: float,
        order_type: str,
        reduce_only: bool = False,
    ) -> dict[str, Any]:
        if order_type.upper() == "MARKET":
            return await self._client.place_market_order(
                symbol=symbol, side=side, quantity=quantity,
                reduce_only=reduce_only,
            )
        elif order_type.upper() == "IOC-LIMIT":
            return await self._client.place_ioc_limit_order(
                symbol=symbol, side=side, quantity=quantity, price=price,
            )
        else:
            return await self._client.place_order(
                symbol=symbol, side=side, quantity=quantity,
                price=price, order_type=order_type,
                reduce_only=reduce_only,
            )

    async def close_all(self, symbol: str, price: float) -> list[ExecutionResult]:
        if self._paper_mode:
            trades = self._paper.close_all(price)
            return [
                ExecutionResult(success=True, fill_price=t.exit_price, filled_qty=t.quantity)
                for t in trades
            ]
        if self._client is None:
            return [ExecutionResult(success=False, error="no live client")]
        try:
            positions = await self._client.get_positions(symbol)
            results = []
            for pos in positions:
                qty = abs(pos.position_amt)
                if qty < 1e-12:
                    continue
                if pos.position_amt > 0:
                    r = await self.exit_long(symbol, qty, price)
                else:
                    r = await self.exit_short(symbol, qty, price)
                results.append(r)
            return results
        except BinanceError as e:
            return [ExecutionResult(success=False, error=str(e))]

    async def refresh_position(self, symbol: str) -> None:
        if self._paper_mode:
            return
        if self._client is None:
            return
        try:
            positions = await self._client.get_positions(symbol)
            for pos in positions:
                if abs(pos.position_amt) > 0:
                    side = "LONG" if pos.position_amt > 0 else "SHORT"
                    if side == "LONG":
                        self._paper._position = self._paper.enter_long(
                            symbol, abs(pos.position_amt), pos.entry_price,
                        )
                    else:
                        self._paper._position = self._paper.enter_short(
                            symbol, abs(pos.position_amt), pos.entry_price,
                        )
                    return
            self._paper._position = None
        except BinanceError:
            pass

    def update_mark(self, mark_price: float) -> None:
        self._paper.update_mark_price(mark_price)
