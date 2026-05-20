"""Smoke tests for strategy logic.

These tests bypass the live network feeds by manipulating the engine's
top-of-book state directly and checking the entry/exit decisions.
"""
from __future__ import annotations

import pytest

from rascor.config import Settings
from rascor.exchange.mexc_client import ContractDetail, Side
from rascor.strategy.engine import State, StrategyEngine
from rascor.utils.logger import Logger


def _make_engine(**overrides) -> StrategyEngine:
    s = Settings(
        symbol="UNI_USDT",
        volume_min_usdt=30.0,
        volume_max_usdt=30.0,
        leverage=20,
        entry_pct=0.05,
        exit_revert_ticks=1,
        max_gap_pct=2.7,
        sl_ticks=2,
        cooldown_sec=0.0,
        order_type="IOC-LIMIT",
        open_type="ISOLATED",
        paper_mode=True,
        # Tests that pre-date arm-after-convergence assume SL/TP fire
        # the moment the trigger condition holds.  Keep that behaviour by
        # default; new tests opt in explicitly.
        arm_after_convergence=False,
        fee_monitor_enabled=False,
    )
    for k, v in overrides.items():
        setattr(s, k, v)
    eng = StrategyEngine(settings=s, logger=Logger(), clients=[])
    eng.contract = ContractDetail(
        symbol="UNI_USDT",
        contract_size=1.0,
        price_unit=0.001,
        vol_unit=1.0,
        min_vol=1.0,
        max_vol=1_000_000.0,
        vol_scale=0,
        max_leverage=200,
        raw={},
    )
    return eng


@pytest.mark.asyncio
async def test_signed_gap_pct():
    eng = _make_engine()
    eng.leader.bid, eng.leader.ask = 100.0, 100.1
    eng.mexc.bid, eng.mexc.ask = 99.0, 99.1
    # mids: binance 100.05, mexc 99.05 -> gap ~ 1.01%
    assert eng.gap_pct > 0.5


@pytest.mark.asyncio
async def test_no_entry_when_gap_below_threshold():
    eng = _make_engine(entry_pct=1.0)
    eng.leader.bid, eng.leader.ask = 10.0, 10.001
    eng.mexc.bid, eng.mexc.ask = 10.0, 10.001
    await eng._maybe_enter()
    assert eng.state == State.IDLE
    assert eng.position is None


@pytest.mark.asyncio
async def test_long_entry_when_binance_higher():
    eng = _make_engine(entry_pct=0.5)
    eng.leader.bid, eng.leader.ask = 10.20, 10.21
    eng.mexc.bid, eng.mexc.ask = 10.00, 10.01
    await eng._maybe_enter()
    assert eng.state == State.IN_POSITION
    assert eng.position is not None
    assert eng.position.side == Side.OPEN_LONG
    assert eng.position.entry_price == pytest.approx(10.01)


@pytest.mark.asyncio
async def test_short_entry_when_binance_lower():
    eng = _make_engine(entry_pct=0.5)
    eng.leader.bid, eng.leader.ask = 9.80, 9.81
    eng.mexc.bid, eng.mexc.ask = 10.00, 10.01
    await eng._maybe_enter()
    assert eng.state == State.IN_POSITION
    assert eng.position is not None
    assert eng.position.side == Side.OPEN_SHORT
    assert eng.position.entry_price == pytest.approx(10.00)


@pytest.mark.asyncio
async def test_max_gap_filter_blocks_entry():
    eng = _make_engine(entry_pct=0.5, max_gap_pct=2.0)
    eng.leader.bid, eng.leader.ask = 12.0, 12.01
    eng.mexc.bid, eng.mexc.ask = 10.0, 10.01
    await eng._maybe_enter()
    assert eng.state == State.IDLE


@pytest.mark.asyncio
async def test_tp_close_on_binance_revert():
    eng = _make_engine(entry_pct=0.5, exit_revert_ticks=10, sl_ticks=10000)
    eng.leader.bid, eng.leader.ask = 10.20, 10.21
    eng.mexc.bid, eng.mexc.ask = 10.00, 10.01
    await eng._maybe_enter()
    assert eng.position is not None
    eng.position.binance_extreme = 10.30  # peak after entry
    # 1 tick = 0.001; 10 ticks = 0.01; revert = 10.30 - 10.28 = 0.02 > 0.01 -> close
    eng.leader.bid, eng.leader.ask = 10.28, 10.281
    await eng._maybe_exit()
    assert eng.state == State.COOLDOWN
    assert eng.position is None


@pytest.mark.asyncio
async def test_quantize_price_low_decimal_token():
    """Repro for MEXC code 2015 ('Price or quantity precision error') —
    happens on low-priced tokens where float arithmetic produces e.g.
    0.10851999999999998 instead of 0.10852, and MEXC rejects the order
    because the price is not an exact multiple of price_unit."""
    eng = _make_engine()
    # Override contract to mimic a low-priced token: tick = 0.000010
    eng.contract = ContractDetail(
        symbol="LOW_USDT",
        contract_size=1.0,
        price_unit=0.00001,
        vol_unit=1.0,
        min_vol=1.0,
        max_vol=1_000_000.0,
        vol_scale=0,
        max_leverage=20,
        raw={},
    )
    # Construct a price the way the engine actually does: leader.ask + N*tick.
    # Float arithmetic produces a number with junk in the 16th decimal.
    leader_ask = 0.108510
    edge = 1 * 0.00001
    raw = leader_ask + edge  # 0.10851999999999998 in float
    snapped = eng._quantize_price(raw)
    # The string form must round to the tick precision (5 decimals here).
    assert f"{snapped:.10f}".rstrip("0") in ("0.10852", "0.10852.")
    assert abs(snapped - 0.10852) < 1e-12


@pytest.mark.asyncio
async def test_quantize_price_high_decimal_token():
    """Quantize works for tokens with very small ticks (e.g. memecoins)."""
    eng = _make_engine()
    eng.contract = ContractDetail(
        symbol="DUST_USDT",
        contract_size=1.0,
        price_unit=0.0000001,  # 7 decimals
        vol_unit=1.0,
        min_vol=1.0,
        max_vol=1_000_000.0,
        vol_scale=0,
        max_leverage=20,
        raw={},
    )
    # Mid 0.00012345, +1 tick should round to 7 decimals exactly.
    snapped = eng._quantize_price(0.00012345 + 1 * 0.0000001)
    assert abs(snapped - 0.0001236) < 1e-12 or abs(snapped - 0.0001235) < 1e-12


@pytest.mark.asyncio
async def test_sl_pct_close_on_aggregate_loss():
    """sl_pct triggers when unrealized PnL ≤ -sl_pct% of position notional,
    aggregated across all accounts.  ticks-based SL is disabled here so the
    only thing that can fire is sl_pct."""
    eng = _make_engine(
        entry_pct=0.5,
        sl_ticks=10000,            # disable ticks SL
        exit_revert_ticks=10000,   # disable TP
        sl_pct=0.5,                # 0.5% drawdown -> exit
    )
    eng.leader.bid, eng.leader.ask = 10.20, 10.21
    eng.mexc.bid, eng.mexc.ask = 10.00, 10.01
    await eng._maybe_enter()
    assert eng.position is not None and eng.position.side == Side.OPEN_LONG
    # Entry was 10.01, vol=3 (notional ~ 30 USDT).  Need ≥0.5% drawdown.
    # 0.5% of 10.01 = 0.05005, so mexc.bid must drop below 10.01 - 0.05005.
    eng.mexc.bid, eng.mexc.ask = 9.95, 9.951
    eng.position.binance_extreme = 10.205  # no leader revert -> no TP
    await eng._maybe_exit()
    assert eng.state == State.COOLDOWN
    assert eng.position is None


@pytest.mark.asyncio
async def test_sl_usdt_close_on_aggregate_loss():
    """sl_usdt triggers on a fixed absolute USDT drawdown."""
    eng = _make_engine(
        entry_pct=0.5,
        sl_ticks=10000,
        exit_revert_ticks=10000,
        sl_usdt=0.10,  # close at -$0.10 cumulative
    )
    eng.leader.bid, eng.leader.ask = 10.20, 10.21
    eng.mexc.bid, eng.mexc.ask = 10.00, 10.01
    await eng._maybe_enter()
    assert eng.position is not None
    # vol=2 (30 USDT / mid≈10.005 = 2.998 -> int=2), cs=1, entry=10.01.
    # Need (10.01-bid)*2 >= 0.10 -> bid <= 9.96.  Use 9.94 for headroom.
    eng.mexc.bid, eng.mexc.ask = 9.94, 9.941
    eng.position.binance_extreme = 10.205
    await eng._maybe_exit()
    assert eng.state == State.COOLDOWN
    assert eng.position is None


@pytest.mark.asyncio
async def test_sl_close_on_adverse_mexc():
    eng = _make_engine(entry_pct=0.5, exit_revert_ticks=10000, sl_ticks=2)
    eng.leader.bid, eng.leader.ask = 10.20, 10.21
    eng.mexc.bid, eng.mexc.ask = 10.00, 10.01
    await eng._maybe_enter()
    assert eng.position is not None
    # MEXC drops: bid 10.00 -> 9.997; entry 10.01; adverse = 0.013 > 2*0.001
    eng.mexc.bid, eng.mexc.ask = 9.997, 9.998
    eng.position.binance_extreme = 10.205
    await eng._maybe_exit()
    assert eng.state == State.COOLDOWN
    assert eng.position is None


# ---- arm-after-convergence ----


@pytest.mark.asyncio
async def test_arm_gate_suppresses_sl_while_gap_wide():
    """SL-tick must NOT fire while the leader-vs-MEXC gap is still wider
    than `entry_gap * arm_gap_factor`.  This is the user-reported case:
    Binance is still ahead of MEXC, MEXC dips 1 tick, position closes
    instantly even though the arbitrage signal is still in force.
    """
    eng = _make_engine(
        entry_pct=0.5,
        exit_revert_ticks=10000,  # disable TP
        sl_ticks=2,
        arm_after_convergence=True,
        arm_gap_factor=0.5,
    )
    eng.leader.bid, eng.leader.ask = 10.20, 10.21    # 2% above MEXC
    eng.mexc.bid, eng.mexc.ask = 10.00, 10.01
    await eng._maybe_enter()
    assert eng.position is not None
    assert eng.position.armed is False
    assert eng.position.entry_gap_pct > 1.0  # ~2%
    # MEXC adverse move that WOULD trigger SL if armed.
    eng.mexc.bid, eng.mexc.ask = 9.997, 9.998
    # But leader is still way above (gap still wide → unarmed).
    eng.leader.bid, eng.leader.ask = 10.20, 10.21
    eng.position.binance_extreme = 10.205
    await eng._maybe_exit()
    assert eng.state == State.IN_POSITION  # held
    assert eng.position is not None
    assert eng.position.armed is False


@pytest.mark.asyncio
async def test_arm_gate_allows_sl_after_convergence():
    """Once gap halves from entry, the position arms and SL-tick fires
    normally on subsequent adverse moves."""
    eng = _make_engine(
        entry_pct=0.5,
        exit_revert_ticks=10000,
        sl_ticks=2,
        arm_after_convergence=True,
        arm_gap_factor=0.5,
    )
    eng.leader.bid, eng.leader.ask = 10.20, 10.21
    eng.mexc.bid, eng.mexc.ask = 10.00, 10.01
    await eng._maybe_enter()
    assert eng.position is not None
    # MEXC catches up almost fully — gap shrinks from ~2% to ~0.5%.
    eng.mexc.bid, eng.mexc.ask = 10.149, 10.15
    eng.leader.bid, eng.leader.ask = 10.20, 10.21
    eng.position.binance_extreme = 10.21
    await eng._maybe_exit()  # arms the position; no exit yet
    assert eng.state == State.IN_POSITION
    assert eng.position is not None and eng.position.armed is True
    # NOW MEXC reverses adversely 2 ticks → SL fires.
    eng.mexc.bid, eng.mexc.ask = 10.007, 10.008  # vs entry 10.01, drop > 2t
    await eng._maybe_exit()
    assert eng.state == State.COOLDOWN
    assert eng.position is None


@pytest.mark.asyncio
async def test_arm_gate_does_not_block_sl_pct():
    """Emergency stops (sl_pct, sl_usdt, max-loss) must always work,
    even on an unarmed position — they are catastrophic-loss safeties."""
    eng = _make_engine(
        entry_pct=0.5,
        exit_revert_ticks=10000,
        sl_ticks=10000,
        sl_pct=0.5,
        arm_after_convergence=True,
        arm_gap_factor=0.5,
    )
    eng.leader.bid, eng.leader.ask = 10.20, 10.21
    eng.mexc.bid, eng.mexc.ask = 10.00, 10.01
    await eng._maybe_enter()
    assert eng.position is not None and eng.position.armed is False
    # MEXC craters AND leader stays high — still unarmed but loss is huge.
    eng.mexc.bid, eng.mexc.ask = 9.90, 9.91
    eng.leader.bid, eng.leader.ask = 10.20, 10.21
    eng.position.binance_extreme = 10.21
    await eng._maybe_exit()
    assert eng.state == State.COOLDOWN
    assert eng.position is None
