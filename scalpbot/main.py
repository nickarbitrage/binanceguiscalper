"""scalpbot entrypoint — Binance Futures breakout scalping terminal."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# Ensure package is importable when run directly
_pkg_root = str(Path(__file__).resolve().parent.parent)
if _pkg_root not in sys.path:
    sys.path.insert(0, _pkg_root)

import qasync
from PyQt6.QtWidgets import QApplication

from scalpbot.config.settings import SETTINGS_PATH, Settings
from scalpbot.gui.main_window import MainWindow
from scalpbot.utils.logger import Logger
from scalpbot.utils.proxy import public_dns_available


def main() -> int:
    app = QApplication(sys.argv)

    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    logger = Logger()
    settings = Settings.load()

    logger.log("Settings loaded")
    logger.log("=== SCALPBOT — Binance Futures Breakout Scalper ===")
    logger.log(
        "Strategy: 5m high breakout + tape acceleration + orderflow. "
        "Long only. One symbol at a time."
    )

    dbg_msg = ""
    if public_dns_available():
        dbg_msg = "DNS: public resolvers active"
    else:
        dbg_msg = (
            "DNS: using system DNS (install aiodns for public resolvers)"
        )
    logger.log(dbg_msg)

    window = MainWindow(logger=logger, settings=settings, loop=loop)
    window.show()
    window.start_late_init()

    with loop:
        return loop.run_forever()


if __name__ == "__main__":
    raise SystemExit(main())
