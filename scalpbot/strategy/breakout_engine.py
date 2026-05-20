"""Pre-breakout acceleration scalping engine — catches the moment before 5m high breakout."""
from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from scalpbot.config.settings import Settings
from scalpbot.exchange.binance_client import BinanceClient, ContractDetail
from scalpbot.exchange.execution import ExecutionEngine, ExecutionResult
from scalpbot.exchange.paper_engine import PaperEngine
from scalpbot.feeds.binance_bookticker import BinanceBookTickerFeed
from scalpbot.feeds.binance_depth import DepthFeed
from scalpbot.feeds.binance_kline import BinanceKlineFeed, Kline
from scalpbot.feeds.binance_trades import BinanceAggTradeFeed, AggTrade
from scalpbot.feeds.rest_fallback import RestTradeKlineFallback
from scalpbot.orderbook.reconstructor import OrderbookMetrics, OrderbookReconstructor
from scalpbot.orderbook.sync import DepthEvent, SyncState
from scalpbot.orderflow.delta import DeltaEngine, DeltaMetrics
from scalpbot.orderflow.liquidity import LiquidityAnalyzer, LiquidityMetrics
from scalpbot.strategy.pre_breakout import PreBreakoutDetector, PreBreakoutPhase, PreBreakoutSignal
from scalpbot.strategy.quality_tracker import EntryQualityTracker
from scalpbot.strategy.regime import RegimeDetector, RegimeMetrics
from scalpbot.strategy.risk_manager import RiskManager, RiskState
from scalpbot.strategy.scoring import ScoreContext, ScoreResult, ScoringEngine
from scalpbot.strategy.tape_speed import TapeMetrics, TapeSpeedAnalyzer
from scalpbot.strategy.adaptive_confidence import AdaptiveConfidenceModel
from scalpbot.strategy.setup_quality_predictor import SetupQualityPredictor, SetupQuality
from scalpbot.strategy.false_breakout_suppression import FalseBreakoutSuppression, SuppressionState
from scalpbot.strategy.pattern_memory import PatternMemory, PatternMemorySnapshot
from scalpbot.strategy.pressure_evolution import PressureEvolutionAnalyzer, PressureEvolution
from scalpbot.strategy.live_behavioral_scoring import LiveBehavioralScorer, EvolutionScore
from scalpbot.utils.logger import Logger


class State(StrEnum):
    IDLE = "idle"
    WATCHING = "watching"
    ENTERING = "entering"
    IN_POSITION = "in_position"
    COOLDOWN = "cooldown"


@dataclass
class EngineStatus:
    state: str = "idle"
    connected: bool = False
    fresh: bool = False
    symbol: str = ""
    bid: float = 0.0
    ask: float = 0.0
    mid: float = 0.0
    candle_high: float = 0.0
    tape: TapeMetrics = field(default_factory=TapeMetrics)
    orderbook: OrderbookMetrics = field(default_factory=OrderbookMetrics)
    risk: RiskState = field(default_factory=RiskState)
    contract_loaded: bool = False
    trades_count: int = 0
    wins: int = 0
    losses: int = 0
    winrate: float = 0.0
    realized_pnl: float = 0.0
    last_trade_pnl: float = 0.0
    balance_available: float = 0.0
    balance_equity: float = 0.0
    balance_error: str = ""
    position_side: str = ""
    position_entry: float = 0.0
    position_qty: float = 0.0
    position_pnl: float = 0.0
    position_highest: float = 0.0
    ping_ms: float = 0.0
    ping_error: str = ""
    paper_mode: bool = True
    debug_mode: bool = False
    cooldown_left: float = 0.0
    why_no_entry: str = ""
    # Pre-breakout
    pre_breakout: PreBreakoutSignal = field(default_factory=PreBreakoutSignal)
    # Scoring
    score_total: float = 0.0
    score_side: str = "neutral"
    score_passed: bool = False
    score_details: str = ""
    score_long: float = 0.0
    score_short: float = 0.0
    score_threshold: float = 20.0
    # Delta
    delta_cumulative: float = 0.0
    delta_60s: float = 0.0
    delta_15s: float = 0.0
    delta_velocity: float = 0.0
    buy_pressure_15s: float = 0.0
    delta_ratio_15s: float = 0.0
    burst_detected: bool = False
    # Orderbook
    imbalance_10: float = 0.0
    weighted_imb: float = 0.0
    bid_vol_10: float = 0.0
    ask_vol_10: float = 0.0
    # Tape
    tps: float = 0.0
    vps: float = 0.0
    buy_ratio: float = 0.5
    tps_multiplier: float = 1.0
    # Microstructure
    sweep: bool = False
    absorption: bool = False
    spoof: bool = False
    tape_burst: bool = False
    grab: bool = False
    bid_exhaust: bool = False
    ask_exhaust: bool = False
    # Regime
    regime: str = "neutral"
    regime_desc: str = ""
    depth_latency_ms: float = 0.0
    bbo_age_ms: float = 0.0
    depth_sync_state: str = "unsynced"
    depth_expected_u: int = 0
    depth_gaps: int = 0
    depth_resyncs: int = 0
    depth_events_applied: int = 0
    # Quality tracking
    quality_records: int = 0
    quality_entries: int = 0
    quality_skips: int = 0
    quality_entry_score_mean: float = 0.0
    quality_skip_score_mean: float = 0.0
    # Pre-breakout confidence
    confidence_pct: float = 0.0
    accel_strength: float = 0.0
    gates_passed: int = 0
    score_delta_1s: float = 0.0
    score_delta_5s: float = 0.0
    score_acceleration: float = 0.0
    absorbed_breakout: bool = False
    # Pressure metrics
    pressure_persistence: float = 0.0
    breakout_confidence: float = 0.0
    attacks_on_high: int = 0
    high_updates_count: int = 0
    time_near_high_pct: float = 0.0
    reclaim_speed: float = 0.0
    reclaim_count: int = 0
    grind_consistency: float = 0.0
    absorption_score: float = 0.0
    weak_pullback_score: float = 0.0
    uptick_ratio: float = 0.0
    candidate_state: str = ""
    score_velocity: float = 0.0
    # Adaptive intelligence
    adaptive_confidence: float = 0.0
    quality_prediction: SetupQuality = field(default_factory=lambda: SetupQuality(
        breakout_quality_score=0.0, expected_followthrough=0.0,
        fake_breakout_risk=0.0, continuation_probability=0.0,
        expected_retrace_depth=0.0, historical_similarity=0.0,
        trap_similarity=0.0, confidence_velocity_quality=0.0,
        buildup_maturity=0.0, score_components={},
    ))
    suppression: SuppressionState | None = None
    evolution: PressureEvolution = field(default_factory=lambda: PressureEvolution(
        trend="neutral", trend_strength=0.0, pressure_acceleration=0.0,
        reclaim_acceleration=0.0, pressure_decay_rate=0.0,
        buildup_efficiency=0.0, attack_efficiency=0.0,
        exhaustion_risk=0.0, hidden_continuation_score=0.0,
        evolution_quality=0.0,
    ))
    live_evolution_score: float = 0.0
    live_improving: bool = False
    pattern_memory_count: int = 0
    top_archetype: str = ""
    prediction_accuracy: float = 0.0
    trait_top1: str = ""
    trait_top1_sim: float = 0.0
    trait_top2: str = ""
    trait_top2_sim: float = 0.0
    trait_top3: str = ""
    trait_top3_sim: float = 0.0


class BreakoutEngine:
    """Pre-breakout acceleration scalping engine.

    Entry only fires during specific market phases:
    accumulation → compression → acceleration → pre-breakout

    Gating conditions (all must be true):
    1. Near 5m high (≤0.15%)
    2. Compression (tight range, narrow spread)
    3. TPS acceleration (≥1.8x baseline)
    4. Aggressive buy flow (positive delta, buy ratio > 0.55)
    5. Ask liquidity pulling (bid volume > ask volume)
    6. No false breakout pattern
    """

    def __init__(
        self,
        settings: Settings,
        logger: Logger,
        client: BinanceClient | None = None,
    ) -> None:
        self.settings = settings
        self.logger = logger
        self._client = client

        # === Core engines ===
        self._delta = DeltaEngine()
        self._tape = TapeSpeedAnalyzer()
        self._book_rec = OrderbookReconstructor(symbol=settings.symbol)
        self._liq = LiquidityAnalyzer()
        self._regime = RegimeDetector()
        self._pre_breakout = PreBreakoutDetector(
            candle_maturity_sec=settings.candle_maturity_sec,
        )
        self._scoring = ScoringEngine(threshold=settings.long_score_threshold)
        self._quality = EntryQualityTracker()

        # === Behavioral intelligence modules ===
        from scalpbot.strategy.sequence_recorder import SequenceRecorder
        from scalpbot.strategy.replay_engine import ReplayEngine
        from scalpbot.strategy.snapshot_exporter import SnapshotExporter
        from scalpbot.strategy.false_breakout_fingerprinter import FalseBreakoutFingerprinter
        from scalpbot.strategy.setup_clusterer import SetupClusterer
        from scalpbot.strategy.behavioral_store import BehavioralStore
        from scalpbot.strategy.historical_similarity import HistoricalSimilarityEngine
        from scalpbot.strategy.historical_similarity import BehavioralSequenceRecord
        self._seq_recorder = SequenceRecorder()
        self._replay = ReplayEngine()
        self._snapshots = SnapshotExporter()
        self._fingerprinter = FalseBreakoutFingerprinter()
        self._clusterer = SetupClusterer()
        self._behavioral_store = BehavioralStore()
        # === Adaptive intelligence modules ===
        self._adaptive_confidence = AdaptiveConfidenceModel()
        self._quality_predictor = SetupQualityPredictor()
        self._similarity_engine = HistoricalSimilarityEngine()
        self._suppression = FalseBreakoutSuppression(fingerprinter=self._fingerprinter)
        self._pattern_memory = PatternMemory()
        self._pressure_evolution = PressureEvolutionAnalyzer()
        self._live_scorer = LiveBehavioralScorer()
        # Share symbol across all modules
        for mod in (self._seq_recorder, self._replay, self._snapshots, self._fingerprinter):
            mod.set_symbol(settings.symbol)
        self._similarity_throttle: float = 0.0

        # === Execution ===
        self._paper = PaperEngine(
            slippage_ticks=settings.slippage_ticks,
            entry_latency_ms=settings.entry_latency_ms,
            exit_latency_ms=settings.exit_latency_ms,
            miss_fill_pct=settings.miss_fill_pct,
            liquidity_impact=settings.liquidity_impact,
        )
        self._execution = ExecutionEngine(
            client=client,
            paper=self._paper,
            paper_mode=settings.paper_mode,
            slippage_ticks=settings.slippage_ticks,
            entry_latency_ms=settings.entry_latency_ms,
            exit_latency_ms=settings.exit_latency_ms,
        )

        # === Risk ===
        self._risk = RiskManager(
            max_loss_usdt=settings.max_loss_usdt,
            max_trades=settings.max_trades,
            cooldown_sec=settings.cooldown_sec,
            sl_ticks=settings.stop_loss_ticks,
            trailing_retrace_ticks=settings.trailing_retrace_ticks,
            break_even_enabled=settings.break_even_enabled,
            break_even_trigger_ticks=settings.break_even_trigger_ticks,
            sl_spread_mult=settings.sl_spread_mult,
            trail_spread_mult=settings.trail_spread_mult,
        )

        self.state = State.IDLE
        self._contract: ContractDetail | None = None
        self._stop = asyncio.Event()
        self._status_cb: Callable[[EngineStatus], None] | None = None
        self._busy = asyncio.Lock()
        self._tp_lock = asyncio.Lock()

        # === Feeds ===
        ws_base = settings.futures_ws_url
        self._book_feed = BinanceBookTickerFeed(
            symbol=settings.symbol, logger=logger, on_book=self._on_book,
            proxy_url=settings.proxy_url, base_url=ws_base,
        )
        self._trade_feed = BinanceAggTradeFeed(
            symbol=settings.symbol, logger=logger, on_trade=self._on_trade,
            proxy_url=settings.proxy_url, base_url=ws_base,
        )
        self._kline_feed = BinanceKlineFeed(
            symbol=settings.symbol, logger=logger, on_kline=self._on_kline,
            proxy_url=settings.proxy_url, base_url=ws_base,
        )
        self._depth_feed = DepthFeed(
            symbol=settings.symbol, logger=logger,
            on_depth=self._on_depth,
            on_snapshot=self._on_depth_snapshot,
            proxy_url=settings.proxy_url, base_url=ws_base,
        )
        self._rest_fallback: RestTradeKlineFallback | None = None

        # === Internal state ===
        self._bid: float = 0.0
        self._ask: float = 0.0
        self._last_price: float = 0.0
        self._trades_count: int = 0
        self._wins: int = 0
        self._losses: int = 0
        self._realized_pnl: float = 0.0
        self._last_trade_pnl: float = 0.0
        self._cooldown_until: float = 0.0
        self._last_eval: float = 0.0
        self._balance_task: asyncio.Task | None = None
        self._ping_task: asyncio.Task | None = None
        self._ping_ms: float = 0.0
        self._ping_error: str = ""
        self._balance_available: float = 0.0
        self._balance_equity: float = 0.0
        self._balance_error: str = ""
        self._last_diag_log: float = 0.0
        self._last_diag_reason: str = ""
        self._last_quality_log: float = 0.0
        self._sound_cb: Callable[[str], None] | None = None
        self._entry_price: float = 0.0
        self._entry_qty: float = 0.0
        self._entry_side: str = ""
        self._highest_price: float = 0.0
        self._lowest_price: float = 0.0
        self._breakeven_moved: bool = False
        self._tp1_filled: bool = False
        self._tp2_filled: bool = False

        # Pipeline counters
        self._book_count: int = 0
        self._trade_count: int = 0
        self._kline_count: int = 0
        self._depth_count: int = 0
        self._status_count: int = 0
        self._loop_count: int = 0
        self._last_debug_log: float = 0.0

        # Adaptive intelligence state
        self._last_adaptive_features: dict[str, float] = {}
        self._last_adaptive_conf_before: float = 0.0
        self._last_quality: SetupQuality = SetupQuality(
            breakout_quality_score=0.0, expected_followthrough=0.0,
            fake_breakout_risk=0.0, continuation_probability=0.0,
            expected_retrace_depth=0.0, historical_similarity=0.0,
            trap_similarity=0.0, confidence_velocity_quality=0.0,
            buildup_maturity=0.0, score_components={},
        )
        self._last_suppression: SuppressionState | None = None

        # Regime auto-reset on new candle
        self._candle_high: float = 0.0
        self._candle_low: float = 0.0
        self._candle_open: float = 0.0

    # ---- public lifecycle ----

    def set_status_callback(self, cb: Callable[[EngineStatus], None] | None) -> None:
        self._status_cb = cb

    def set_sound_callback(self, cb: Callable[[str], None] | None) -> None:
        self._sound_cb = cb

    async def start(self) -> None:
        sym = self.settings.symbol
        self.logger.log(f"=== scalpbot: pre-breakout acceleration engine on {sym} ===")
        if self.settings.paper_mode:
            self.logger.log("*** PAPER MODE — no real orders will be sent ***")
        else:
            self.logger.log("*** LIVE TRADING — orders will be sent to Binance ***")

        self.logger.log(
            f"params: volume={self.settings.volume_usdt} USDT "
            f"lev={self.settings.leverage}x "
            f"sl_ticks={self.settings.stop_loss_ticks} "
            f"trailing={self.settings.trailing_retrace_ticks}t "
            f"cooldown={self.settings.cooldown_sec}s "
            f"score_thresh={self.settings.long_score_threshold} "
            f"paper={self.settings.paper_mode}"
        )

        if self._client:
            try:
                self._contract = await self._client.contract_detail(sym)
                self.logger.log(
                    f"OK contract: tick={self._contract.tick_size} "
                    f"step={self._contract.step_size} "
                    f"maxLev={self._contract.max_leverage}"
                )
                self._liq._tick_size = self._contract.tick_size
                try:
                    await self._client.set_leverage(sym, self.settings.leverage)
                    self.logger.log(f"OK leverage set to {self.settings.leverage}x")
                except Exception as e:
                    self.logger.log(f"WARN set_leverage: {e}")
                try:
                    await self._client.set_margin_type(sym, "ISOLATED")
                    self.logger.log("OK margin type ISOLATED")
                except Exception as e:
                    self.logger.log(f"WARN margin type: {e}")
                try:
                    await self._execution.refresh_position(sym)
                except Exception:
                    pass
            except Exception as e:
                self.logger.log(f"ERR contract_detail: {e}")
        else:
            self.logger.log("info: no API keys — paper mode only")

        self._stop.clear()
        self._book_feed.start()
        self._trade_feed.start()
        self._kline_feed.start()
        self._depth_feed.start()
        self.logger.log("feeds: bookTicker + aggTrade + kline_5m + depth@100ms")

        self._rest_fallback = RestTradeKlineFallback(
            symbol=sym, logger=self.logger,
            on_trade=self._on_trade, on_kline=self._on_kline,
        )
        self._rest_fallback.start(delay=5.0)

        if self._client:
            self._balance_task = asyncio.create_task(self._balance_loop(), name="balance_loop")
            self._ping_task = asyncio.create_task(self._ping_loop(), name="ping_loop")
        self.state = State.WATCHING

    async def stop(self) -> None:
        self._stop.set()
        await self._book_feed.stop()
        await self._trade_feed.stop()
        await self._kline_feed.stop()
        await self._depth_feed.stop()
        await self._depth_feed.close()
        if self._rest_fallback:
            await self._rest_fallback.stop()
        for t in (self._balance_task, self._ping_task):
            if t:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t
        self._balance_task = None
        self._ping_task = None
        if self._client:
            try:
                await self._client.cancel_all_orders(self.settings.symbol)
            except Exception:
                pass
        if self._status_cb is not None:
            with contextlib.suppress(Exception):
                self._status_cb(self._snapshot_status())
        self.logger.log(
            f"=== scalpbot: stopped (trades={self._trades_count}, "
            f"PnL={self._realized_pnl:+.4f} USDT) ==="
        )

    # ---- feed callbacks ----

    def _on_book(self, bid: float, ask: float, ts: int) -> None:
        self._bid = bid
        self._ask = ask
        mid = (bid + ask) / 2.0
        self._last_price = mid
        self._book_rec.on_book_ticker(bid, ask)
        self._regime.on_price(mid)
        self._regime.on_spread((ask - bid) / max(bid, 1e-12) * 10000)
        self._execution.update_mark(mid)
        self._book_count += 1
        self._maybe_evaluate()

    def _on_trade(self, trade: AggTrade) -> None:
        old = self._trade_count
        self._tape.on_trade(trade)
        self._delta.on_trade(trade.price, trade.quantity, trade.is_buyer_maker)
        self._regime.on_delta_ratio(self._delta.delta_ratio)
        self._trade_count += 1
        if old == 0 and self._trade_count > 0:
            self.logger.log(f">>> FIRST TRADE: p={trade.price} q={trade.quantity} id={trade.trade_id}")
        self._maybe_evaluate()

    def _on_kline(self, kline: Kline) -> None:
        old = self._kline_count
        self._candle_high = max(self._candle_high, kline.high)
        self._candle_low = kline.low
        self._candle_open = kline.open
        self._pre_breakout.on_kline(high=kline.high, low=kline.low, open_px=kline.open, close=kline.close)
        self._kline_count += 1
        if old == 0 and self._kline_count > 0:
            self.logger.log(f">>>> FIRST KLINE: h={kline.high} l={kline.low} c={kline.close}")
        self._evaluate()

    def _on_depth(self, ev: DepthEvent) -> None:
        try:
            raw_bids = [(l.price, l.size) for l in ev.bids]
            raw_asks = [(l.price, l.size) for l in ev.asks]
            self._book_rec.apply_diff(raw_bids, raw_asks, update_id=ev.last_id, latency_ms=ev.latency_ms)
            self._liq.update(raw_bids, raw_asks)
            self._book_rec.set_sync_state("synced")
            self._depth_count += 1
            self._maybe_evaluate()
        except Exception as e:
            self.logger.log(f"_on_depth error: {e!r}")

    def _on_depth_snapshot(self, ev: DepthEvent) -> None:
        try:
            raw_bids = [(l.price, l.size) for l in ev.bids]
            raw_asks = [(l.price, l.size) for l in ev.asks]
            self._book_rec.apply_snapshot(raw_bids, raw_asks, update_id=ev.last_id)
            self._book_rec.set_sync_state("synced")
            self._liq.update(raw_bids, raw_asks)
            self._depth_count += 1
        except Exception as e:
            self.logger.log(f"_on_depth_snapshot error: {e!r}")

    def _maybe_evaluate(self) -> None:
        now = time.monotonic()
        if now - self._last_eval >= 0.025:
            self._last_eval = now
            self._evaluate()

    # ---- core evaluation ----

    def _evaluate(self) -> None:
        """Core evaluation — runs inline from data callbacks."""
        now = time.monotonic()
        self._loop_count += 1

        # Collect metrics
        tape = self._tape.compute()
        obm = self._book_rec.metrics
        dm = self._delta.metrics
        lqm = self._liq.metrics

        # Regime evaluation
        self._regime.on_volume(tape.volume_per_second)
        regime = self._regime.evaluate(
            delta_ratio_15s=dm.delta_ratio_15s,
            tape_tps=tape.trades_per_second,
            tape_baseline_tps=tape.baseline_tps,
            tape_burst=tape.burst_detected,
            spread_bps=obm.spread_bps,
            buy_pressure=dm.buy_pressure_15s,
        )

        # Pre-breakout detection (this gates all entries)
        pb_signal = self._pre_breakout.evaluate(
            price=self._last_price,
            tape=tape,
            delta=dm,
            obm=obm,
            liq=lqm,
            regime=regime.regime,
        )

        # Override regime to breakout_prep when active pre-breakout structure
        if pb_signal.allow_entry:
            regime.regime = "breakout_prep"
            regime.description = "Pre-breakout ready — all gates passed"
        elif pb_signal.phase == "pre_breakout":
            regime.regime = "breakout_prep"
            regime.description = "Breakout structure — waiting for final confirmation"

        # Scoring
        ctx = ScoreContext(
            pre_breakout=pb_signal,
            delta=dm,
            orderbook=obm,
            liquidity=lqm,
            tape_tps=tape.trades_per_second,
            tape_baseline_tps=tape.baseline_tps,
            tape_vps=tape.volume_per_second,
            tape_buy_ratio=tape.buy_ratio,
            tape_accel_1s_vs_5s=tape.accel_1s_vs_5s,
            regime=regime.regime,
            mid=obm.mid,
        )
        score = self._scoring.evaluate(ctx)

        # Feed score back to detector for velocity tracking
        self._pre_breakout.update_score(score.total)

        # Handle failed breakout signal (false breakout while in PRE_BREAKOUT phase)
        # Skip cooldown when spoof-only on a strong buy signal — likely a real breakout
        strong_buy = pb_signal.buy_ratio >= 0.65 and pb_signal.tps_multiplier > 1.0
        if pb_signal.false_breakout and pb_signal.phase == PreBreakoutPhase.PRE_BREAKOUT:
            if pb_signal.spoof_detected and strong_buy:
                pass  # Don't trigger cooldown for spoof with strong buy signal
            else:
                self._pre_breakout.on_failed_breakout()
                # Create false breakout profile if fingerprinter is monitoring
                if self._fingerprinter.is_monitoring:
                    # Capture before/after metrics
                    self._fingerprinter.create_profile(
                        price_before=self._last_price,
                        price_after=self._last_price - (dm.delta_15s * 0.001),
                        confidence_before=pb_signal.breakout_confidence,
                        pressure_before=pb_signal.pressure_persistence,
                        attacks=pb_signal.attacks_on_high,
                        reclaim_speed=pb_signal.reclaim_speed,
                        grind_consistency=pb_signal.grind_consistency,
                        absorption=pb_signal.absorption_score,
                        score_velocity=pb_signal.score_velocity_1s,
                        delta_before=pb_signal.buy_delta_15s,
                        delta_after=dm.delta_15s,
                        tps_before=tape.trades_per_second,
                        tps_after=tape.trades_per_second * 0.5,
                        imbalance_before=obm.imbalance_10,
                        imbalance_after=obm.imbalance_10 * -0.5,
                        bid_vol_before=obm.bid_vol_10,
                        bid_vol_after=obm.bid_vol_10 * 0.6,
                        reclaim_attempted=False,
                        reclaim_succeeded=False,
                    )

        # Record every evaluation for quality tracking
        self._quality.record(
            score=score.total,
            breakdown=score.long_breakdown,
            phase=pb_signal.phase,
            near_high_5m=pb_signal.near_high_5m,
            compression_detected=pb_signal.compression_detected,
            tps_accelerating=pb_signal.tps_accelerating,
            aggressive_buy_flow=pb_signal.aggressive_buy_flow,
            ask_liquidity_pulling=pb_signal.ask_liquidity_pulling,
            false_breakout=pb_signal.false_breakout,
            allow_entry=pb_signal.allow_entry,
            score_passed=score.passed,
            reject_reason=pb_signal.reject_reason,
            regime=regime.regime,
            distance_to_high_pct=pb_signal.distance_to_high_pct,
            tps_multiplier=pb_signal.tps_multiplier,
            range_pct=pb_signal.range_pct,
            buy_delta_15s=pb_signal.buy_delta_15s,
            buy_ratio=pb_signal.buy_ratio,
            # Pressure metrics
            pressure_persistence=pb_signal.pressure_persistence,
            breakout_confidence=pb_signal.breakout_confidence,
            attacks_on_high=pb_signal.attacks_on_high,
            reclaim_speed=pb_signal.reclaim_speed,
            reclaim_count=pb_signal.reclaim_count,
            grind_consistency=pb_signal.grind_consistency,
            absorption_score=pb_signal.absorption_score,
            weak_pullback_score=pb_signal.weak_pullback_score,
            uptick_ratio=pb_signal.uptick_ratio,
            candidate_state=pb_signal.candidate_state,
            score_velocity=pb_signal.score_velocity_1s,
        )

        # === Behavioral intelligence recording ===
        price = self._last_price
        # Sequence recorder
        self._seq_recorder.record_frame(
            price=price,
            confidence=pb_signal.breakout_confidence,
            pressure=pb_signal.pressure_persistence,
            candidate_state=pb_signal.candidate_state,
            attacks_on_high=pb_signal.attacks_on_high,
            reclaim_speed=pb_signal.reclaim_speed,
            reclaim_count=pb_signal.reclaim_count,
            grind_consistency=pb_signal.grind_consistency,
            absorption_score=pb_signal.absorption_score,
            weak_pullback_score=pb_signal.weak_pullback_score,
            score_velocity=pb_signal.score_velocity_1s,
            delta_15s=pb_signal.buy_delta_15s,
            tps=tape.trades_per_second,
            tps_multiplier=pb_signal.tps_multiplier,
            buy_ratio=pb_signal.buy_ratio,
            spread_bps=obm.spread_bps,
            imbalance_10=obm.imbalance_10,
            distance_to_high_pct=pb_signal.distance_to_high_pct,
            allow_entry=pb_signal.allow_entry,
            false_breakout=pb_signal.false_breakout,
            in_position=self.state == State.IN_POSITION,
        )

        # Replay frame recording
        if self._replay.is_recording:
            self._replay.record_frame(
                price=price,
                bid=self._bid, ask=self._ask,
                spread_bps=obm.spread_bps,
                pressure=pb_signal.pressure_persistence,
                confidence=pb_signal.breakout_confidence,
                score_velocity=pb_signal.score_velocity_1s,
                score_acceleration=pb_signal.score_acceleration,
                candidate_state=pb_signal.candidate_state,
                tps=tape.trades_per_second,
                tps_multiplier=pb_signal.tps_multiplier,
                vps=tape.volume_per_second,
                buy_ratio=pb_signal.buy_ratio,
                burst_detected=tape.burst_detected,
                delta_15s=pb_signal.buy_delta_15s,
                delta_velocity=pb_signal.delta_velocity,
                buy_pressure=dm.buy_pressure_15s,
                imbalance_10=obm.imbalance_10,
                weighted_imb=obm.weighted_imb,
                bid_vol=obm.bid_vol_10, ask_vol=obm.ask_vol_10,
                stacked_bids=obm.stacked_bids,
                attacks=pb_signal.attacks_on_high,
                reclaim_speed=pb_signal.reclaim_speed,
                reclaim_count=pb_signal.reclaim_count,
                grind_consistency=pb_signal.grind_consistency,
                absorption_score=pb_signal.absorption_score,
                weak_pullback_score=pb_signal.weak_pullback_score,
                uptick_ratio=pb_signal.uptick_ratio,
                distance_to_high_pct=pb_signal.distance_to_high_pct,
                high_5m=pb_signal.high_5m,
                sweep=lqm.sweep_detected, absorption=lqm.absorption_detected,
                spoof=lqm.spoof_detected,
                regime=regime.regime,
                allow_entry=pb_signal.allow_entry,
                entry_side=pb_signal.entry_side,
                reject_reason=pb_signal.reject_reason,
            )

        # False breakout fingerprinter
        if self._fingerprinter.is_monitoring:
            self._fingerprinter.record_frame(
                pressure=pb_signal.pressure_persistence,
                confidence=pb_signal.breakout_confidence,
                score_velocity=pb_signal.score_velocity_1s,
                delta_15s=pb_signal.buy_delta_15s,
                buy_ratio=pb_signal.buy_ratio,
            )

        # Snapshot capture
        self._snapshots.maybe_capture(
            candidate_state=pb_signal.candidate_state,
            confidence=pb_signal.breakout_confidence,
            pressure=pb_signal.pressure_persistence,
            price=price,
            high_5m=pb_signal.high_5m,
            dist_pct=pb_signal.distance_to_high_pct,
            attacks=pb_signal.attacks_on_high,
            reclaim_speed=pb_signal.reclaim_speed,
            reclaim_count=pb_signal.reclaim_count,
            grind=pb_signal.grind_consistency,
            pullback_depth=pb_signal.weak_pullback_score,
            weak_pullback=pb_signal.weak_pullback_score,
            absorption=pb_signal.absorption_score,
            absorption_dur=0.0,
            seller_fails=0,
            uptick_ratio=pb_signal.uptick_ratio,
            tps=tape.trades_per_second,
            tps_mult=pb_signal.tps_multiplier,
            vps=tape.volume_per_second,
            buy_ratio=pb_signal.buy_ratio,
            delta_15s=pb_signal.buy_delta_15s,
            delta_60s=dm.delta_60s,
            delta_vel=pb_signal.delta_velocity,
            buy_pressure=dm.buy_pressure_15s,
            spread=obm.spread_bps, imbalance=obm.imbalance_10,
            wimb=obm.weighted_imb, bid_vol=obm.bid_vol_10,
            ask_vol=obm.ask_vol_10, stacked=obm.stacked_bids,
            regime=regime.regime,
            sweep=lqm.sweep_detected, abs_detected=lqm.absorption_detected,
            spoof=lqm.spoof_detected,
            score_vel=pb_signal.score_velocity_1s,
            score_accel=pb_signal.score_acceleration,
        )

        # ========== ADAPTIVE INTELLIGENCE PIPELINE ==========

        # 1. Pressure evolution analysis
        self._pressure_evolution.update(
            pressure=pb_signal.pressure_persistence,
            reclaim_speed=pb_signal.reclaim_speed,
            attacks=pb_signal.attacks_on_high,
            confidence=pb_signal.breakout_confidence,
        )
        evolution = self._pressure_evolution.analyze()

        # 2. Live behavioral scoring (smooth, no hard resets)
        live_score = self._live_scorer.update(
            confidence=pb_signal.breakout_confidence,
            pressure=pb_signal.pressure_persistence,
            reclaim_speed=pb_signal.reclaim_speed,
            attacks=pb_signal.attacks_on_high,
            absorption=pb_signal.absorption_score,
            uptick_ratio=pb_signal.uptick_ratio,
            velocity=pb_signal.score_velocity_1s,
            setup_duration=self._pre_breakout.state.setup_duration if hasattr(self._pre_breakout.state, 'setup_duration') else 0,
        )

        # 3. Adaptive confidence (learned feature weights)
        adaptive_conf = self._adaptive_confidence.compute_from_pb_signal(pb_signal)

        # 4. Historical similarity matching (throttled to every 10 frames)
        similarity_results: list[Any] = []
        if self._loop_count % 10 == 0:
            similarity_results = self._similarity_engine.find_similar_from_pb_signal(
                pb_signal, symbol=self.settings.symbol, top_n=3,
            )
        hist_match = similarity_results[0].similarity if similarity_results else 0.0
        hist_was_successful = similarity_results[0].was_successful if similarity_results else False

        # 5. Setup quality prediction
        quality = self._quality_predictor.predict(
            pb_signal=pb_signal,
            adaptive_confidence=adaptive_conf,
            confidence_curve=None,
            pressure_curve=None,
            historical_match=hist_match,
            trap_risk=0.0,
            setup_duration=0,
            event_count=pb_signal.attacks_on_high,
        )

        # 6. False breakout suppression
        fingerprinter_risk = 0.0
        if hasattr(self._fingerprinter, 'current_risk'):
            with contextlib.suppress(Exception):
                fingerprinter_risk = self._fingerprinter.current_risk
        suppression = self._suppression.evaluate(
            pb_signal=pb_signal,
            confidence=adaptive_conf,
            historical_trap_similarity=quality.trap_similarity,
            fingerprinter_risk=fingerprinter_risk,
            setup_duration=0,
        )
        adjusted_confidence = self._suppression.adjusted_confidence(adaptive_conf)

        # 7. Log adaptive state periodically
        if self._loop_count % 15 == 0:
            conf_change = adjusted_confidence - adaptive_conf
            if conf_change < 0:
                conf_note = f"suppressed by {abs(conf_change):.0f}pts (trap={suppression.trap_confidence:.0f}%)"
            else:
                conf_note = f"no suppression applied"
            self.logger.log(
                f"[ADAPTIVE] raw_conf={adaptive_conf:.0f} → adjusted={adjusted_confidence:.0f} "
                f"({conf_note}) "
                f"quality={quality.breakout_quality_score:.0f} "
                f"fake_risk={quality.fake_breakout_risk:.0f}% "
                f"trend={evolution.trend} "
                f"live={live_score.overall:.0f} "
                f"hist_sim={hist_match:.2f}"
            )
            if similarity_results:
                sim_parts = []
                for r in similarity_results[:3]:
                    outcome = "WIN" if r.was_successful else "LOSS"
                    sim_parts.append(f"{r.symbol} sim={r.similarity:.2f} (hist={outcome})")
                self.logger.log(f"[SIMILARITY] {' | '.join(sim_parts)}")

        # Store state for later outcome recording
        self._last_adaptive_features = self._adaptive_confidence.extract_features(
            pressure=pb_signal.pressure_persistence,
            grind=pb_signal.grind_consistency,
            reclaim_speed=pb_signal.reclaim_speed,
            attacks=pb_signal.attacks_on_high,
            absorption=pb_signal.absorption_score,
            weak_pullback=pb_signal.weak_pullback_score,
            uptick_ratio=pb_signal.uptick_ratio,
            score_vel=pb_signal.score_velocity_1s,
            tps_mult=pb_signal.tps_multiplier,
            buy_ratio=pb_signal.buy_ratio,
            imbalance=obm.imbalance_10,
        )
        self._last_adaptive_conf_before = adaptive_conf
        self._last_quality = quality
        self._last_suppression = suppression

        # Log pre-breakout state changes
        if pb_signal.phase != self._pre_breakout.state.phase:
            self.logger.log(
                f"[PHASE] {pb_signal.phase} — {pb_signal.phase_description} "
                f"(dist={pb_signal.distance_to_high_pct:.3f}%, "
                f"tps={pb_signal.tps_multiplier:.1f}x, "
                f"delta_15s={pb_signal.buy_delta_15s:.0f})"
            )

        # Log narrative behavioral snapshot in active phases
        if pb_signal.phase in ("accelerating", "pre_breakout", "compressing") and self._loop_count % 5 == 0:
            state_label = pb_signal.candidate_state.upper() if pb_signal.candidate_state else "?"
            dist_qual = "near high" if pb_signal.distance_to_high_pct < 0.15 else "approaching high"
            reclaim_note = f"reclaim {pb_signal.reclaim_speed:.1f}/s" if pb_signal.reclaim_speed else "no reclaim"
            grind_note = f"grind {pb_signal.grind_consistency:.2f}" if pb_signal.grind_consistency > 0.2 else "no grind"
            vel_note = f"vel {pb_signal.score_velocity_1s:+.0f}" if abs(pb_signal.score_velocity_1s) > 5 else ""
            abs_note = f"abs {pb_signal.absorption_score:.2f}" if pb_signal.absorption_score > 0.3 else ""
            parts = [f"{state_label} dist={pb_signal.distance_to_high_pct:.2f}% ({dist_qual})"]
            parts.append(f"P={pb_signal.pressure_persistence:.0f} att={pb_signal.attacks_on_high}x")
            parts.append(reclaim_note)
            if grind_note:
                parts.append(grind_note)
            if abs_note:
                parts.append(abs_note)
            if vel_note:
                parts.append(vel_note)
            parts.append(f"AC={adjusted_confidence:.0f}")
            self.logger.log(f"[BEHAVIOR] {' | '.join(parts)}")

        # Emit status to GUI
        if self._loop_count % 10 == 0:
            self._status_count += 1
            status = self._snapshot_status()
            if self._status_cb is not None:
                with contextlib.suppress(Exception):
                    self._status_cb(status)

        # Pipeline debug
        if now - self._last_debug_log > 5.0:
            sync_info = ""
            if self._depth_feed.sync_state:
                sync_info = f"depth={self._depth_feed.sync_state.value}"
            self.logger.log(
                f"[PIPELINE] book={self._book_count} trades={self._trade_count} "
                f"kline={self._kline_count} depth={self._depth_count} "
                f"loop={self._loop_count} mid={obm.mid:.6f} "
                f"tps={tape.trades_per_second:.1f} "
                f"phase={pb_signal.phase} "
                f"score={score.total:.0f} "
                f"{sync_info}"
            )
            self._last_debug_log = now

        # Quality summary log + auto-calibration (every 60s)
        if now - self._last_quality_log > 60.0 and self._quality.total_records > 0:
            q = self._quality.summary()
            self.logger.log(
                f"[QUALITY] entries={q.entries_fired} skips={q.skips} "
                f"entry_score={q.entry_score_mean:.0f}±{q.entry_score_median:.0f} "
                f"skip_score={q.skip_score_mean:.0f}±{q.skip_score_median:.0f} "
                f"all_gates={q.condition_hit_rates.get('all_gates_passed', 0):.0f}% "
                f"top_reject={q.top_reject_reasons[0][0] if q.top_reject_reasons else 'none'}"
            )
            calib = self._quality.calibration_suggestions()
            for suggestion in calib:
                self.logger.log(f"[CALIBRATE] {suggestion}")
            self._last_quality_log = now

        # Diagnostic log
        if now - self._last_diag_log > 10.0:
            if self._trade_count == 0 and self._kline_count == 0:
                rest = " (REST fallback active)" if (self._rest_fallback and (self._rest_fallback.has_trades or self._rest_fallback.has_klines)) else ""
                self.logger.log(f"status: waiting for trades/klines{rest}")
            else:
                reason = self._why_no_entry()
                if reason != self._last_diag_reason:
                    self.logger.log(f"status: {reason}")
                    self._last_diag_reason = reason
            self._last_diag_log = now

        # === Behavioral narrative logging (every 20 frames) ===
        if self._loop_count % 20 == 0:
            # [PRESSURE] narrative: describe pressure behavior like a trader
            pressure = pb_signal.pressure_persistence
            attacks = pb_signal.attacks_on_high
            reclaim = pb_signal.reclaim_speed
            grind = pb_signal.grind_consistency
            absorption = pb_signal.absorption_score
            velocity = pb_signal.score_velocity_1s
            uptick = pb_signal.uptick_ratio

            pressure_story = []
            if pressure >= 70:
                pressure_story.append("pressure persisting at elevated levels")
            elif pressure >= 40:
                pressure_story.append("pressure building steadily")
            elif pressure >= 20:
                pressure_story.append("light pressure accumulation")
            else:
                pressure_story.append("low pressure environment")

            if attacks >= 5:
                pressure_story.append(f"frequent high attacks ({attacks}x)")
            elif attacks >= 3:
                pressure_story.append("repeated high taps")

            if reclaim >= 2.0:
                pressure_story.append("fast reclaim improving")
            elif reclaim >= 1.0 and pressure >= 30:
                pressure_story.append("reclaim speed adequate")

            if grind >= 0.6:
                pressure_story.append("staircase grind forming")
            elif grind >= 0.3:
                pressure_story.append("grind structure developing")

            if absorption >= 0.5:
                pressure_story.append("absorption rising under resistance")
            elif absorption >= 0.3:
                pressure_story.append("sellers being absorbed")

            if velocity > 10:
                pressure_story.append("velocity accelerating")
            elif velocity < -5:
                pressure_story.append("velocity fading")

            if uptick >= 0.65:
                pressure_story.append("uptick dominance")
            elif uptick <= 0.35:
                pressure_story.append("downtick pressure")

            self.logger.log(f"[PRESSURE] {'; '.join(pressure_story)}")

            # [EVOLUTION] narrative
            evo_story = []
            if evolution.trend == "strengthening":
                evo_story.append(f"pressure strengthening (strength={evolution.trend_strength:.2f})")
                if evolution.buildup_efficiency > 0.5:
                    evo_story.append("buildup efficient")
                if evolution.pressure_decay_rate < 0.1:
                    evo_story.append("minimal decay — structure holding")
            elif evolution.trend == "weakening":
                evo_story.append(f"pressure weakening (decay={evolution.pressure_decay_rate:.2f})")
                if evolution.exhaustion_risk > 0.5:
                    evo_story.append("exhaustion risk elevated — caution")
            elif evolution.trend == "exhaustion":
                evo_story.append(f"EXHAUSTION — decay={evolution.pressure_decay_rate:.2f}")
                if evolution.hidden_continuation_score > 0.5:
                    evo_story.append("hidden continuation possible")
            elif evolution.trend == "hidden_continuation":
                evo_story.append(f"hidden continuation (score={evolution.hidden_continuation_score:.2f})")
                evo_story.append("pressure dip may be noise — structure intact")
            else:
                evo_story.append(f"neutral — pressure stable")

            if evolution.reclaim_acceleration > 0.3:
                evo_story.append("reclaim speed improving")
            elif evolution.reclaim_acceleration < -0.3:
                evo_story.append("reclaim slowing")

            self.logger.log(f"[EVOLUTION] {'; '.join(evo_story)}")

            # [TRAP] narrative
            trap = suppression.trap_confidence
            if trap >= 60:
                self.logger.log(
                    f"[TRAP] HIGH TRAP SIMILARITY ({trap:.0f}%) — "
                    f"pattern={suppression.dominant_trap_type} "
                    f"factor={suppression.suppression_factor:.2f} "
                    f"{suppression.suppression_reason}"
                )
            elif trap >= 30:
                self.logger.log(
                    f"[TRAP] moderate trap signals ({trap:.0f}%) "
                    f"type={suppression.dominant_trap_type} "
                    f"confidence suppressed by {(1-suppression.suppression_factor)*100:.0f}%"
                )
            elif trap > 0:
                self.logger.log(
                    f"[TRAP] low trap probability ({trap:.0f}%) — no suppression applied"
                )

            # [SEQUENCE] narrative
            seq_info = self._seq_recorder.current_events_summary() if hasattr(self._seq_recorder, 'current_events_summary') else ""
            if seq_info:
                dur = 0
                if self._pre_breakout.state and hasattr(self._pre_breakout.state, 'setup_duration'):
                    dur = self._pre_breakout.state.setup_duration
                self.logger.log(f"[SEQUENCE] buildup: {seq_info}, duration={dur:.0f}s")

        # === State machine (adaptive entry) ===
        if self.state == State.WATCHING:
            r = self._risk.check()
            # Adaptive entry: confidence >= 75, low-moderate trap risk, positive evolution
            # Tolerates imperfect quality if behavioral pressure is very strong
            BASE_CONF = 55.0
            BASE_TRAP = 60.0
            BASE_QUALITY = 35.0
            pressure = pb_signal.pressure_persistence
            attacks = pb_signal.attacks_on_high

            # Pressure override: strong setups relax secondary conditions
            strong_pressure = pressure >= 80 and attacks >= 5
            extreme_pressure = pressure >= 90
            qual_threshold = 20.0 if strong_pressure else BASE_QUALITY
            trap_threshold = 70.0 if extreme_pressure else BASE_TRAP

            entry_ready = (
                adjusted_confidence >= BASE_CONF
                and suppression.trap_confidence < trap_threshold
                and quality.breakout_quality_score >= qual_threshold
                and evolution.trend not in ("weakening", "exhaustion")
                and pb_signal.candidate_state in ("ready", "candidate")
            )
            if r.can_trade and entry_ready:
                state_prefix = "CANDIDATE" if pb_signal.candidate_state == "candidate" else "READY"
                override = " [PRESSURE OVERRIDE]" if (strong_pressure and qual_threshold < BASE_QUALITY) else ""
                self.logger.log(
                    f"[ENTRY] {state_prefix} aconf={adjusted_confidence:.0f} "
                    f"trap={suppression.trap_confidence:.0f}% "
                    f"qual={quality.breakout_quality_score:.0f} "
                    f"trend={evolution.trend} "
                    f"P={pressure:.0f} att={attacks}{override}"
                )
                self.state = State.ENTERING
                asyncio.create_task(self._on_entry(score, pb_signal))

        elif self.state == State.IN_POSITION:
            asyncio.create_task(self._manage_position())

        elif self.state == State.COOLDOWN:
            if now >= self._cooldown_until:
                self.state = State.WATCHING
                self._seq_recorder.reset_cycle()
                self._pre_breakout.reset_cycle()
                self.logger.log("cooldown finished -> watching")

    # ---- entry / exit ----

    async def _on_entry(self, score: ScoreResult, pb: PreBreakoutSignal) -> None:
        async with self._busy:
            if self.state != State.ENTERING:
                return

            qty = self._compute_qty()
            if qty <= 0:
                self.logger.log("ENTRY: qty=0, skipping")
                self.state = State.WATCHING
                return

            side = "long"
            price = self._last_price
            entry_ref = self._ask if self.settings.paper_mode else price

            self.logger.log(
                f"*** ENTRY {side.upper()} *** "
                f"score={score.total:.0f} price={price:.6f} "
                f"qty={qty} vol={self.settings.volume_usdt} USDT "
                f"phase={pb.phase} regime={score.regime_info} "
                f"dist_to_high={pb.distance_to_high_pct:.3f}% "
                f"tps_mult={pb.tps_multiplier:.1f}x "
                f"compression={pb.range_pct:.3f}% "
                f"delta_15s={pb.buy_delta_15s:.0f} "
                f"adaptive_conf={self._last_adaptive_conf_before:.0f} "
                f"quality={self._last_quality.breakout_quality_score:.0f} "
                f"trap={self._last_suppression.trap_confidence if self._last_suppression else 0:.0f}%"
            )
            if self._sound_cb:
                self._sound_cb("breakout_detected")

            order_type = self.settings.open_order_type
            result = await self._execution.enter_long(
                symbol=self.settings.symbol, quantity=qty,
                price=entry_ref, order_type=order_type,
                leverage=self.settings.leverage,
            )

            if result.success:
                self.state = State.IN_POSITION
                self._trades_count += 1
                self._entry_price = result.fill_price or price
                self._entry_qty = qty
                self._entry_side = side
                self._highest_price = self._entry_price
                self._lowest_price = self._entry_price
                self._breakeven_moved = False
                self._risk.set_trades(self._trades_count)
                self._pre_breakout.mark_entry_fired()
                # Behavioral: start recording replay from entry
                self._replay.start_recording()
                self._fingerprinter.start_monitoring(self._entry_price, pb.pressure_persistence, pb.breakout_confidence)
                # Adaptive: record attempt to pattern memory
                self._adaptive_confidence.record_outcome(
                    feature_values=self._last_adaptive_features,
                    was_successful=False,  # tentative — updated on exit
                    confidence_before=self._last_adaptive_conf_before,
                )
                self.logger.log(
                    f"trade #{self._trades_count} ENTER {side} "
                    f"@ {self._entry_price:.6f} qty={qty} ({order_type})"
                )
                if self._sound_cb:
                    self._sound_cb("entry")
            else:
                self.logger.log(f"ENTRY failed ({result.error})")
                self.state = State.WATCHING

    async def _manage_position(self) -> None:
        price = self._last_price
        if price <= 0:
            return
        entry = self._entry_price
        tick = self.tick
        obm = self._book_rec.metrics
        spread_ticks = (obm.spread_bps / 10000.0 * obm.mid / max(tick, 1e-12)) if obm.mid > 0 and tick > 0 else 0.0

        if price > self._highest_price:
            self._highest_price = price

        # --- Partial take-profit ladder ---
        if self._entry_qty > 0:
            tp1_target = entry + self.settings.tp1_rr * self.settings.stop_loss_ticks * tick
            tp2_target = entry + self.settings.tp2_rr * self.settings.stop_loss_ticks * tick
            async with self._tp_lock:
                if self._tp2_filled:
                    pass
                elif not self._tp1_filled and price >= tp1_target:
                    tp_ratio = self.settings.tp1_ratio
                    tp_qty = self._quantize_qty(self._entry_qty * tp_ratio)
                    if tp_qty > 0:
                        result = await self._execution.exit_long(
                            symbol=self.settings.symbol, quantity=tp_qty,
                            price=price, order_type=self.settings.close_order_type,
                        )
                        if result.success:
                            fill_px = result.fill_price or price
                            pnl = (fill_px - entry) * tp_qty
                            self._realized_pnl += pnl
                            self._entry_qty -= tp_qty
                            self._tp1_filled = True
                            self._risk.set_pnl(self._realized_pnl)
                            self.logger.log(f"*** TP1 @ {fill_px:.6f} qty={tp_qty} PnL={pnl:+.4f} USDT ***")
                            if fill_px >= entry:
                                self._wins += 1
                elif not self._tp2_filled and self._tp1_filled and price >= tp2_target:
                    remain_ratio = 1.0 - self.settings.tp1_ratio
                    if remain_ratio > 0:
                        tp_qty = self._quantize_qty(self._entry_qty * min(1.0, self.settings.tp2_ratio / remain_ratio))
                        if tp_qty > 0:
                            result = await self._execution.exit_long(
                                symbol=self.settings.symbol, quantity=tp_qty,
                                price=price, order_type=self.settings.close_order_type,
                            )
                            if result.success:
                                fill_px = result.fill_price or price
                                pnl = (fill_px - entry) * tp_qty
                                self._realized_pnl += pnl
                                self._entry_qty -= tp_qty
                                self._tp2_filled = True
                                self._risk.set_pnl(self._realized_pnl)
                                self.logger.log(f"*** TP2 @ {fill_px:.6f} qty={tp_qty} PnL={pnl:+.4f} USDT ***")
                                if fill_px >= entry:
                                    self._wins += 1

        # --- Stop-loss (spread-adaptive) ---
        if self._entry_qty > 0:
            sl_hit, sl_reason = self._risk.should_exit_via_sl(entry, price, tick, is_long=True, spread_ticks=spread_ticks)
            if sl_hit:
                self.logger.log(f"*** STOP LOSS: {sl_reason} ***")
                await self._exit_position(sl_reason)
                return

        # If TP fully closed position, cleanup without trying to exit
        if self._entry_qty <= 0:
            self.logger.log(f"*** POSITION FULLY CLOSED via TP ***")
            self._seq_recorder.record_exit(self._last_price, 0.0, "tp_full")
            session = self._replay.stop_recording()
            if session:
                self._replay.export_session(session)
            self._fingerprinter.stop_monitoring()
            self.state = State.COOLDOWN
            self._cooldown_until = time.monotonic() + self.settings.cooldown_sec
            self._risk.start_cooldown()
            self._entry_price = 0.0
            self._entry_qty = 0.0
            self._entry_side = ""
            self._highest_price = 0.0
            self._lowest_price = 0.0
            self._tp1_filled = False
            self._tp2_filled = False
            return

        # --- Trailing exit (spread-adaptive) ---
        trail_hit, trail_reason = self._risk.should_exit_via_trailing(
            entry, self._highest_price, price, tick, is_long=True, spread_ticks=spread_ticks,
        )
        if trail_hit:
            self.logger.log(f"*** TRAILING EXIT: {trail_reason} ***")
            await self._exit_position(trail_reason)
            return

        if not self._breakeven_moved and self._risk.should_break_even(entry, price, tick, is_long=True):
            self._breakeven_moved = True
            self.logger.log("breakeven activated")

        fail_ticks = (entry - price) / max(tick, 1e-12)
        if fail_ticks >= 2 and self._entry_qty > 0:
            self.logger.log(f"*** FAILED MOVE: retraced {fail_ticks:.1f}t ***")
            await self._exit_position("failed_move")

    async def _exit_position(self, reason: str) -> None:
        async with self._busy:
            if self.state != State.IN_POSITION:
                return
            price = self._last_price
            order_type = self.settings.close_order_type
            qty = self._entry_qty

            result = await self._execution.exit_long(
                symbol=self.settings.symbol, quantity=qty,
                price=price, order_type=order_type,
            )

            if result.success:
                fill_px = result.fill_price or price
                pnl = (fill_px - self._entry_price) * qty
                self._realized_pnl += pnl
                self._last_trade_pnl = pnl
                self._risk.set_pnl(self._realized_pnl)
                if pnl >= 0:
                    self._wins += 1
                else:
                    self._losses += 1
                self.logger.log(f"EXIT @ {fill_px:.6f} qty={qty} PnL={pnl:+.4f} USDT reason={reason}")
                # Behavioral: record exit, stop replay, update snapshot outcome
                self._seq_recorder.record_exit(fill_px, pnl, reason)
                self._snapshots.update_last_outcome(pnl, abs(fill_px - self._entry_price))
                session = self._replay.stop_recording()
                if session:
                    self._replay.export_session(session)
                self._fingerprinter.stop_monitoring()
                # Adaptive: record definitive outcome
                was_win = pnl >= 0
                self._adaptive_confidence.record_outcome(
                    feature_values=self._last_adaptive_features,
                    was_successful=was_win,
                    confidence_before=self._last_adaptive_conf_before,
                )
                self._quality_predictor.record_actual_outcome(self._last_quality, was_win)
                self._pattern_memory.record_setup(
                    feature_vector=self._last_adaptive_features,
                    was_successful=was_win,
                    quality_score=self._last_quality.breakout_quality_score,
                    confidence=self._last_adaptive_conf_before,
                    pnl=pnl,
                )
                if self._sound_cb:
                    self._sound_cb("sl" if "sl" in reason else "exit")
            else:
                self.logger.log(f"EXIT failed: {result.error}")
            self.state = State.COOLDOWN
            self._cooldown_until = time.monotonic() + self.settings.cooldown_sec
            self._risk.start_cooldown()
            self._entry_price = 0.0
            self._entry_qty = 0.0
            self._entry_side = ""
            self._highest_price = 0.0
            self._lowest_price = 0.0
            self._tp1_filled = False
            self._tp2_filled = False

    # ---- helpers ----

    @property
    def tick(self) -> float:
        return self._contract.tick_size if self._contract else 0.0001

    @property
    def step(self) -> float:
        return self._contract.step_size if self._contract else 0.001

    def _quantize_qty(self, qty: float) -> float:
        s = self.step
        return round(qty / s) * s if s > 0 else qty

    def _compute_qty(self) -> float:
        price = self._last_price or 0.001
        # Risk-per-trade: position size = min(fixed_volume, risk_based_volume)
        rp = self.settings.risk_per_trade_pct
        if rp > 0 and self._balance_equity > 0:
            sl_pct = self.settings.stop_loss_ticks * self.tick / max(price, 1e-12) * 100
            if sl_pct > 0:
                risk_based = (self._balance_equity * rp / 100) / (sl_pct / 100) / price
            else:
                risk_based = self.settings.volume_usdt / price
        else:
            risk_based = self.settings.volume_usdt / price
        raw = min(self.settings.volume_usdt / price, risk_based)
        return self._quantize_qty(raw)

    def _snapshot_status(self) -> EngineStatus:
        pb = self._pre_breakout.state.last_signal
        dm = self._delta.metrics
        obm = self._book_rec.metrics
        tm = self._tape.metrics
        lqm = self._liq.metrics
        rg = self._regime.metrics
        score = self._scoring.last_result

        st = EngineStatus(
            state=self.state.value,
            connected=self._bid > 0 or self._ask > 0,
            fresh=self._last_price > 0,
            symbol=self.settings.symbol,
            bid=self._bid, ask=self._ask, mid=self._last_price,
            candle_high=self._candle_high,
            tape=tm, orderbook=obm,
            risk=self._risk.last_state,
            contract_loaded=self._contract is not None,
            trades_count=self._trades_count,
            wins=self._wins, losses=self._losses,
            winrate=self._paper.winrate,
            realized_pnl=self._realized_pnl,
            last_trade_pnl=self._last_trade_pnl,
            balance_available=self._balance_available,
            balance_equity=self._balance_equity,
            balance_error=self._balance_error,
            ping_ms=self._ping_ms, ping_error=self._ping_error,
            paper_mode=self.settings.paper_mode,
            debug_mode=self.settings.debug_mode,
            cooldown_left=max(0.0, self._cooldown_until - time.monotonic()) if self.state == State.COOLDOWN else 0.0,
            why_no_entry=self._why_no_entry(),
            # Pre-breakout
            pre_breakout=pb,
            # Scoring
            score_total=score.total,
            score_side=score.side,
            score_passed=score.passed,
            score_details=score.details,
            score_long=score.long_score,
            score_short=score.short_score,
            score_threshold=score.threshold,
            # Delta
            delta_cumulative=dm.cumulative_delta,
            delta_60s=dm.delta_60s, delta_15s=dm.delta_15s,
            delta_velocity=dm.delta_velocity,
            buy_pressure_15s=dm.buy_pressure_15s,
            delta_ratio_15s=dm.delta_ratio_15s,
            burst_detected=dm.burst_detected,
            # Orderbook
            imbalance_10=obm.imbalance_10,
            weighted_imb=obm.weighted_imb,
            bid_vol_10=obm.bid_vol_10, ask_vol_10=obm.ask_vol_10,
            # Tape
            tps=tm.trades_per_second, vps=tm.volume_per_second,
            buy_ratio=tm.buy_ratio, tps_multiplier=tm.tps_multiplier,
            # Microstructure
            sweep=lqm.sweep_detected, absorption=lqm.absorption_detected,
            spoof=lqm.spoof_detected,
            tape_burst=tm.burst_detected,
            grab=lqm.liquidity_grabbed,
            bid_exhaust=lqm.bid_exhaustion,
            ask_exhaust=lqm.ask_exhaustion,
            # Regime
            regime=rg.regime, regime_desc=rg.description,
            depth_latency_ms=obm.depth_latency_ms,
            bbo_age_ms=obm.bbo_age_ms,
            # Depth sync
            depth_sync_state=self._depth_feed.sync_state.value if self._depth_feed.sync_state else "unknown",
            depth_expected_u=self._depth_feed.expected_u,
            depth_gaps=self._depth_feed.gap_count,
            depth_resyncs=self._depth_feed.sync_count,
            depth_events_applied=self._depth_feed.events_applied,
            # Quality tracking
            quality_records=self._quality.total_records,
            quality_entries=self._quality.entries_fired,
            quality_skips=self._quality.skips,
            # Pre-breakout confidence
            confidence_pct=pb.confidence_pct,
            accel_strength=pb.accel_score,
            gates_passed=int(pb.signal_strength / 100 * 6),
            score_delta_1s=score.score_delta_1s,
            score_delta_5s=score.score_delta_5s,
            score_acceleration=score.score_acceleration,
            absorbed_breakout=pb.absorbed_breakout,
            # Pressure metrics
            pressure_persistence=pb.pressure_persistence,
            breakout_confidence=pb.breakout_confidence,
            attacks_on_high=pb.attacks_on_high,
            high_updates_count=pb.high_updates_count,
            time_near_high_pct=pb.time_near_high_pct,
            reclaim_speed=pb.reclaim_speed,
            reclaim_count=pb.reclaim_count,
            grind_consistency=pb.grind_consistency,
            absorption_score=pb.absorption_score,
            weak_pullback_score=pb.weak_pullback_score,
            uptick_ratio=pb.uptick_ratio,
            candidate_state=pb.candidate_state,
            score_velocity=pb.score_velocity_1s,
            # Adaptive intelligence
            adaptive_confidence=round(self._last_adaptive_conf_before, 1),
            quality_prediction=self._last_quality,
            suppression=self._last_suppression,
            evolution=self._pressure_evolution.last_evolution or st.evolution,
            live_evolution_score=self._live_scorer.current_score,
            live_improving=self._live_scorer.historical_scores[-1] > self._live_scorer.historical_scores[-3] if len(self._live_scorer.historical_scores) >= 3 else False,
            pattern_memory_count=self._pattern_memory.total_archetypes,
            top_archetype=self._pattern_memory.best_archetype().name if self._pattern_memory.best_archetype() else "",
            prediction_accuracy=self._quality_predictor.prediction_accuracy,
        )
        # Populate similarity traits from engine
        sim_results = self._similarity_engine.recent_matches
        if sim_results:
            for i, r in enumerate(sim_results[:3]):
                setattr(st, f"trait_top{i+1}", f"{r.symbol}")
                setattr(st, f"trait_top{i+1}_sim", round(r.similarity, 3))
        if self._quality.total_records > 0:
            q = self._quality.summary()
            st.quality_entry_score_mean = q.entry_score_mean
            st.quality_skip_score_mean = q.skip_score_mean
        if self._execution.in_position:
            pos = self._execution.position
            if pos:
                st.position_side = pos.side
                st.position_entry = pos.entry_price
                st.position_qty = pos.quantity
                st.position_pnl = pos.unrealized_pnl
                st.position_highest = pos.highest_price
        return st

    def _why_no_entry(self) -> str:
        if not self._bid or not self._ask:
            return "waiting for price data"
        if self.state == State.IN_POSITION:
            return "already in position"
        if self.state == State.COOLDOWN:
            left = max(0.0, self._cooldown_until - time.monotonic())
            return f"cooldown ({left:.1f}s)"
        if self.state == State.ENTERING:
            return "entry in progress"
        risk = self._risk.check()
        if not risk.can_trade:
            return risk.reason
        # Adaptive: report what's blocking entry
        ac = self._last_adaptive_conf_before
        sup = self._last_suppression
        qual = self._last_quality
        evo = self._pressure_evolution.last_evolution
        reasons = []
        if ac < 55:
            reasons.append(f"conf={ac:.0f}")
        if sup and sup.trap_confidence >= 60:
            reasons.append(f"trap={sup.trap_confidence:.0f}%")
        if qual and qual.breakout_quality_score < 35:
            reasons.append(f"quality={qual.breakout_quality_score:.0f}")
        if evo and evo.trend in ("weakening", "exhaustion"):
            reasons.append(f"trend={evo.trend}")
        if reasons:
            return "adaptive:" + ",".join(reasons)
        pb = self._pre_breakout.state.last_signal
        return f"phase={pb.phase if pb else 'unknown'}"

    # ---- background loops ----

    async def _balance_loop(self) -> None:
        if self._client is None:
            return
        await self._refresh_balance(initial=True)
        try:
            while not self._stop.is_set():
                await asyncio.sleep(5.0)
                if self._stop.is_set():
                    break
                await self._refresh_balance(initial=False)
        except asyncio.CancelledError:
            return

    async def _refresh_balance(self, *, initial: bool) -> None:
        if self._client is None:
            return
        try:
            bal = await self._client.get_balance("USDT")
            self._balance_available = bal.available_balance
            self._balance_equity = bal.margin_balance
            self._balance_error = ""
            if initial:
                self.logger.log(f"OK balance: equity={bal.margin_balance:.2f} USDT, available={bal.available_balance:.2f} USDT")
        except Exception as e:
            self._balance_error = str(e)
            if initial:
                self.logger.log(f"WARN balance fetch failed: {e}")

    async def _ping_loop(self) -> None:
        if self._client is None:
            return
        try:
            ms = await self._client.ping()
            self._ping_ms = ms
            self._ping_error = ""
            self.logger.log(f"OK Binance ping: {ms:.0f}ms")
        except Exception as e:
            self._ping_error = str(e)
        try:
            while not self._stop.is_set():
                await asyncio.sleep(3.0)
                if self._stop.is_set():
                    break
                try:
                    ms = await self._client.ping()
                    self._ping_ms = ms
                    self._ping_error = ""
                except Exception as e:
                    self._ping_error = str(e)
        except asyncio.CancelledError:
            return

    # ---- manual controls ----

    async def force_buy(self) -> None:
        if self.state in (State.IN_POSITION, State.ENTERING):
            self.logger.log("force_buy: already in position or entering")
            return
        pb = self._pre_breakout.state.last_signal
        pb.allow_entry = True
        pb.entry_side = "long"
        self.state = State.ENTERING
        await self._on_entry(self._scoring.last_result, pb)

    async def force_close(self) -> None:
        if self.state != State.IN_POSITION:
            self.logger.log("force_close: no position")
            return
        await self._exit_position("force_close")

    async def pause(self) -> None:
        self.state = State.IDLE
        self.logger.log("bot paused")

    async def resume(self) -> None:
        if self.state == State.IDLE:
            self.state = State.WATCHING
            self.logger.log("bot resumed")
