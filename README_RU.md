# binscalpgui — Binance Breakout Scalper + MEXC Arb Bot

Монорепозиторий с двумя независимыми торговыми ботами на PyQt6:

1. **scalpbot** — скальпинг-бот на Binance Futures с адаптивным интеллектом
2. **rascor** — арбитраж MEXC/Binance (legacy)

---

## scalpbot — Pre-Breakout Acceleration Scalping Engine

Слушает WebSocket-каналы Binance Futures (bookTicker, aggTrade, kline_5m, depth@100ms) и детектит breakouts используя модель персистентного давления, повторные атаки на хай, reclaim, grind, абсорбцию.

### Архитектура

```
Feeds (WS) → Processors (Delta, Tape, Liquidity, Orderbook)
           → HighPressureTracker (модель давления 0-100)
           → Adaptive Intelligence Pipeline
           → Entry Decision → ExecutionEngine → Position Management
```

### Адаптивный пайплайн

| Модуль | Назначение |
|--------|-----------|
| **HighPressureTracker** | Модель персистентного давления, momentum floor, фазовая гистерезис |
| **AdaptiveConfidenceModel** | 11-фичевая взвешенная уверенность (0-100) с обучением на исходах |
| **PressureEvolutionAnalyzer** | 5 трендов (strengthening/weakening/exhaustion/etc.) |
| **LiveBehavioralScorer** | EMA-сглаженный непрерывный скор |
| **FalseBreakoutSuppression** | 6 паттернов ложных пробоев с активным подавлением |
| **SetupQualityPredictor** | Вероятностная оценка качества сетапа перед входом |
| **HistoricalSimilarityEngine** | DTW + косинус + LCS поиск похожих сетапов |
| **PatternMemory** | Библиотека архетипов с aging |

### Логика входа

```
adjusted_confidence >= 55 AND trap < 60 AND quality >= 35
AND trend not weakening AND state in (ready, candidate)
```

При P≥80 и att≥5 качество снижается до 20; при P≥90 trap-порог поднимается до 70.

### Риск

- Фиксированный объём или риск-% на сделку
- Tick-based stop-loss + trailing
- Частичный TP (30%@2xRR, 30%@4xRR, остаток в трейле)
- Кулдаун, лимиты убытка и числа сделок

### Запуск

```bash
scalpbot\start.bat        # Windows
python -m scalpbot.main    # напрямую
```

---

## rascor — MEXC x Binance Decorrelation Arb (legacy)

Следит за top-of-book Binance Futures и MEXC Futures для одной монеты и торгует задержку между ними. См. `rascor/` для деталей.

---

## Структура

```
.
├── scalpbot/               # Binance breakout scalper (основной)
│   ├── strategy/           # 20+ модулей стратегии
│   ├── feeds/              # WebSocket потоки
│   ├── exchange/           # Binance клиент + paper engine
│   ├── orderbook/          # L2 стакан
│   ├── orderflow/          # Дельта + ликвидность
│   ├── gui/                # PyQt6 интерфейс
│   └── main.py             # Точка входа
├── rascor/                 # MEXC арб-бот (legacy)
├── tests/
├── worker/                 # Cloudflare Worker
├── .gitignore
└── README.md
```

## Требования

- Python 3.11+
- Аккаунт Binance Futures (paper mode включён по умолчанию)
- Windows 10/11

## Лицензия

Только для личного использования. Без гарантий.
