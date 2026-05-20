# binscalpgui — Binance Breakout Scalper с адаптивным интеллектом

Скальпинг-бот на Binance Futures с моделью персистентного давления — атаки на хай, reclaim, grind, абсорбция, уверенность с обучением на исходах, подавление ложных пробоев.

WebSocket (bookTicker, aggTrade, kline_5m, depth@100ms) + PyQt6 GUI.

---

## Как работает

```
Feeds → Processors (Delta, Tape, Liquidity, Orderbook)
      → HighPressureTracker (давление 0-100)
      → Adaptive Intelligence Pipeline
      → Entry Decision → Execution → Position Management
```

Система мыслит как трейдер за лентой: накапливает **pressure score** от того, как цена repeatedly атакует 5m high, насколько быстро восстанавливается после откатов, как формирует grind, поглощаются ли продавцы. Адаптивная модель с 11 обученными весами превращает это в confidence (0-100), который фильтруется через подавление ловушек, прогноз качества и анализ тренда.

## Адаптивный пайплайн

| Модуль | Назначение |
|--------|-----------|
| **HighPressureTracker** | Модель давления 0-100, momentum floor, фазовая гистерезис |
| **AdaptiveConfidenceModel** | 11-фичевая взвешенная уверенность с обучением |
| **PressureEvolutionAnalyzer** | 5 трендов (усиление/ослабление/истощение/скрытое продолжение/нейтрально) |
| **LiveBehavioralScorer** | EMA-сглаженный непрерывный скор |
| **FalseBreakoutSuppression** | 6 паттернов ложных пробоев с активным подавлением |
| **SetupQualityPredictor** | Вероятностная оценка качества сетапа |
| **HistoricalSimilarityEngine** | DTW + косинус + LCS поиск похожих сетапов |
| **PatternMemory** | Библиотека архетипов с aging |

## Логика входа

```
adjusted_confidence >= 55 AND trap < 60 AND quality >= 35
AND trend not weakening AND state in (ready, candidate)
```

При P≥80 & att≥5 качество снижается до 20; при P≥90 trap-порог поднимается до 70.

## Риск-менеджмент

- Фиксированный объём (USDT) или риск-% на сделку
- Tick-based стоп-лосс + trailing
- Частичный TP (30%@2xRR, 30%@4xRR, остаток в трейле)
- Кулдаун, лимит убытка и числа сделок
- Paper mode по умолчанию

## Структура

```
├── scalpbot/
│   ├── strategy/           # 20+ модулей
│   ├── feeds/              # WSS binance + REST fallback
│   ├── exchange/           # Binance клиент + paper engine
│   ├── orderbook/          # L2 стакан
│   ├── orderflow/          # Дельта + ликвидность
│   ├── gui/                # PyQt6 тёмный интерфейс
│   └── main.py             # Точка входа
├── tests/
├── worker/                 # Cloudflare Worker
├── .gitignore
└── README.md
```

## Требования

- Python 3.11+
- Windows 10/11
- Аккаунт Binance Futures (paper mode включён)

## Быстрый старт

```bash
install.bat    # один раз: .venv + зависимости
start.bat      # запуск GUI
```

## Лицензия

Только для личного использования. Без гарантий.
