# binscalpgui — Binance Breakout Scalper with Adaptive Intelligence

Binance Futures breakout scalping bot that detects setups using persistent pressure intelligence — repeated resistance attacks, reclaim behavior, grind structure, absorption, and confidence acceleration — with adaptive learning from outcomes and trap suppression.

Built on WebSocket feeds (bookTicker, aggTrade, kline_5m, depth@100ms) with a PyQt6 GUI.

---

## How It Works

```
Feeds → Processors (Delta, Tape, Liquidity, Orderbook)
      → HighPressureTracker (persistent pressure 0-100)
      → Adaptive Intelligence Pipeline
      → Entry Decision → Execution → Position Management
```

The system thinks like a discretionary tape trader: it accumulates a **pressure score** from how price repeatedly attacks the 5m high, how fast it reclaims after pullbacks, whether it's grinding up with higher lows, and whether sellers are being absorbed. An **adaptive confidence model** with 11 learned feature weights converts this into a 0-100 score, which is then filtered through trap suppression, quality prediction, and trend analysis before allowing entry.

## Adaptive Pipeline

| Module | Purpose |
|--------|---------|
| **HighPressureTracker** | Persistent pressure model (0-100), momentum floor, phase hysteresis |
| **AdaptiveConfidenceModel** | 11-feature weighted confidence with outcome learning |
| **PressureEvolutionAnalyzer** | 5 trend states (strengthening/weakening/exhaustion/hidden_continuation/neutral) |
| **LiveBehavioralScorer** | EMA-smoothed continuous scoring, no hard resets |
| **FalseBreakoutSuppression** | 6 trap pattern detectors with active confidence suppression |
| **SetupQualityPredictor** | Probabilistic pre-entry breakout quality estimation |
| **HistoricalSimilarityEngine** | DTW + cosine similarity + LCS event matching |
| **PatternMemory** | Elite archetype library with pattern aging |

## Entry Logic

```
adjusted_confidence >= 55 AND trap < 60 AND quality >= 35
AND trend not weakening AND state in (ready, candidate)
```

Pressure override: P≥80 & att≥5 relaxes quality to 20; P≥90 relaxes trap to 70.

## Risk Management

- Fixed volume (USDT) or risk-per-trade %
- Tick-based stop-loss + trailing stop
- Partial take-profit ladder (30% @ 2xRR, 30% @ 4xRR, remainder trails)
- Cooldown, max loss, max trade caps
- Paper mode by default

## Project Layout

```
├── scalpbot/
│   ├── strategy/           # 20+ modules
│   │   ├── breakout_engine.py       # Main orchestrator
│   │   ├── high_pressure_tracker.py # Core pressure model
│   │   ├── adaptive_confidence.py   # Learned feature weights
│   │   ├── false_breakout_suppression.py  # Trap detection
│   │   ├── setup_quality_predictor.py     # Quality estimation
│   │   ├── pressure_evolution.py     # Trend analysis
│   │   ├── live_behavioral_scoring.py # Continuous scoring
│   │   ├── historical_similarity.py  # DTW matching
│   │   ├── pattern_memory.py         # Archetype library
│   │   ├── sequence_recorder.py      # Buildup sequence tracking
│   │   ├── pre_breakout.py           # Thin wrapper
│   │   ├── risk_manager.py           # SL/trailing/TP/cooldown
│   │   ├── quality_tracker.py        # Entry quality stats
│   │   ├── scoring.py                # Scoring engine
│   │   ├── tape_speed.py             # Trade flow analysis
│   │   ├── snapshot_exporter.py      # Market state capture
│   │   ├── replay_engine.py          # Frame-by-frame replay
│   │   ├── false_breakout_fingerprinter.py
│   │   ├── setup_clusterer.py        # Setup clustering
│   │   └── behavioral_store.py       # Persistence layer
│   ├── feeds/               # WSS binance feeds + REST fallback
│   ├── exchange/            # Binance client + paper engine
│   ├── orderbook/           # L2 orderbook reconstruction
│   ├── orderflow/           # Delta + liquidity analysis
│   ├── gui/                 # PyQt6 dark interface
│   └── main.py              # Entry point
├── tests/
├── worker/                  # Cloudflare Worker
├── .gitignore
└── README.md
```

## Requirements

- Python 3.11+
- Windows 10/11
- Binance Futures account (paper mode enabled by default)

## Quick Start

```bash
install.bat    # one-time: creates .venv, installs deps
start.bat      # launches GUI
```

## License

For personal, educational use only. No warranty.
