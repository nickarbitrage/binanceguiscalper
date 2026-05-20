"""Websocket flow recorder — saves market data for later replay."""
from __future__ import annotations

import json
import time
from collections import deque
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

from scalpbot.feeds.binance_bookticker import BinanceBookTickerFeed
from scalpbot.feeds.binance_trades import AggTrade, BinanceAggTradeFeed
from scalpbot.feeds.binance_kline import Kline, BinanceKlineFeed
from scalpbot.utils.logger import Logger

RECORDINGS_DIR = Path.home() / ".scalpbot" / "recordings"


@dataclass
class RecordedEvent:
    timestamp: float
    stream: str  # bookTicker | aggTrade | kline
    data: dict[str, Any]


class Recorder:
    def __init__(self, logger: Logger, symbol: str) -> None:
        self._logger = logger
        self._symbol = symbol
        self._events: list[RecordedEvent] = []
        self._recording = False

    def record(self, stream: str, data: dict[str, Any]) -> None:
        if not self._recording:
            return
        self._events.append(RecordedEvent(
            timestamp=time.monotonic(),
            stream=stream,
            data=data,
        ))

    def start(self) -> None:
        self._events.clear()
        self._recording = True
        self._logger.log(f"recording started for {self._symbol}")

    def stop(self) -> str | None:
        self._recording = False
        if not self._events:
            self._logger.log("recording: no events saved")
            return None
        RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%d_%H%M%S")
        path = RECORDINGS_DIR / f"{self._symbol}_{ts}.json"
        data = {
            "symbol": self._symbol,
            "recorded_at": ts,
            "events": [asdict(e) for e in self._events],
        }
        path.write_text(json.dumps(data, indent=2))
        self._logger.log(f"recording saved: {path} ({len(self._events)} events)")
        return str(path)

    @property
    def is_recording(self) -> bool:
        return self._recording
