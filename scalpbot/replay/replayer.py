"""Replay saved market data sessions for backtesting / debugging."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from scalpbot.feeds.binance_bookticker import BinanceBookTickerFeed
from scalpbot.feeds.binance_trades import AggTrade
from scalpbot.feeds.binance_kline import Kline
from scalpbot.strategy.breakout_engine import BreakoutEngine
from scalpbot.strategy.breakout_detector import BreakoutSignal
from scalpbot.strategy.tape_speed import TapeSpeedAnalyzer
from scalpbot.strategy.orderbook_imbalance import OrderbookImbalanceAnalyzer
from scalpbot.utils.logger import Logger


class Replayer:
    def __init__(self, logger: Logger) -> None:
        self._logger = logger

    def list_recordings(self) -> list[Path]:
        rec_dir = Path.home() / ".scalpbot" / "recordings"
        if not rec_dir.exists():
            return []
        return sorted(rec_dir.glob("*.json"))

    async def replay(
        self,
        path: Path,
        on_book=None,
        on_trade=None,
        on_kline=None,
        speed: float = 1.0,
    ) -> None:
        data = json.loads(path.read_text())
        symbol = data.get("symbol", "?")
        events = data.get("events", [])
        self._logger.log(f"replaying {path.name} ({len(events)} events, {speed}x)")

        tape = TapeSpeedAnalyzer()
        ob = OrderbookImbalanceAnalyzer()

        for event in events:
            stream = event.get("stream", "")
            edata = event.get("data", {})

            if stream == "bookTicker":
                bid = float(edata.get("b", 0))
                ask = float(edata.get("a", 0))
                if on_book:
                    on_book(bid, ask, edata.get("T", 0))
            elif stream == "aggTrade":
                trade = AggTrade(
                    event_time=edata.get("E", 0),
                    trade_id=edata.get("t", 0),
                    price=float(edata.get("p", 0)),
                    quantity=float(edata.get("q", 0)),
                    is_buyer_maker=edata.get("m", True),
                    timestamp=edata.get("T", 0),
                )
                tape.on_trade(trade)
                if on_trade:
                    on_trade(trade)
            elif stream == "kline":
                k = edata.get("k", {})
                kline = Kline(
                    symbol=k.get("s", symbol),
                    interval=k.get("i", "5m"),
                    open_time=k.get("t", 0),
                    close_time=k.get("T", 0),
                    open=float(k.get("o", 0)),
                    high=float(k.get("h", 0)),
                    low=float(k.get("l", 0)),
                    close=float(k.get("c", 0)),
                    volume=float(k.get("v", 0)),
                    is_final=k.get("x", False),
                )
                if on_kline:
                    on_kline(kline)

            delay = 0.001 / speed
            await asyncio.sleep(delay)

        self._logger.log("replay finished")
