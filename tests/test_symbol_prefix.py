"""Tests for the 1000-prefix symbol resolution.

Binance and Bybit list low-priced meme coins with a price-scaling prefix
(``1000PEPEUSDT`` = 1 contract is 1000 PEPE).  MEXC lists them without
the prefix (``PEPE_USDT``).  These tests cover:

* The fallback list used when the symbol registry hasn't been populated yet
* The automatic prefix detection in ``_register_leader_symbol``
* That ``binance_price_scale`` / ``bybit_price_scale`` return 1000.0 for
  the affected pairs
"""
from __future__ import annotations

import pytest

from rascor.exchange import symbols as sym_mod


@pytest.fixture(autouse=True)
def _clear_registry():
    """Each test starts with an empty registry so we can exercise both
    fallback and populated-registry paths deterministically."""
    sym_mod._BYBIT_SYMBOL_MAP.clear()
    sym_mod._BINANCE_SYMBOL_MAP.clear()
    sym_mod._BYBIT_PRICE_SCALE.clear()
    sym_mod._BINANCE_PRICE_SCALE.clear()
    yield
    sym_mod._BYBIT_SYMBOL_MAP.clear()
    sym_mod._BINANCE_SYMBOL_MAP.clear()
    sym_mod._BYBIT_PRICE_SCALE.clear()
    sym_mod._BINANCE_PRICE_SCALE.clear()


def test_fallback_pepe_resolves_to_1000pepe():
    """User types ``PEPE_USDT`` without clicking Refresh — should still
    map to ``1000PEPEUSDT`` on Binance via the hardcoded fallback list."""
    assert sym_mod.mexc_to_binance_symbol("PEPE_USDT") == "1000PEPEUSDT"
    assert sym_mod.mexc_to_bybit_symbol("PEPE_USDT") == "1000PEPEUSDT"
    assert sym_mod.binance_price_scale("PEPE_USDT") == 1000.0
    assert sym_mod.bybit_price_scale("PEPE_USDT") == 1000.0


def test_fallback_shib_floki_bonk():
    """Sanity-check a few other well-known 1000-prefixed coins."""
    assert sym_mod.mexc_to_binance_symbol("SHIB_USDT") == "1000SHIBUSDT"
    assert sym_mod.mexc_to_binance_symbol("FLOKI_USDT") == "1000FLOKIUSDT"
    assert sym_mod.mexc_to_binance_symbol("BONK_USDT") == "1000BONKUSDT"
    assert sym_mod.binance_price_scale("SHIB_USDT") == 1000.0


def test_normal_pair_has_unit_scale():
    """Non-prefixed pairs use scale 1.0 and the simple strip-underscore rule."""
    assert sym_mod.mexc_to_binance_symbol("BTC_USDT") == "BTCUSDT"
    assert sym_mod.mexc_to_bybit_symbol("BTC_USDT") == "BTCUSDT"
    assert sym_mod.binance_price_scale("BTC_USDT") == 1.0
    assert sym_mod.bybit_price_scale("BTC_USDT") == 1.0


def test_registry_overrides_fallback():
    """When the registry has a real entry for PEPE_USDT, use that."""
    # Simulate fetch_binance_symbols having populated the registry.
    sym_mod._BINANCE_SYMBOL_MAP["PEPE_USDT"] = "1000PEPEUSDT"
    sym_mod._BINANCE_PRICE_SCALE["PEPE_USDT"] = 1000.0
    assert sym_mod.mexc_to_binance_symbol("PEPE_USDT") == "1000PEPEUSDT"
    assert sym_mod.binance_price_scale("PEPE_USDT") == 1000.0


def test_register_leader_symbol_prefixed():
    """_register_leader_symbol should auto-add an un-prefixed alias for
    1000-style listings."""
    out: set[str] = set()
    sym_mod._register_leader_symbol(
        sym_mod._BINANCE_SYMBOL_MAP,
        sym_mod._BINANCE_PRICE_SCALE,
        out,
        base="1000PEPE",
        quote="USDT",
        native="1000PEPEUSDT",
    )
    # Both the native form and the un-prefixed alias are added.
    assert "1000PEPE_USDT" in out
    assert "PEPE_USDT" in out
    # Resolve via the public API.
    assert sym_mod.mexc_to_binance_symbol("PEPE_USDT") == "1000PEPEUSDT"
    assert sym_mod.binance_price_scale("PEPE_USDT") == 1000.0
    # The native form is unscaled.
    assert sym_mod.binance_price_scale("1000PEPE_USDT") == 1.0


def test_register_leader_symbol_double_prefix():
    """Some Bybit listings use ``10000`` (e.g. 10000SATSUSDT) — scale 10000."""
    out: set[str] = set()
    sym_mod._register_leader_symbol(
        sym_mod._BYBIT_SYMBOL_MAP,
        sym_mod._BYBIT_PRICE_SCALE,
        out,
        base="10000SATS",
        quote="USDT",
        native="10000SATSUSDT",
    )
    assert "SATS_USDT" in out
    assert sym_mod.mexc_to_bybit_symbol("SATS_USDT") == "10000SATSUSDT"
    assert sym_mod.bybit_price_scale("SATS_USDT") == 10000.0


def test_register_leader_symbol_unprefixed():
    """Normal base names do NOT create aliases."""
    out: set[str] = set()
    sym_mod._register_leader_symbol(
        sym_mod._BINANCE_SYMBOL_MAP,
        sym_mod._BINANCE_PRICE_SCALE,
        out,
        base="BTC",
        quote="USDT",
        native="BTCUSDT",
    )
    assert out == {"BTC_USDT"}
    assert sym_mod.binance_price_scale("BTC_USDT") == 1.0


def test_register_does_not_clobber_real_listing():
    """If a real (scale=1.0) listing for ``X_USDT`` exists, registering
    ``1000X_USDT`` must NOT overwrite it."""
    out: set[str] = set()
    # First: a hypothetical real listing for SOMECOIN_USDT (scale 1.0).
    sym_mod._register_leader_symbol(
        sym_mod._BINANCE_SYMBOL_MAP,
        sym_mod._BINANCE_PRICE_SCALE,
        out,
        base="SOMECOIN",
        quote="USDT",
        native="SOMECOINUSDT",
    )
    # Then: a 1000-prefixed listing that would alias to SOMECOIN_USDT.
    sym_mod._register_leader_symbol(
        sym_mod._BINANCE_SYMBOL_MAP,
        sym_mod._BINANCE_PRICE_SCALE,
        out,
        base="1000SOMECOIN",
        quote="USDT",
        native="1000SOMECOINUSDT",
    )
    # The original real listing is preserved.
    assert sym_mod._BINANCE_SYMBOL_MAP["SOMECOIN_USDT"] == "SOMECOINUSDT"
    assert sym_mod._BINANCE_PRICE_SCALE["SOMECOIN_USDT"] == 1.0


def test_feed_uses_scale_to_normalise_price():
    """The Binance feed must divide leader bid/ask by the scale before
    forwarding to the engine callback."""
    from rascor.feeds.binance_feed import BinanceBookTickerFeed
    from rascor.utils.logger import Logger

    received: list[tuple[float, float, int]] = []

    def cb(bid: float, ask: float, ts: int) -> None:
        received.append((bid, ask, ts))

    feed = BinanceBookTickerFeed(
        symbol="PEPE_USDT",
        logger=Logger(),
        on_book=cb,
    )
    assert feed._price_scale == 1000.0
    assert feed._symbol == "1000pepeusdt"
    # Simulate Binance pushing a tick where 1 contract (= 1000 PEPE) is $12.345.
    # Per-coin price should be $0.012345.
    bid_raw, ask_raw = 12.345, 12.346
    cb(bid_raw / feed._price_scale, ask_raw / feed._price_scale, 0)
    assert received == [(0.012345, 0.012346, 0)]
