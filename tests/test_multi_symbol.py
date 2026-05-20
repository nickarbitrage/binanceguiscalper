"""Unit tests for the multi-symbol Settings layer."""
from __future__ import annotations

import json
from pathlib import Path

from rascor.config import MAX_EXTRA_SYMBOLS, Settings, SymbolConfig


def test_primary_only_yields_one_engine_settings() -> None:
    s = Settings(symbol="DOGE_USDC", entry_pct=0.04)
    engines = s.iter_engine_settings()
    assert len(engines) == 1
    assert engines[0].symbol == "DOGE_USDC"
    assert engines[0].entry_pct == 0.04
    # Extras list must be empty in materialised settings (otherwise an engine
    # would spawn child engines recursively).
    assert engines[0].symbol_configs == []


def test_extras_produce_separate_engine_settings() -> None:
    s = Settings(symbol="A_USDT", entry_pct=0.01, leverage=20)
    s.symbol_configs = [
        SymbolConfig(enabled=True, symbol="B_USDT", entry_pct=0.02, leverage=10),
        SymbolConfig(enabled=True, symbol="C_USDT", entry_pct=0.03, leverage=5),
    ]
    engines = s.iter_engine_settings()
    assert [e.symbol for e in engines] == ["A_USDT", "B_USDT", "C_USDT"]
    assert [e.entry_pct for e in engines] == [0.01, 0.02, 0.03]
    assert [e.leverage for e in engines] == [20, 10, 5]


def test_disabled_extras_are_skipped() -> None:
    s = Settings(symbol="A_USDT")
    s.symbol_configs = [
        SymbolConfig(enabled=False, symbol="B_USDT"),
        SymbolConfig(enabled=True,  symbol="C_USDT"),
    ]
    engines = s.iter_engine_settings()
    assert [e.symbol for e in engines] == ["A_USDT", "C_USDT"]


def test_globals_inherit_from_parent_settings() -> None:
    """UIDs / proxy / paper / fee_monitor are GLOBAL: every engine sees them."""
    s = Settings(
        symbol="A_USDT",
        uids=["u1", "u2"],
        paper_mode=False,
        use_proxy=True,
        proxy_host="1.2.3.4",
        proxy_port="8080",
        fee_monitor_enabled=True,
        fee_monitor_period_sec=42.0,
        max_maker_fee_rate=0.0,
        auto_cancel_period_sec=3.0,
    )
    s.symbol_configs = [SymbolConfig(symbol="B_USDT")]
    engines = s.iter_engine_settings()
    for e in engines:
        assert e.uids == ["u1", "u2"]
        assert e.paper_mode is False
        assert e.use_proxy is True
        assert e.proxy_host == "1.2.3.4"
        assert e.fee_monitor_enabled is True
        assert e.fee_monitor_period_sec == 42.0
        assert e.auto_cancel_period_sec == 3.0


def test_save_load_roundtrip_multi_symbol(tmp_path: Path) -> None:
    s = Settings(symbol="A_USDT", entry_pct=0.01)
    s.symbol_configs = [
        SymbolConfig(enabled=True, symbol="B_USDT", entry_pct=0.02, leverage=15),
        SymbolConfig(enabled=False, symbol="C_USDT", entry_pct=0.03),
    ]
    path = tmp_path / "settings.json"
    s.save(path)
    raw = json.loads(path.read_text())
    assert "symbol_configs" in raw
    assert len(raw["symbol_configs"]) == 2

    loaded = Settings.load(path)
    assert loaded.symbol == "A_USDT"
    assert loaded.entry_pct == 0.01
    assert len(loaded.symbol_configs) == 2
    assert loaded.symbol_configs[0].symbol == "B_USDT"
    assert loaded.symbol_configs[0].leverage == 15
    assert loaded.symbol_configs[1].enabled is False


def test_legacy_settings_load_without_symbol_configs(tmp_path: Path) -> None:
    """Old-format settings.json (pre-v1.0.14) must still load cleanly."""
    legacy = {
        "uids": [],
        "symbol": "OLD_USDT",
        "entry_pct": 0.05,
        "leverage": 25,
        "paper_mode": True,
    }
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(legacy))
    loaded = Settings.load(path)
    assert loaded.symbol == "OLD_USDT"
    assert loaded.entry_pct == 0.05
    assert loaded.leverage == 25
    assert loaded.symbol_configs == []
    assert len(loaded.iter_engine_settings()) == 1


def test_max_extra_symbols_is_5_total() -> None:
    """Sanity: MAX_EXTRA_SYMBOLS is documented to be 4 (= 5 total)."""
    assert MAX_EXTRA_SYMBOLS == 4
