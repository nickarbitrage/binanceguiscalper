"""rascor entrypoint."""
from __future__ import annotations

import asyncio
import sys

import qasync
from PyQt6.QtWidgets import QApplication

from rascor.config import Settings
from rascor.gui.main_window import MainWindow
from rascor.utils.logger import Logger

# Toggle for the license / hardware-binding system.
# Set to True once you've deployed the Cloudflare Worker (see worker/DEPLOY.md)
# and replaced the PLACEHOLDER URL in rascor/license/client.py.
# When False, the bot starts without any activation code (DEV/personal use).
LICENSE_CHECK_ENABLED: bool = False


def main() -> int:
    app = QApplication(sys.argv)

    state = None
    if LICENSE_CHECK_ENABLED:
        # ---- License check (BEFORE we attach qasync to the loop) ----
        # The dialog runs aiohttp calls on its own one-shot loop, so we must
        # NOT have qasync's loop set as the running loop yet.
        from PyQt6.QtWidgets import QMessageBox

        from rascor.license.dialog import verify_license_blocking
        state = verify_license_blocking()
        if state is None:
            QMessageBox.critical(
                None,
                "rascor",
                "Активация не выполнена. Программа закрывается.",
            )
            return 1

    # ---- qasync setup (after license OK) ----
    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    logger = Logger()
    settings = Settings.load()

    logger.log("Settings loaded")
    logger.log("=== MEXC ARBITRAGE BOT v1.0.17 ===")
    if state is not None:
        logger.log(
            f"License: code={state.code} type={state.type} "
            f"expires_at={state.expires_at} (None=lifetime)"
        )
    else:
        logger.log("License: DEV build (LICENSE_CHECK_ENABLED=False, no activation required)")
    logger.log("Strategy: enter on Binance gap, exit on Binance reversal (ticks) or SL (ticks). No maxHold.")
    logger.log(
        "v1.0.17: + 1000-prefix symbol mapping (PEPE/SHIB/BONK/FLOKI/SATS etc. on Binance/Bybit are listed as 1000PEPEUSDT — auto-mapped and price-scaled). "
        "v1.0.16: + bundled certifi root CAs so Windows SSL handshakes to MEXC/Bybit don't fail. "
        "v1.0.15: + per-symbol status panel; + full per-symbol settings dialog (Edit… button). "
        "v1.0.14: + multi-symbol trading (up to 5 coins with per-coin settings). "
        "v1.0.13: + license server (Cloudflare Worker) + HW binding + remote ban. "
        "v1.0.12: + arm-after-convergence; + fee-monitor watchdog; + DNS pinned."
    )
    # DNS diagnostic — many users get `Could not contact DNS servers` on
    # fstream.binance.com / contract.mexc.com because their ISP DNS is
    # blocked or down.  We pin DNS to public resolvers (1.1.1.1 etc.) when
    # aiodns is installed, which is the case for the shipping build.
    from rascor.utils.proxy import PUBLIC_NAMESERVERS, public_dns_available
    if public_dns_available():
        logger.log(
            "DNS: public resolvers active (" + ", ".join(PUBLIC_NAMESERVERS[:3]) + ") "
            "— bypasses ISP DNS blocks."
        )
    else:
        logger.log(
            "DNS: WARN — aiodns missing, using system DNS.  If you see "
            "'Could not contact DNS servers' for fstream.binance.com or "
            "contract.mexc.com, install aiodns (pip install aiodns) OR enable "
            "proxy OR change Windows DNS to 1.1.1.1."
        )

    window = MainWindow(logger=logger, settings=settings, loop=loop, license_state=state)
    window.show()

    with loop:
        return loop.run_forever()  # type: ignore[no-any-return]


if __name__ == "__main__":
    raise SystemExit(main())
