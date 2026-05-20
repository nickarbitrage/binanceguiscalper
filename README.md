# binscalpgui — Binance Breakout Scalper + MEXC Arb Bot

Monorepo with two independent trading bots sharing the same PyQt6 GUI framework:

1. **scalpbot** — Binance Futures breakout scalping bot with adaptive intelligence
2. **rascor** — MEXC/Binance decorrelation arb bot (legacy)

---

## scalpbot — Pre-Breakout Acceleration Scalping Engine

Listens to Binance Futures WebSocket feeds (bookTicker, aggTrade, kline_5m, depth@100ms) and detects breakout setups using persistent pressure intelligence — repeated resistance attacks, reclaim behavior, grind structure, absorption, and confidence acceleration.

### Architecture

```
Feeds (WS) → Processors (Delta, Tape, Liquidity, Orderbook)
           → HighPressureTracker (persistent pressure model)
           → Adaptive Intelligence Pipeline
           → Entry Decision → ExecutionEngine → Position Management
```

### Adaptive Intelligence Pipeline

| Module | Purpose |
|--------|---------|
| **HighPressureTracker** | Persistent pressure model (0-100), momentum floor, phase hysteresis |
| **AdaptiveConfidenceModel** | 11-feature weighted confidence with outcome learning |
| **PressureEvolutionAnalyzer** | 5 trend states (strengthening/weakening/exhaustion/etc.) |
| **LiveBehavioralScorer** | EMA-smoothed continuous behavioral scoring |
| **FalseBreakoutSuppression** | 6 trap pattern detectors with active confidence suppression |
| **SetupQualityPredictor** | Probabilistic pre-entry breakout quality estimation |
| **HistoricalSimilarityEngine** | DTW + cosine + LCS matching against past setups |
| **PatternMemory** | Elite archetype library with aging |

### Entry Logic

```
adjusted_confidence >= 55 AND trap < 60 AND quality >= 35
AND trend not weakening AND state in (ready, candidate)
```

With pressure override: P≥80 & att≥5 relaxes quality to 20; P≥90 relaxes trap to 70.

### Risk

- Fixed volume or risk-per-trade sizing
- Tick-based stop-loss + trailing stop
- Partial TP ladder (30%@2xRR, 30%@4xRR, remainder trails)
- Cooldown, max loss, max trades caps

### Start

```bash
scalpbot\start.bat        # Windows
python -m scalpbot.main    # direct
```

---

## rascor — MEXC x Binance Decorrelation Arb (legacy)

Watches top-of-book on Binance Futures and MEXC Futures for the same coin and trades the lag between them. See `rascor/` for details.

---

## Project Layout

```
.
├── scalpbot/               # Binance breakout scalper (main)
│   ├── strategy/           # 20+ strategy modules
│   ├── feeds/              # WebSocket feeds
│   ├── exchange/           # Binance client + paper engine
│   ├── orderbook/          # L2 orderbook reconstruction
│   ├── orderflow/          # Delta + liquidity analysis
│   ├── gui/                # PyQt6 interface
│   └── main.py             # Entry point
├── rascor/                 # MEXC arb bot (legacy)
├── tests/
├── worker/                 # Cloudflare Worker
├── .gitignore
└── README.md
```

## Requirements

- Python 3.11+
- Binance Futures account (paper mode enabled by default)
- Windows 10/11 recommended

## License

For personal, educational use only. No warranty.
