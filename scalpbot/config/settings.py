"""Bot configuration — breakout scalping settings with JSON persistence."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import ClassVar

SETTINGS_PATH = Path.home() / ".scalpbot" / "settings.json"


@dataclass
class Settings:
    # ---- API credentials ----
    api_key: str = ""
    api_secret: str = ""

    # ---- Symbol ----
    symbol: str = "DOGEUSDT"

    # ---- Sizing ----
    volume_usdt: float = 30.0
    leverage: int = 20

    # ---- Breakout proximity / confirmation ----
    proximity_to_high_pct: float = 1.0
    breakout_confirmation_pct: float = 0.01

    # ---- Tape speed filters ----
    trades_per_second_multiplier: float = 1.2
    volume_per_second_multiplier: float = 1.2

    # ---- Orderflow / imbalance ----
    aggressive_buy_delta_threshold: float = 0.0
    orderbook_imbalance_threshold: float = 0.1
    spread_compression_threshold: float = 0.0

    # ---- Exit ----
    trailing_retrace_ticks: int = 2
    stop_loss_ticks: int = 3

    # ---- Pacing / limits ----
    cooldown_sec: float = 1.0
    max_loss_usdt: float = 0.0
    max_trades: int = 0

    # ---- Order types ----
    open_order_type: str = "IOC-LIMIT"
    close_order_type: str = "MARKET"
    slippage_ticks: int = 2
    cancel_timeout_ms: int = 500

    # ---- Risk ----
    break_even_enabled: bool = True
    break_even_trigger_ticks: int = 10

    # ---- Entry quality ----
    multi_tick_confirm_ms: int = 0
    velocity_threshold_pct: float = 0.0
    cluster_window_ms: int = 1000
    cluster_burst_count: int = 5
    fake_breakout_reject_ticks: int = 1

    # ---- Mode ----
    paper_mode: bool = True
    use_testnet: bool = False
    debug_mode: bool = False
    sound_enabled: bool = False

    # ---- Paper simulation ----
    entry_latency_ms: int = 50
    exit_latency_ms: int = 50
    miss_fill_pct: float = 0.0
    liquidity_impact: float = 0.0

    # ---- Network ----
    futures_ws_url: str = "fstream.binance.com"

    # ---- Partial take-profit ----
    tp1_ratio: float = 0.3
    tp1_rr: float = 2.0
    tp2_ratio: float = 0.3
    tp2_rr: float = 4.0

    # ---- Volatility-adaptive stops ----
    sl_spread_mult: float = 2.0
    trail_spread_mult: float = 1.0

    # ---- Candle maturity ----
    candle_maturity_sec: float = 15.0

    # ---- Risk-per-trade ----
    risk_per_trade_pct: float = 0.5

    # ---- Scoring ----
    long_score_threshold: float = 30.0
    short_score_threshold: float = 30.0

    # ---- Proxy ----
    use_proxy: bool = False
    proxy_type: str = "HTTP"
    proxy_host: str = ""
    proxy_port: str = ""
    proxy_user: str = ""
    proxy_pass: str = ""

    PRESETS: ClassVar[dict[str, dict]] = {
        "AGGRESSIVE": {
            "proximity_to_high_pct": 2.0,
            "breakout_confirmation_pct": 0.005,
            "trades_per_second_multiplier": 1.0,
            "volume_per_second_multiplier": 1.0,
            "orderbook_imbalance_threshold": -0.2,
            "stop_loss_ticks": 5,
            "trailing_retrace_ticks": 1,
            "cooldown_sec": 0.5,
            "multi_tick_confirm_ms": 0,
            "velocity_threshold_pct": 0.0,
        },
        "BALANCED": {
            "proximity_to_high_pct": 1.0,
            "breakout_confirmation_pct": 0.01,
            "trades_per_second_multiplier": 1.2,
            "volume_per_second_multiplier": 1.2,
            "orderbook_imbalance_threshold": 0.1,
            "stop_loss_ticks": 3,
            "trailing_retrace_ticks": 2,
            "cooldown_sec": 1.0,
            "multi_tick_confirm_ms": 200,
            "velocity_threshold_pct": 0.02,
        },
        "CONSERVATIVE": {
            "proximity_to_high_pct": 0.5,
            "breakout_confirmation_pct": 0.03,
            "trades_per_second_multiplier": 2.0,
            "volume_per_second_multiplier": 2.0,
            "orderbook_imbalance_threshold": 0.3,
            "stop_loss_ticks": 2,
            "trailing_retrace_ticks": 3,
            "cooldown_sec": 2.0,
            "multi_tick_confirm_ms": 500,
            "velocity_threshold_pct": 0.05,
        },
    }

    def apply_preset(self, name: str) -> None:
        vals = self.PRESETS.get(name.upper())
        if vals is None:
            return
        for k, v in vals.items():
            if k in self.__dataclass_fields__:
                setattr(self, k, v)

    _ORDER_TYPE_CODES = {
        "LIMIT": 1,
        "POST-ONLY": 2,
        "IOC-LIMIT": 3,
        "FOK": 4,
        "MARKET": 5,
    }

    @property
    def proxy_url(self) -> str | None:
        if not self.use_proxy or not self.proxy_host:
            return None
        scheme = "socks5" if self.proxy_type.upper() == "SOCKS5" else "http"
        auth = ""
        if self.proxy_user:
            auth = f"{self.proxy_user}:{self.proxy_pass}@" if self.proxy_pass else f"{self.proxy_user}@"
        portp = f":{self.proxy_port}" if self.proxy_port else ""
        return f"{scheme}://{auth}{self.proxy_host}{portp}"

    @property
    def open_order_type_code(self) -> int:
        return self._ORDER_TYPE_CODES.get(self.open_order_type.upper(), 3)

    @property
    def close_order_type_code(self) -> int:
        return self._ORDER_TYPE_CODES.get(self.close_order_type.upper(), 5)

    # ---- persistence ----

    def save(self, path: Path | None = None) -> None:
        path = path or SETTINGS_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        d = asdict(self)
        d["api_key"] = ""
        d["api_secret"] = ""
        path.write_text(json.dumps(d, indent=2, ensure_ascii=False))

    @classmethod
    def load(cls, path: Path | None = None) -> Settings:
        path = path or SETTINGS_PATH
        if not path.exists():
            return cls()
        try:
            data = json.loads(path.read_text())
        except Exception:
            return cls()
        if not isinstance(data, dict):
            return cls()
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)
