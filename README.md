# rascor — MEXC x Binance scalper

Decorrelation arbitrage bot that watches the top-of-book on Binance Futures and
MEXC Futures for the same coin and trades the lag between them: when Binance
moves faster than MEXC by more than a configured threshold, it opens a position
on MEXC in the direction of the Binance move and closes it when Binance
retraces (TP) or when the position drifts adversely (SL).

The GUI mirrors the layout of `rascor v1.0.10` from the reference screenshot.

> **Disclaimer.** This tool authenticates against MEXC using the `u_id` web
> session cookie (which starts with `WEB...`). This is not the official API
> path and may violate MEXC's Terms of Service. Use at your own risk; account
> bans and fund freezes are possible. The author is not responsible for any
> losses. Paper-mode is enabled by default — leave it on until you know what
> you're doing.

## Features

- **WebSocket top-of-book feeds**
  - Binance Futures: `<symbol>@bookTicker` (real-time best bid/ask)
  - MEXC Contract: `sub.depth.full` (true top-of-book; the v1.0.10 fix
    avoids the incremental `sub.depth` stream that produced fake signals)
- **Decorrelation strategy**: entry on Binance gap, exit on Binance reversal
  in ticks, stop-loss in ticks, cooldown, max-loss / max-trades caps
- **MEXC trading via web token** (no API key required) using the documented
  `md5(timestamp + payload + g)` signing scheme used by the MEXC web app
- **Paper mode** — simulate fills locally, no real orders sent
- **Proxy support** for MEXC connections
- **PyQt6 dark UI** matching the reference layout

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

(Tested on Python 3.11+.)

## Run

```bash
rascor
# or:  python -m rascor.main
```

## Configuration

All settings are configured in the GUI and saved to `~/.rascor/settings.json`
when you press **Save settings**. The `UID` field is *never* persisted to disk —
you must paste it on each launch.

| Field | Meaning |
| --- | --- |
| `UID` | The `u_id` cookie value from a logged-in `mexc.com` browser session. Starts with `WEB...`. |
| `Symbol` | MEXC contract symbol with underscore, e.g. `UNI_USDT`. The Binance stream is the same coin without the underscore (e.g. `UNIUSDT`). |
| `Volume (USDT margin)` | Margin to commit per trade. Position notional = `Volume × Leverage`. |
| `Leverage` | Cross/Isolated leverage applied on MEXC. |
| `Вход от (%)` | Minimum signed gap `(binance_mid − mexc_mid) / mexc_mid · 100` to enter. |
| `Выход: откат Binance (тиков)` | TP: how many ticks Binance must retrace from its post-entry extreme to trigger close. |
| `Макс. разрыв (%, 0=off)` | Anomaly filter — skip entries when the gap exceeds this. `0` disables. |
| `Стоп-лосс (тиков)` | SL: ticks of adverse MEXC move from entry that closes the position. |
| `Cooldown (sec)` | Pause after each close before the next entry. |
| `Max loss (USDT, 0 = off)` | Stop entering after cumulative realized loss reaches this. |
| `Max trades (0 = off)` | Stop entering after this many trades. |
| `Order type` | `IOC-LIMIT` (default), `LIMIT`, `POST-ONLY`, `FOK`, `MARKET`. |
| `Open type` | `ISOLATED` (default) or `CROSS`. |
| `Paper mode` | When checked, no real orders are sent. **On by default.** |
| `Use Proxy` + host/port/user/pass | HTTP proxy used for MEXC requests. |

## How to obtain the MEXC `u_id` (WEB token)

1. Log in at <https://www.mexc.com>.
2. Open DevTools (F12) → **Application** tab → **Cookies** → `https://www.mexc.com`.
3. Copy the value of the cookie named `u_id`. It starts with `WEB...`.
4. Paste it into the *UID* field of rascor.

The token is valid for several hours and rotates after re-login.

## Strategy details

```
gap_pct = (binance_mid − mexc_mid) / mexc_mid · 100
```

* **Entry.** When `|gap_pct| ≥ Вход от (%)` and (`Макс. разрыв` is `0`
  or `|gap_pct| ≤ Макс. разрыв`):
  * `gap > 0` → Binance is leading higher → **OPEN LONG** on MEXC at best ask.
  * `gap < 0` → Binance is leading lower → **OPEN SHORT** on MEXC at best bid.

* **Exit (TP).** Track Binance's extreme since entry (peak for long, trough
  for short). Close when Binance has retraced from it by `Выход (тиков)`
  ticks, where 1 tick = MEXC contract `priceUnit`.

* **Exit (SL).** Close immediately when the MEXC bid (for long) or ask
  (for short) has moved adversely by `Стоп-лосс (тиков)` from the entry
  fill price.

* **Cooldown.** Sleep `Cooldown (sec)` after each close.

* **Caps.** `Max loss (USDT)` halts new entries when cumulative realized
  PnL is more negative; `Max trades` halts new entries after N closes.

## Project layout

```
rascor/
├── config.py               # Settings dataclass + load/save
├── feeds/
│   ├── binance_feed.py     # Binance Futures @bookTicker WS
│   └── mexc_feed.py        # MEXC Contract sub.depth.full WS
├── exchange/
│   └── mexc_client.py      # MEXC web-token signed REST client (curl_cffi)
├── strategy/
│   └── engine.py           # Decorrelation entry/exit/SL/cooldown loop
├── gui/
│   └── main_window.py      # PyQt6 window matching the v1.0.10 screenshot
├── utils/logger.py         # In-process pub/sub logger
└── main.py                 # qasync entrypoint
```

## Development

```bash
pip install -e ".[dev]"
ruff check .
pytest
```

## License

For the user's personal, educational use only. No warranty.
