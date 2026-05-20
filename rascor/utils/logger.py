"""Tiny pub-sub logger for GUI consumption."""
from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable


class Logger:
    """In-process pub-sub logger. The GUI subscribes to `subscribe()`."""

    def __init__(self, max_buffer: int = 2000) -> None:
        self._buffer: deque[str] = deque(maxlen=max_buffer)
        self._subscribers: list[Callable[[str], None]] = []
        self._counter = 68000

    def log(self, message: str) -> None:
        self._counter += 1
        ts = time.strftime("%H:%M:%S")
        line = f"[{self._counter}] {ts} {message}"
        self._buffer.append(line)
        for sub in self._subscribers:
            try:
                sub(line)
            except Exception:
                pass

    def subscribe(self, callback: Callable[[str], None]) -> Callable[[], None]:
        self._subscribers.append(callback)

        def unsubscribe() -> None:
            try:
                self._subscribers.remove(callback)
            except ValueError:
                pass

        return unsubscribe

    @property
    def buffer(self) -> list[str]:
        return list(self._buffer)

    def tagged(self, tag: str) -> TaggedLogger:
        """Return a child logger that prepends `[tag]` to every message.

        Useful for multi-symbol mode where each StrategyEngine wants its
        own per-symbol prefix in the shared log window.
        """
        return TaggedLogger(self, tag)


class TaggedLogger:
    """Wrapper around `Logger` that prefixes every message with `[tag]`.

    Forwards `subscribe()` / `buffer` to the underlying Logger so the GUI
    receives every line regardless of which (sub)logger emitted it.
    """

    def __init__(self, parent: Logger, tag: str) -> None:
        self._parent = parent
        self._tag = tag

    def log(self, message: str) -> None:
        self._parent.log(f"[{self._tag}] {message}")

    def subscribe(self, callback: Callable[[str], None]) -> Callable[[], None]:
        return self._parent.subscribe(callback)

    @property
    def buffer(self) -> list[str]:
        return self._parent.buffer

    def tagged(self, tag: str) -> TaggedLogger:
        return TaggedLogger(self._parent, f"{self._tag}|{tag}")
