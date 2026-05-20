"""Decorrelation strategy engine.

Strategy (per the rascor v1.0.10 log: "enter on Binance gap, exit on Binance
reversal (ticks) or SL (ticks). No maxHold."):

* Maintain top-of-book for Binance and MEXC for the same coin.
* When `gap = (binance_mid - mexc_mid) / mexc_mid` exceeds `entry_pct` (and is
  below `max_gap_pct` if set), enter MEXC in the direction Binance is leading.
* While in position, track Binance peak/trough since entry. Exit when Binance
  has retraced `exit_revert_ticks` ticks from that extreme (TP), or when MEXC
  has moved adversely by `sl_ticks` ticks (SL).
* After close, sleep `cooldown_sec` before allowing next entry.
"""
from __future__ import annotations

import asyncio
import contextlib
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from rascor.config import Settings
from rascor.exchange.mexc_client import (
    ContractDetail,
    MexcError,
    MexcWebClient,
    OrderType,
    Side,
)
from rascor.exchange.symbols import ensure_leader_symbol_maps_loaded
from rascor.feeds.binance_feed import BinanceBookTickerFeed
from rascor.feeds.bybit_feed import BybitOrderbookFeed
from rascor.feeds.mexc_feed import MexcDepthFullFeed
from rascor.utils.logger import Logger


class State(StrEnum):
    IDLE = "idle"
    IN_POSITION = "in_position"
    COOLDOWN = "cooldown"


@dataclass
class TopOfBook:
    bid: float = 0.0
    ask: float = 0.0
    ts: int = 0

    @property
    def mid(self) -> float:
        if self.bid and self.ask:
            return (self.bid + self.ask) / 2.0
        return self.bid or self.ask


@dataclass
class OpenPosition:
    side: int                  # Side.OPEN_LONG / Side.OPEN_SHORT
    vol_contracts: float       # MEXC vol units
    entry_price: float         # MEXC fill price (best ask for long, best bid for short)
    binance_extreme: float     # peak (long) or trough (short) of Binance mid since entry
    position_id: int = 0       # 0 in paper mode
    client_idx: int = 0        # index into engine.clients (0 in paper mode)
    volume_usdt: float = 0.0   # the random USDT notional this account drew
    opened_at: float = field(default_factory=time.monotonic)
    entry_gap_pct: float = 0.0 # |gap_pct| at the moment the entry signal fired
    armed: bool = False        # True once the gap has converged enough to allow
                               # tick-SL / leader-revert TP triggers (see Settings.
                               # arm_after_convergence)


@dataclass
class EngineStatus:
    """Snapshot of engine state for the GUI status panel."""
    state: str = "idle"                # idle | in_position | cooldown
    leader_name: str = "BYBIT"
    leader_connected: bool = False     # True if leader feed has produced a book
    leader_fresh: bool = False         # True if last leader tick within 5s
    mexc_connected: bool = False
    mexc_fresh: bool = False
    contract_loaded: bool = False
    leader_mid: float = 0.0
    mexc_mid: float = 0.0
    gap_pct: float = 0.0
    entry_pct: float = 0.0
    # Tick-based decorrelation view (cross-book).
    long_gap_ticks: float = 0.0        # leader.bid - mexc.ask, in ticks
    short_gap_ticks: float = 0.0       # mexc.bid - leader.ask, in ticks
    entry_ticks: int = 0               # threshold (0 = tick-gate disabled)
    trades_count: int = 0
    realized_pnl: float = 0.0
    position_side: str = ""            # "LONG" / "SHORT" / ""
    position_pnl: float = 0.0          # unrealized PnL of current position
    cooldown_left: float = 0.0
    why_no_entry: str = ""             # human-readable reason
    paper_mode: bool = True            # mirrors settings.paper_mode for UI clarity
    # Balance (None = not yet fetched / not available without UID)
    balance_available: float | None = None
    balance_equity: float | None = None
    balance_currency: str = "USDT"
    balance_error: str = ""            # last error message if fetch failed
    # MEXC public-ping round-trip in ms (None = not yet measured)
    mexc_ping_ms: float | None = None
    mexc_ping_error: str = ""


class StrategyEngine:
    def __init__(
        self,
        settings: Settings,
        logger: Logger,
        clients: list[MexcWebClient] | None = None,
        *,
        client: MexcWebClient | None = None,
    ) -> None:
        self.settings = settings
        self.logger = logger
        # `clients` is the canonical multi-account list.  Empty list = paper
        # mode (no live trading).  `client=` (singular) kwarg is kept for
        # backward compatibility — wrap it into a 1-element list.
        if clients is None:
            clients = []
        if client is not None:
            clients = [*clients, client]
        self.clients: list[MexcWebClient] = list(clients)

        # `leader` = the reference exchange (Bybit by default, optionally Binance)
        self.leader = TopOfBook()
        self.mexc = TopOfBook()

        self.state = State.IDLE
        # One open position per account index (only present while open).
        self.positions: dict[int, OpenPosition] = {}
        self._cooldown_until: float = 0.0

        self.contract: ContractDetail | None = None
        self.trades_count: int = 0
        self.realized_pnl: float = 0.0

        self._stop = asyncio.Event()
        self._tick_task: asyncio.Task | None = None
        self._status_task: asyncio.Task | None = None
        self._balance_task: asyncio.Task | None = None
        self._ping_task: asyncio.Task | None = None
        self._sweeper_task: asyncio.Task | None = None
        self._fee_monitor_task: asyncio.Task | None = None
        # Baseline maker/taker fees captured at engine start.  The fee
        # monitor watches for any increase above these values + the user's
        # tolerance and auto-stops the bot.
        self._baseline_maker_fee: float | None = None
        self._baseline_taker_fee: float | None = None
        self._busy = asyncio.Lock()
        self._status_cb: Callable[[EngineStatus], None] | None = None
        self._last_diag_log: float = 0.0
        self._last_diag_reason: str = ""
        # Balance state — refreshed every ~5s by _balance_loop()
        self._balance_available: float | None = None
        self._balance_equity: float | None = None
        self._balance_error: str = ""
        # Ping state — refreshed every ~3s by _ping_loop() (None = no data yet)
        self._mexc_ping_ms: float | None = None
        self._mexc_ping_error: str = ""

        proxy_url = settings.proxy_url
        if settings.leader_exchange.upper() == "BINANCE":
            self._leader_feed = BinanceBookTickerFeed(
                symbol=settings.symbol, logger=logger, on_book=self._on_leader_book
            )
        else:
            self._leader_feed = BybitOrderbookFeed(
                symbol=settings.symbol,
                logger=logger,
                on_book=self._on_leader_book,
                proxy_url=proxy_url,
            )
        self._mexc_feed = MexcDepthFullFeed(
            symbol=settings.symbol,
            logger=logger,
            on_book=self._on_mexc_book,
            proxy_url=proxy_url,
        )

    # ---- public lifecycle ----

    def set_status_callback(self, cb: Callable[[EngineStatus], None] | None) -> None:
        """Subscribe to per-second status snapshots (used by GUI status panel)."""
        self._status_cb = cb

    async def start(self) -> None:
        self.logger.log(f"=== rascor: starting on {self.settings.symbol} ===")
        if self.settings.paper_mode:
            self.logger.log(
                "*** PAPER MODE — реальные ордера НЕ отправляются. "
                "Чтобы торговать на реальном аккаунте — сними галку Paper mode. ***"
            )
        else:
            self.logger.log(
                "*** РЕАЛЬНАЯ ТОРГОВЛЯ — ордера будут отправляться на твой MEXC аккаунт ***"
            )
        if self.settings.entry_ticks > 0:
            entry_desc = (
                f"entry={self.settings.entry_ticks}t (tick-gate, "
                f"fallback entry_pct={self.settings.entry_pct}%)"
            )
        else:
            entry_desc = f"entry={self.settings.entry_pct}% (pct-gate)"
        if self.settings.is_limit_cancel_entry:
            order_desc = (
                f"order=LIMIT-CANCEL (edge={self.settings.entry_edge_ticks}t, "
                f"cancel={self.settings.entry_cancel_ms}ms)"
            )
        else:
            order_desc = (
                f"order={self.settings.order_type} "
                f"(slip={self.settings.slippage_ticks}t)"
            )
        vol_desc = (
            f"vol={self.settings.volume_min_usdt}USDT (fixed)"
            if self.settings.volume_min_usdt == self.settings.volume_max_usdt
            else (
                f"vol={self.settings.volume_min_usdt}-"
                f"{self.settings.volume_max_usdt}USDT (random)"
            )
        )
        n_acc = len(self.clients)
        acc_desc = "paper" if n_acc == 0 else (
            "1 account" if n_acc == 1 else f"{n_acc} accounts"
        )
        self.logger.log(
            f"params: {entry_desc} {order_desc} "
            f"exit_revert={self.settings.exit_revert_ticks}t "
            f"sl={self.settings.sl_ticks}t "
            f"sl%={self.settings.sl_pct or 0:.3f} "
            f"sl$={self.settings.sl_usdt or 0:.2f} "
            f"maxgap={self.settings.max_gap_pct}% "
            f"cooldown={self.settings.cooldown_sec}s {vol_desc} "
            f"lev={self.settings.leverage} ({acc_desc}) "
            f"paper={self.settings.paper_mode}"
        )
        self.logger.log(
            f"leader = {self.settings.leader_exchange.upper()}, proxy = "
            f"{'on' if self.settings.proxy_url else 'off'}"
        )
        if (
            self.settings.is_limit_cancel_entry
            and self.settings.entry_cancel_ms > 2000
        ):
            secs = self.settings.entry_cancel_ms / 1000.0
            self.logger.log(
                f"WARN: Cancel timeout = {self.settings.entry_cancel_ms} мс "
                f"({secs:.1f} сек) — это очень долго. Лимитка будет висеть "
                "в стакане столько же, рекомендуется поставить 500 мс."
            )

        # ---- self-check: MEXC contract metadata ----
        if self.clients:
            # Use first client to fetch contract metadata (it's identical for all accounts).
            try:
                self.contract = await self.clients[0].contract_detail(self.settings.symbol)
                self.logger.log(
                    f"OK MEXC contract: tick={self.contract.price_unit} volUnit={self.contract.vol_unit} "
                    f"contractSize={self.contract.contract_size} maxLev={self.contract.max_leverage}"
                )
                # Capture baseline fees for the fee-monitor watchdog.
                self._baseline_maker_fee = self.contract.maker_fee_rate
                self._baseline_taker_fee = self.contract.taker_fee_rate
                self.logger.log(
                    f"MEXC fee baseline: maker={self._baseline_maker_fee * 100:.4f}% "
                    f"taker={self._baseline_taker_fee * 100:.4f}% "
                    f"(allowed maker ≤ {self.settings.max_maker_fee_rate * 100:.4f}%)"
                )
                if not self.settings.paper_mode:
                    # Set leverage on every account in parallel.
                    async def _set_lev(idx: int, c: MexcWebClient) -> None:
                        try:
                            await c.change_leverage(
                                symbol=self.settings.symbol,
                                leverage=self.settings.leverage,
                                open_type=self.settings.open_type_code,
                                position_type=1,
                            )
                            self.logger.log(
                                f"OK MEXC[{idx}]: leverage set to {self.settings.leverage}x"
                            )
                        except MexcError as e:
                            self.logger.log(
                                f"WARN MEXC[{idx}]: change_leverage failed: {e}"
                            )

                    await asyncio.gather(
                        *(_set_lev(i, c) for i, c in enumerate(self.clients))
                    )
            except MexcError as e:
                self.logger.log(f"ERR MEXC: contract_detail failed ({e}); using fallback tick=0.0001")
        else:
            self.logger.log("info: no MEXC client (paper mode without UID), tick fallback used")

        # Make sure the leader's symbol map / price-scale registry is
        # populated before feeds connect.  Otherwise meme coins like PEPE
        # (which Binance / Bybit list as ``1000PEPEUSDT``) would resolve
        # to ``PEPEUSDT`` (doesn't exist) and the feed would fail to
        # subscribe.  This is a no-op if the user already clicked
        # "Refresh symbols" earlier.
        try:
            await ensure_leader_symbol_maps_loaded(
                proxy_url=self.settings.proxy_url,
                leader=self.settings.leader_exchange,
            )
        except Exception as e:
            self.logger.log(
                f"WARN: leader symbol-map preload failed ({e!r}); using fallback list"
            )

        self._stop.clear()
        self._leader_feed.start()
        self._mexc_feed.start()
        self.logger.log(
            f"feeds: subscribed -> leader={self.settings.leader_exchange.upper()} "
            f"+ MEXC for {self.settings.symbol}; waiting for first ticks ..."
        )
        self._tick_task = asyncio.create_task(self._loop(), name="strategy_loop")
        self._status_task = asyncio.create_task(self._status_loop(), name="status_loop")
        if self.client is not None:
            self._balance_task = asyncio.create_task(self._balance_loop(), name="balance_loop")
            self._ping_task = asyncio.create_task(self._ping_loop(), name="ping_loop")
        if self.clients and self.settings.auto_cancel_period_sec > 0:
            self._sweeper_task = asyncio.create_task(
                self._orphan_sweeper_loop(), name="orphan_sweeper"
            )
            self.logger.log(
                f"orphan-LIMIT sweeper: ON (every "
                f"{self.settings.auto_cancel_period_sec:.1f}s, all accounts)"
            )
        elif self.clients:
            self.logger.log("orphan-LIMIT sweeper: OFF (auto_cancel_period_sec=0)")
        if (
            self.clients
            and self.settings.fee_monitor_enabled
            and self.settings.fee_monitor_period_sec > 0
            and self._baseline_maker_fee is not None
        ):
            self._fee_monitor_task = asyncio.create_task(
                self._fee_monitor_loop(), name="fee_monitor"
            )
            self.logger.log(
                f"fee monitor: ON (every {self.settings.fee_monitor_period_sec:.0f}s, "
                f"max maker ≤ {self.settings.max_maker_fee_rate * 100:.4f}%)"
            )

    async def stop(self) -> None:
        self._stop.set()
        await self._leader_feed.stop()
        await self._mexc_feed.stop()
        for t in (
            self._tick_task,
            self._status_task,
            self._balance_task,
            self._ping_task,
            self._sweeper_task,
            self._fee_monitor_task,
        ):
            if t:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t
        self._tick_task = None
        self._status_task = None
        self._balance_task = None
        self._ping_task = None
        self._sweeper_task = None
        self._fee_monitor_task = None
        # Final guarantee: kill EVERY open LIMIT on EVERY account.  No
        # symbol filter — if the user changed symbol mid-session and a
        # stale limit is sitting on the previous pair, this still kills
        # it.  Best-effort: errors are logged but do not block shutdown.
        if self.clients:
            try:
                cleared = await self.cancel_all_limits()
                if cleared:
                    self.logger.log(
                        f"stop: cleared {cleared} resting LIMIT(s) across all accounts"
                    )
            except Exception as e:  # noqa: BLE001
                self.logger.log(f"stop: cancel-all-limits error: {e!r}")
        if self._status_cb is not None:
            with contextlib.suppress(Exception):
                self._status_cb(self._snapshot_status())
        self.logger.log(
            f"=== rascor: stopped (trades={self.trades_count}, "
            f"realized PnL={self.realized_pnl:+.4f} USDT) ==="
        )

    async def cancel_all_limits(self) -> int:
        """Best-effort: cancel every open LIMIT order on every account, no
        symbol filter.  Returns total number of orders cancel-attempted.
        Logs per-account success/failure.  Safe to call standalone (manual
        “Cancel all” button), from `stop()`, and from the sweeper loop.
        """
        total = 0
        if not self.clients:
            return 0
        for idx, c in enumerate(self.clients):
            try:
                items = await c.open_orders(None)
            except MexcError as e:
                self.logger.log(
                    f"cancel-all MEXC[{idx}]: open_orders failed: {e}"
                )
                continue
            except Exception as e:  # noqa: BLE001
                self.logger.log(
                    f"cancel-all MEXC[{idx}]: open_orders unexpected: {e!r}"
                )
                continue
            ids: list[int] = []
            for it in items or []:
                try:
                    oid = int(it.get("orderId") or it.get("id") or 0)
                except (TypeError, ValueError):
                    continue
                if oid:
                    ids.append(oid)
            if not ids:
                continue
            try:
                resp = await c.cancel_orders(ids)
                ok = bool((resp or {}).get("success"))
                self.logger.log(
                    f"cancel-all MEXC[{idx}]: cancelled {len(ids)} "
                    f"LIMIT(s) ok={ok}"
                )
                total += len(ids)
            except MexcError as e:
                self.logger.log(
                    f"cancel-all MEXC[{idx}]: cancel_orders failed: {e}"
                )
            except Exception as e:  # noqa: BLE001
                self.logger.log(
                    f"cancel-all MEXC[{idx}]: cancel_orders unexpected: {e!r}"
                )
        return total

    # ---- feed callbacks ----

    def _on_leader_book(self, bid: float, ask: float, ts: int) -> None:
        self.leader.bid = bid
        self.leader.ask = ask
        self.leader.ts = ts
        # update extreme on every open position
        if self.positions:
            mid = self.leader.mid
            for pos in self.positions.values():
                if pos.side == Side.OPEN_LONG:
                    if mid > pos.binance_extreme:
                        pos.binance_extreme = mid
                else:
                    if mid < pos.binance_extreme or pos.binance_extreme == 0:
                        pos.binance_extreme = mid

    def _on_mexc_book(self, bid: float, ask: float, ts: int) -> None:
        self.mexc.bid = bid
        self.mexc.ask = ask
        self.mexc.ts = ts

    # ---- helpers ----

    @property
    def position(self) -> OpenPosition | None:
        """Back-compat: first open position (or None).  Tests + status panel
        treat the engine as single-position; the underlying `positions` dict
        carries the multi-account view."""
        if not self.positions:
            return None
        return next(iter(self.positions.values()))

    @property
    def client(self) -> MexcWebClient | None:
        """Back-compat: first client (or None) — used by paths that don't
        care which account they probe (balance, ping, contract metadata)."""
        return self.clients[0] if self.clients else None

    @property
    def tick(self) -> float:
        if self.contract:
            return self.contract.price_unit
        return 0.0001

    @property
    def gap_pct(self) -> float:
        if not self.leader.mid or not self.mexc.mid:
            return 0.0
        return (self.leader.mid - self.mexc.mid) / self.mexc.mid * 100.0

    @property
    def long_gap_ticks(self) -> float:
        """Cross-book gap (in MEXC ticks) favoring a LONG on MEXC.

        Positive means the leader's best bid sits above MEXC's best ask —
        MEXC is cheap relative to leader, so we want to BUY MEXC and wait
        for it to catch up. Non-positive means no LONG signal.
        """
        if not self.leader.bid or not self.mexc.ask or self.tick <= 0:
            return 0.0
        return (self.leader.bid - self.mexc.ask) / self.tick

    @property
    def short_gap_ticks(self) -> float:
        """Cross-book gap (in MEXC ticks) favoring a SHORT on MEXC.

        Positive means MEXC's best bid sits above the leader's best ask —
        MEXC is expensive relative to leader, so we want to SELL MEXC and
        wait for it to retrace. Non-positive means no SHORT signal.
        """
        if not self.mexc.bid or not self.leader.ask or self.tick <= 0:
            return 0.0
        return (self.mexc.bid - self.leader.ask) / self.tick

    def _tick_signal_side(self) -> int | None:
        """Return Side.OPEN_LONG / Side.OPEN_SHORT if the tick-gap exceeds
        the configured entry_ticks threshold, else None."""
        thr = self.settings.entry_ticks
        if thr <= 0:
            return None
        lg = self.long_gap_ticks
        sg = self.short_gap_ticks
        # Pick the larger of the two (only one can meaningfully be > 0 on a
        # non-overlapping book; if both happen to cross we favor the bigger).
        if lg >= thr and lg >= sg:
            return Side.OPEN_LONG
        if sg >= thr and sg > lg:
            return Side.OPEN_SHORT
        return None

    def _pick_volume_usdt(self) -> float:
        """Draw a fresh per-trade volume from the configured [min, max] range."""
        lo = max(0.0, float(self.settings.volume_min_usdt))
        hi = max(lo, float(self.settings.volume_max_usdt))
        if hi <= lo:
            return lo
        return random.uniform(lo, hi)

    def _vol_contracts(self, volume_usdt: float | None = None) -> float:
        """Convert quote-currency notional (USDT/USDC) -> MEXC contract count.

        NB: leverage is NOT a multiplier here — the user-supplied volume IS
        the position notional in quote currency.  Leverage only affects how
        much margin MEXC locks for that notional (handled by the exchange).
        """
        if not self.mexc.mid:
            return 0.0
        notional = float(volume_usdt) if volume_usdt is not None else self._pick_volume_usdt()
        contract_value = self.mexc.mid * (self.contract.contract_size if self.contract else 1.0)
        if contract_value <= 0:
            return 0.0
        raw = notional / contract_value
        vu = self.contract.vol_unit if self.contract else 1.0
        # round down to vol_unit multiple
        n = max(1, int(raw / vu))
        # Snap to vol_scale decimals to kill float artefacts that trigger
        # MEXC code 2015 ("Price or quantity precision error").
        scale = self.contract.vol_scale if self.contract else 0
        return round(n * vu, max(0, int(scale)))

    @staticmethod
    def _decimals_of(unit: float) -> int:
        """How many decimals does this tick/vol increment have? 0.0001 -> 4,
        0.000005 -> 6, 1.0 -> 0, 10 -> 0."""
        if unit <= 0:
            return 0
        s = f"{unit:.12f}".rstrip("0").rstrip(".")
        if "." in s:
            return len(s.split(".", 1)[1])
        return 0

    def _quantize_price(self, price: float) -> float:
        """Snap a float price to the contract's tick grid AND round to the
        precision implied by the tick.  This kills float artefacts (e.g.
        0.10851999999999998 → 0.10852) that cause MEXC error 2015."""
        tick = self.tick
        if tick <= 0 or price <= 0:
            return price
        decimals = self._decimals_of(tick)
        n = round(price / tick)
        return round(n * tick, decimals)

    # ---- status reporting ----

    def _snapshot_status(self) -> EngineStatus:
        now_ms = int(time.time() * 1000)
        leader_age_ms = now_ms - self.leader.ts if self.leader.ts else 10**9
        mexc_age_ms = now_ms - self.mexc.ts if self.mexc.ts else 10**9
        st = EngineStatus(
            state=self.state.value,
            leader_name=self.settings.leader_exchange.upper(),
            leader_connected=self.leader.ts > 0,
            leader_fresh=leader_age_ms < 5000,
            mexc_connected=self.mexc.ts > 0,
            mexc_fresh=mexc_age_ms < 5000,
            contract_loaded=self.contract is not None,
            leader_mid=self.leader.mid,
            mexc_mid=self.mexc.mid,
            gap_pct=self.gap_pct,
            entry_pct=self.settings.entry_pct,
            long_gap_ticks=self.long_gap_ticks,
            short_gap_ticks=self.short_gap_ticks,
            entry_ticks=self.settings.entry_ticks,
            trades_count=self.trades_count,
            realized_pnl=self.realized_pnl,
            cooldown_left=max(0.0, self._cooldown_until - time.monotonic())
            if self.state == State.COOLDOWN else 0.0,
            why_no_entry=self._why_no_entry(),
            paper_mode=self.settings.paper_mode,
            balance_available=self._balance_available,
            balance_equity=self._balance_equity,
            balance_error=self._balance_error,
            mexc_ping_ms=self._mexc_ping_ms,
            mexc_ping_error=self._mexc_ping_error,
        )
        if self.position is not None:
            st.position_side = "LONG" if self.position.side == Side.OPEN_LONG else "SHORT"
            cs = self.contract.contract_size if self.contract else 1.0
            close_ref = self.mexc.bid if self.position.side == Side.OPEN_LONG else self.mexc.ask
            if self.position.side == Side.OPEN_LONG:
                st.position_pnl = (close_ref - self.position.entry_price) * self.position.vol_contracts * cs
            else:
                st.position_pnl = (self.position.entry_price - close_ref) * self.position.vol_contracts * cs
        return st

    def _why_no_entry(self) -> str:
        """Human-readable reason why a new position would not open right now."""
        if not self.leader.ts:
            return f"ждём первых данных от {self.settings.leader_exchange.upper()}"
        if not self.mexc.ts:
            return "ждём первых данных от MEXC"
        now_ms = int(time.time() * 1000)
        if now_ms - self.leader.ts > 5000:
            return f"{self.settings.leader_exchange.upper()} feed залип (>5с без апдейтов)"
        if now_ms - self.mexc.ts > 5000:
            return "MEXC feed залип (>5с без апдейтов)"
        if self.state == State.IN_POSITION:
            return f"уже в позиции {self._side_text()}"
        if self.state == State.COOLDOWN:
            left = max(0.0, self._cooldown_until - time.monotonic())
            return f"cooldown ещё {left:.1f}с"
        if self.settings.max_trades > 0 and self.trades_count >= self.settings.max_trades:
            return f"лимит сделок исчерпан ({self.trades_count}/{self.settings.max_trades})"
        if self.settings.max_loss_usdt > 0 and self.realized_pnl <= -self.settings.max_loss_usdt:
            return f"max loss достигнут ({self.realized_pnl:+.2f} <= -{self.settings.max_loss_usdt})"
        gap = self.gap_pct
        # Tick-based primary gate (if enabled).
        if self.settings.entry_ticks > 0:
            lg = self.long_gap_ticks
            sg = self.short_gap_ticks
            best_ticks = max(lg, sg)
            if best_ticks < self.settings.entry_ticks:
                return (
                    f"tick-gap L={lg:+.1f}t S={sg:+.1f}t < порога "
                    f"{self.settings.entry_ticks}t — ждём расширения"
                )
            if self.settings.max_gap_pct > 0 and abs(gap) > self.settings.max_gap_pct:
                return (
                    f"gap {gap:+.4f}% > max_gap ±{self.settings.max_gap_pct}% — "
                    f"фильтр аномалий"
                )
            return "готов к входу — обрабатываю сигнал"
        # Legacy pct-based path.
        if abs(gap) < self.settings.entry_pct:
            return (
                f"gap {gap:+.4f}% < порога ±{self.settings.entry_pct}% — ждём расширения"
            )
        if self.settings.max_gap_pct > 0 and abs(gap) > self.settings.max_gap_pct:
            return (
                f"gap {gap:+.4f}% > max_gap ±{self.settings.max_gap_pct}% — фильтр аномалий"
            )
        return "готов к входу — обрабатываю сигнал"

    def _side_text(self) -> str:
        if self.position is None:
            return ""
        return "LONG" if self.position.side == Side.OPEN_LONG else "SHORT"

    async def _balance_loop(self) -> None:
        """Refresh USDT futures balance every ~5s via private REST."""
        if self.client is None:
            return
        # Initial fetch (immediate) so the first status snapshot has a number.
        await self._refresh_balance(initial=True)
        try:
            while not self._stop.is_set():
                await asyncio.sleep(5.0)
                if self._stop.is_set():
                    break
                await self._refresh_balance(initial=False)
        except asyncio.CancelledError:
            return

    async def _orphan_sweeper_loop(self) -> None:
        """Aggressive background safety net: every `auto_cancel_period_sec`
        seconds list ALL open orders on EVERY account (no symbol filter)
        and cancel them.  Catches orphan LIMITs the per-trade
        cancel-after-timeout missed AND stale limits from a previous
        symbol the user switched away from.

        We do NOT skip on `_busy.locked()`: the entry submit path tracks
        its own order_id and is robust to a parallel cancel of older
        ids.  Skipping on busy is what let lingering orphans survive
        when signals fired back-to-back.

        Outer except + auto-continue so a single transient API failure
        can't silently kill the watchdog for the rest of the session.
        """
        period = max(0.5, float(self.settings.auto_cancel_period_sec))
        while not self._stop.is_set():
            try:
                await asyncio.sleep(period)
                if self._stop.is_set():
                    break
                await self.cancel_all_limits()
            except asyncio.CancelledError:
                return
            except Exception as e:  # noqa: BLE001
                self.logger.log(
                    f"orphan-LIMIT sweeper: error: {e!r} (continuing)"
                )
                await asyncio.sleep(period)

    async def _fee_monitor_loop(self) -> None:
        """Watch the symbol's maker/taker fee rate.  If MEXC bumps the fee
        above `Settings.max_maker_fee_rate` (which defaults to 0 → "only 0%
        is tolerated"), the bot:
        1. Closes all open positions MARKET (whatever-the-cost exit).
        2. Cancels every resting LIMIT (orphan sweeper final pass).
        3. Sets `_stop` so the GUI sees the engine has shut itself down.

        Scalping decorrelation trades have ~1-tick edge per fill; a single
        0.02% maker fee turns the strategy from net-positive to net-negative
        instantly, so the auto-stop here protects realised PnL.
        """
        if not self.clients:
            return
        period = max(5.0, float(self.settings.fee_monitor_period_sec))
        baseline_maker = self._baseline_maker_fee or 0.0
        try:
            while not self._stop.is_set():
                try:
                    await asyncio.sleep(period)
                except asyncio.CancelledError:
                    return
                if self._stop.is_set():
                    return
                try:
                    detail = await self.clients[0].contract_detail(self.settings.symbol)
                except MexcError as e:
                    self.logger.log(f"fee monitor: contract_detail failed: {e}")
                    continue
                except Exception as e:  # noqa: BLE001
                    self.logger.log(f"fee monitor: error: {e!r} (continuing)")
                    continue
                cur_maker = float(detail.maker_fee_rate or 0.0)
                cur_taker = float(detail.taker_fee_rate or 0.0)
                tol = float(self.settings.max_maker_fee_rate or 0.0)
                # Trigger if (a) maker exceeds user tolerance, OR
                # (b) maker rose above baseline (any change up).  Belt + braces:
                # tolerance handles "I'm OK with 0.01% maker", baseline handles
                # "any unexpected change kills the bot even if you set tol high".
                trigger = False
                reason = ""
                if cur_maker > tol + 1e-9:
                    trigger = True
                    reason = (
                        f"maker {cur_maker * 100:.4f}% > tolerance "
                        f"{tol * 100:.4f}%"
                    )
                elif cur_maker > baseline_maker + 1e-9:
                    trigger = True
                    reason = (
                        f"maker rose {baseline_maker * 100:.4f}% → "
                        f"{cur_maker * 100:.4f}% (baseline jump)"
                    )
                if not trigger:
                    continue
                self.logger.log(
                    f"!!! FEE CHANGED on {self.settings.symbol}: {reason}. "
                    f"taker={cur_taker * 100:.4f}%. Closing all positions MARKET "
                    f"and stopping bot."
                )
                # Force-close everything, MARKET, no retry.
                try:
                    async with self._busy:
                        if self.positions:
                            await self._close_all(reason="FEE", force_market=True)
                except Exception as e:  # noqa: BLE001
                    self.logger.log(f"fee monitor: emergency close failed: {e!r}")
                try:
                    cleared = await self.cancel_all_limits()
                    if cleared:
                        self.logger.log(
                            f"fee monitor: cleared {cleared} LIMIT(s)"
                        )
                except Exception as e:  # noqa: BLE001
                    self.logger.log(f"fee monitor: cancel-all error: {e!r}")
                # Signal global stop — main loop / GUI will pick it up.
                self._stop.set()
                return
        except asyncio.CancelledError:
            return

    async def _ping_loop(self) -> None:
        """Probe MEXC public endpoint every ~3s and update ping_ms."""
        if self.client is None:
            return
        await self._refresh_ping(initial=True)
        try:
            while not self._stop.is_set():
                await asyncio.sleep(3.0)
                if self._stop.is_set():
                    break
                await self._refresh_ping(initial=False)
        except asyncio.CancelledError:
            return

    async def _refresh_ping(self, *, initial: bool) -> None:
        if self.client is None:
            return
        try:
            ms = await self.client.ping()
            self._mexc_ping_ms = ms
            self._mexc_ping_error = ""
            if initial:
                self.logger.log(f"OK MEXC ping: {ms:.0f} ms")
        except MexcError as e:
            self._mexc_ping_error = str(e)
            if initial:
                self.logger.log(f"WARN MEXC ping failed: {e}")

    def _adjusted_limit_price(self, side: int, ref: float, order_type: int) -> float:
        """Pad a LIMIT/IOC-LIMIT price by `slippage_ticks` so it crosses the book.

        For BUY (open long, close short): pad UP so the limit is at/above ask.
        For SELL (open short, close long): pad DOWN so the limit is at/below bid.
        MARKET orders ignore price, return ref as-is.
        """
        if order_type == OrderType.MARKET:
            return ref
        # default 10 ticks of slippage room
        ticks = max(0, self.settings.slippage_ticks)
        delta = ticks * (self.tick or 0.0)
        if side in (Side.OPEN_LONG, Side.CLOSE_SHORT):
            return self._quantize_price(ref + delta)
        return self._quantize_price(max(ref - delta, 0.0))

    def _entry_limit_price(self, side: int, ref: float, order_type: int) -> float:
        """Compute the entry limit price for an OPEN.

        For LIMIT-CANCEL (bot's passive entry mode):
          BUY  → leader.bid - entry_edge_ticks * tick    (sit BELOW mexc.ask)
          SELL → leader.ask + entry_edge_ticks * tick    (sit ABOVE mexc.bid)
          The order is placed as a non-crossing LIMIT.  It only fills if the
          MEXC book moves into our favourable price within `entry_cancel_ms`,
          otherwise the bot explicitly cancels it.  No accidental fills at
          unfavourable prices after a gap collapse.

        For IOC-LIMIT (legacy aggressive mode):
          Use the slippage-padded price (ask+slip for BUY, bid-slip for
          SELL).  Fills whatever crosses; remainder is auto-cancelled by IOC.

        For MARKET: ignore price.
        """
        if order_type == OrderType.MARKET:
            return ref
        if self.settings.is_limit_cancel_entry:
            edge = max(0, self.settings.entry_edge_ticks) * (self.tick or 0.0)
            if side == Side.OPEN_LONG and self.leader.bid:
                return self._quantize_price(max(self.leader.bid - edge, 0.0))
            if side == Side.OPEN_SHORT and self.leader.ask:
                return self._quantize_price(self.leader.ask + edge)
        # Fallback: IOC-LIMIT / LIMIT / POST-ONLY use slippage-cap pricing.
        return self._adjusted_limit_price(side, ref, order_type)

    async def _wait_for_position(
        self,
        side: int,
        *,
        client: MexcWebClient | None = None,
        fallback_price: float,
        attempts: int = 10,
        gap: float = 0.3,
    ) -> tuple[int, float, float]:
        """Poll MEXC open_positions on the given client until a matching
        position appears.

        Returns (position_id, avg_fill_price, hold_vol). If nothing appears
        after `attempts*gap` seconds, returns (0, fallback_price, 0.0).
        """
        c = client if client is not None else self.client
        if c is None:
            return 0, fallback_price, 0.0
        wanted = 1 if side == Side.OPEN_LONG else 2
        for _ in range(max(1, attempts)):
            try:
                positions = await c.open_positions(self.settings.symbol)
            except MexcError as e:
                self.logger.log(f"MEXC: open_positions failed: {e}")
                await asyncio.sleep(gap)
                continue
            for p in positions:
                if p.position_type == wanted and p.hold_vol > 0:
                    return (
                        p.position_id,
                        (p.open_avg_price or fallback_price),
                        p.hold_vol,
                    )
            await asyncio.sleep(gap)
        return 0, fallback_price, 0.0

    async def _refresh_balance(self, *, initial: bool) -> None:
        if self.client is None:
            return
        try:
            asset = await self.client.account_asset("USDT")
            self._balance_available = asset.available
            self._balance_equity = asset.equity
            self._balance_error = ""
            if initial:
                self.logger.log(
                    f"OK MEXC balance: equity={asset.equity:.4f} USDT, "
                    f"available={asset.available:.4f} USDT"
                )
        except MexcError as e:
            self._balance_error = str(e)
            if initial:
                self.logger.log(f"WARN MEXC balance fetch failed: {e}")

    async def _status_loop(self) -> None:
        try:
            while not self._stop.is_set():
                await asyncio.sleep(0.5)
                status = self._snapshot_status()
                if self._status_cb is not None:
                    with contextlib.suppress(Exception):
                        self._status_cb(status)
                # Periodic diagnostic into the log every 10s, when state changes.
                now = time.monotonic()
                if now - self._last_diag_log > 10.0:
                    if status.why_no_entry != self._last_diag_reason:
                        self.logger.log(f"status: {status.why_no_entry}")
                        self._last_diag_reason = status.why_no_entry
                    self._last_diag_log = now
        except asyncio.CancelledError:
            return

    # ---- main loop ----

    async def _loop(self) -> None:
        try:
            while not self._stop.is_set():
                await asyncio.sleep(0.05)
                if not (self.leader.bid and self.mexc.bid):
                    continue

                if self.state == State.COOLDOWN:
                    if time.monotonic() >= self._cooldown_until:
                        self.state = State.IDLE
                        self.logger.log("cooldown finished, idle")
                    continue

                if self.state == State.IDLE:
                    await self._maybe_enter()
                elif self.state == State.IN_POSITION:
                    await self._maybe_exit()
        except asyncio.CancelledError:
            return
        except Exception as e:
            self.logger.log(f"strategy loop error: {e!r}")

    # ---- entry ----

    async def _maybe_enter(self) -> None:
        gap = self.gap_pct

        # Decide side & signal magnitude. Tick-based gate (if enabled) is
        # primary; otherwise fall back to the legacy % gate.
        signal_ticks = 0.0
        if self.settings.entry_ticks > 0:
            tick_side = self._tick_signal_side()
            if tick_side is None:
                return
            side = tick_side
            signal_ticks = (
                self.long_gap_ticks if side == Side.OPEN_LONG else self.short_gap_ticks
            )
        else:
            if abs(gap) < self.settings.entry_pct:
                return
            side = Side.OPEN_LONG if gap > 0 else Side.OPEN_SHORT

        if self.settings.max_gap_pct > 0 and abs(gap) > self.settings.max_gap_pct:
            return

        if self.settings.max_trades > 0 and self.trades_count >= self.settings.max_trades:
            return
        if self.settings.max_loss_usdt > 0 and self.realized_pnl <= -self.settings.max_loss_usdt:
            return

        async with self._busy:
            if self.state != State.IDLE:
                return

            # Snapshot signal context — used for anti-spread sanity checks before submit.
            signal_ts = time.monotonic()
            signal_mexc_mid = self.mexc.mid

            entry_ref = self.mexc.ask if side == Side.OPEN_LONG else self.mexc.bid
            leader_name = self.settings.leader_exchange.lower()
            side_txt = "LONG" if side == Side.OPEN_LONG else "SHORT"
            order_type = self.settings.order_type_code
            is_lc = self.settings.is_limit_cancel_entry
            limit_price = self._entry_limit_price(side, entry_ref, order_type)

            # Log the signal once (volume range — actual per-account amount drawn below).
            vol_range = (
                f"vol={self.settings.volume_min_usdt:.2f}USDT (fixed)"
                if self.settings.volume_min_usdt == self.settings.volume_max_usdt
                else (
                    f"vol={self.settings.volume_min_usdt:.2f}-"
                    f"{self.settings.volume_max_usdt:.2f}USDT random"
                )
            )
            if self.settings.entry_ticks > 0:
                self.logger.log(
                    f"signal: {side_txt} tick-gap={signal_ticks:+.1f}t "
                    f"(thr={self.settings.entry_ticks}t) "
                    f"{leader_name} bid/ask={self.leader.bid:.6f}/{self.leader.ask:.6f} "
                    f"mexc bid/ask={self.mexc.bid:.6f}/{self.mexc.ask:.6f} "
                    f"gap%={gap:+.4f} {vol_range}"
                )
            else:
                self.logger.log(
                    f"signal: gap={gap:+.4f}% {leader_name}={self.leader.mid:.6f} "
                    f"mexc={self.mexc.mid:.6f} -> {side_txt} {vol_range}"
                )

            # Pre-submit diagnostic — exposes the limit price vs the MEXC book.
            if order_type != OrderType.MARKET:
                if is_lc:
                    if side == Side.OPEN_LONG:
                        room = (self.mexc.ask - limit_price) / max(self.tick, 1e-12)
                    else:
                        room = (limit_price - self.mexc.bid) / max(self.tick, 1e-12)
                    self.logger.log(
                        f"entry plan: {side_txt} LIMIT-CANCEL "
                        f"limit={limit_price:.6f} (favourable, {room:+.1f}t inside book) "
                        f"mexc bid/ask={self.mexc.bid:.6f}/{self.mexc.ask:.6f} "
                        f"leader bid/ask={self.leader.bid:.6f}/{self.leader.ask:.6f} "
                        f"edge={self.settings.entry_edge_ticks}t "
                        f"timeout={self.settings.entry_cancel_ms}ms"
                    )
                else:
                    will_cross = (
                        (side == Side.OPEN_LONG and limit_price >= (self.mexc.ask or 0.0))
                        or (
                            side == Side.OPEN_SHORT
                            and limit_price <= (self.mexc.bid or 0.0)
                        )
                    )
                    self.logger.log(
                        f"entry plan: {side_txt} {self.settings.order_type} "
                        f"limit={limit_price:.6f} "
                        f"mexc bid/ask={self.mexc.bid:.6f}/{self.mexc.ask:.6f} "
                        f"slippage={self.settings.slippage_ticks}t "
                        f"will_cross={'YES' if will_cross else 'NO'}"
                    )

            # ---- paper mode (no live clients) ----
            if self.settings.paper_mode or not self.clients:
                vol_usdt = self._pick_volume_usdt()
                vol = self._vol_contracts(vol_usdt)
                if vol <= 0:
                    return
                self.positions[0] = OpenPosition(
                    side=side,
                    vol_contracts=vol,
                    entry_price=entry_ref,
                    binance_extreme=self.leader.mid,
                    position_id=0,
                    client_idx=0,
                    volume_usdt=vol_usdt,
                    entry_gap_pct=abs(gap),
                    armed=not self.settings.arm_after_convergence,
                )
                self.state = State.IN_POSITION
                self.trades_count += 1
                self.logger.log(
                    f"trade #{self.trades_count} OPEN[paper] {side_txt} "
                    f"@ {entry_ref:.6f} vol={vol} (~{vol_usdt:.2f} USDT)"
                )
                await self._post_fill_sanity()
                return

            # ---- live mode (one or more accounts) ----
            # Anti-spread MEXC drift check (single, before fan-out — the
            # picture is the same for all accounts).
            if self.settings.max_mexc_drift_ticks > 0 and self.tick > 0:
                cur_mid = self.mexc.mid or signal_mexc_mid
                drift_ticks = abs(cur_mid - signal_mexc_mid) / self.tick
                if drift_ticks > self.settings.max_mexc_drift_ticks:
                    self.logger.log(
                        f"SKIP entry: MEXC mid drifted "
                        f"{drift_ticks:.1f}t > limit "
                        f"{self.settings.max_mexc_drift_ticks}t "
                        f"(signal mid={signal_mexc_mid:.6f}, now={cur_mid:.6f})"
                    )
                    return

            timeout_s = (
                max(0.05, self.settings.entry_cancel_ms / 1000.0)
                if is_lc
                else 1.5
            )
            step = 0.05
            attempts = max(1, int(timeout_s / step))

            async def _submit_one(idx: int, c: MexcWebClient) -> tuple[int, OpenPosition | None]:
                vol_usdt = self._pick_volume_usdt()
                vol = self._vol_contracts(vol_usdt)
                if vol <= 0:
                    self.logger.log(
                        f"MEXC[{idx}]: vol=0 — skipping (vol_usdt={vol_usdt:.2f})"
                    )
                    return idx, None
                try:
                    resp = await c.submit_order(
                        symbol=self.settings.symbol,
                        side=side,
                        vol=vol,
                        price=limit_price,
                        leverage=self.settings.leverage,
                        order_type=order_type,
                        open_type=self.settings.open_type_code,
                    )
                    self.logger.log(
                        f"MEXC[{idx}] order resp: {resp} "
                        f"(vol_usdt={vol_usdt:.2f}, contracts={vol})"
                    )
                except MexcError as e:
                    self.logger.log(f"MEXC[{idx}]: order submit failed: {e}")
                    return idx, None

                order_id = 0
                try:
                    order_id = int((resp or {}).get("data") or 0)
                except (TypeError, ValueError):
                    order_id = 0

                position_id, fill_price, hold_vol = await self._wait_for_position(
                    side, client=c, fallback_price=entry_ref,
                    attempts=attempts, gap=step,
                )

                # LIMIT-CANCEL: ALWAYS attempt cancel after the timeout window,
                # regardless of fill state.  Idempotent — MEXC returns an error
                # for already-fully-filled orders which we silently swallow.
                # This guarantees:
                #   * unfilled  → cancel removes the resting LIMIT (exact case
                #     the user just complained about);
                #   * partially filled → cancel kills the unfilled remainder
                #     so it doesn't sit in the book waiting for a worse price;
                #   * fully filled → cancel is a no-op, no harm done.
                cancel_ok = False
                cancel_resp: dict | None = None
                cancel_err: str | None = None
                if is_lc and order_id:
                    try:
                        cancel_resp = await c.cancel_order(order_id)
                        cancel_ok = bool((cancel_resp or {}).get("success"))
                    except MexcError as e:
                        cancel_err = str(e)

                if position_id == 0:
                    if is_lc and order_id:
                        if cancel_ok:
                            self.logger.log(
                                f"MEXC[{idx}]: LIMIT not filled in "
                                f"{self.settings.entry_cancel_ms}ms — cancelled cleanly. "
                                f"cancel resp: {cancel_resp}"
                            )
                        else:
                            self.logger.log(
                                f"MEXC[{idx}]: LIMIT not filled in "
                                f"{self.settings.entry_cancel_ms}ms — cancel did NOT confirm. "
                                f"resp={cancel_resp} err={cancel_err}"
                            )
                    else:
                        self.logger.log(
                            f"MEXC[{idx}]: ABORT — order accepted but no position "
                            f"appeared in {timeout_s*1000:.0f}ms"
                        )
                    return idx, None

                fill_vol = hold_vol if hold_vol > 0 else vol
                if hold_vol > 0 and hold_vol + 1e-9 < vol:
                    tail_msg = ""
                    if is_lc:
                        tail_msg = (
                            " (remaining LIMIT cancelled)" if cancel_ok
                            else " (cancel attempt did NOT confirm — check MEXC UI!)"
                        )
                    self.logger.log(
                        f"MEXC[{idx}]: PARTIAL FILL — wanted {vol}, got {hold_vol}"
                        f"{tail_msg}"
                    )
                return idx, OpenPosition(
                    side=side,
                    vol_contracts=fill_vol,
                    entry_price=fill_price,
                    binance_extreme=self.leader.mid,
                    position_id=position_id,
                    client_idx=idx,
                    volume_usdt=vol_usdt,
                    entry_gap_pct=abs(gap),
                    armed=not self.settings.arm_after_convergence,
                )

            submit_ts = time.monotonic()
            results = await asyncio.gather(
                *(_submit_one(i, c) for i, c in enumerate(self.clients))
            )
            fill_ts = time.monotonic()

            filled: dict[int, OpenPosition] = {
                idx: pos for idx, pos in results if pos is not None
            }

            if not filled:
                self.logger.log(
                    f"ABORT entry: 0/{len(self.clients)} accounts filled. "
                    f"latency signal→submit="
                    f"{((submit_ts - signal_ts) * 1000):.0f}ms, "
                    f"submit→check={((fill_ts - submit_ts) * 1000):.0f}ms"
                )
                self.state = State.COOLDOWN
                short_cd = min(0.3, max(0.0, self.settings.cooldown_sec))
                self._cooldown_until = time.monotonic() + short_cd
                return

            self.positions = filled
            self.state = State.IN_POSITION
            self.trades_count += 1  # count the trade event (across all accounts)
            for idx, pos in filled.items():
                self.logger.log(
                    f"trade #{self.trades_count} OPEN[{idx}] {side_txt} "
                    f"@ {pos.entry_price:.6f} vol={pos.vol_contracts} "
                    f"(~{pos.volume_usdt:.2f} USDT) pos_id={pos.position_id}"
                )
            self.logger.log(
                f"latency: signal→submit="
                f"{((submit_ts - signal_ts) * 1000):.0f}ms, "
                f"submit→fill={((fill_ts - submit_ts) * 1000):.0f}ms "
                f"({len(filled)}/{len(self.clients)} accounts filled)"
            )

            # --- post-fill sanity check ---
            await self._post_fill_sanity()

    async def _post_fill_sanity(self) -> None:
        if not self.positions:
            return
        wait_ms = max(0, self.settings.post_fill_check_ms)
        if wait_ms <= 0:
            return
        await asyncio.sleep(wait_ms / 1000.0)
        if not self.positions:
            return  # already closed by something else
        first = next(iter(self.positions.values()))
        gap = self.gap_pct
        bad = (first.side == Side.OPEN_LONG and gap <= 0.0) or (
            first.side == Side.OPEN_SHORT and gap >= 0.0
        )
        if not bad:
            return
        self.logger.log(
            f"ABORT: gap collapsed during entry latency "
            f"(now {gap:+.4f}%, waited {wait_ms}ms) — закрываем все позиции MARKET-ом."
        )
        await self._close_all(reason="ABORT", force_market=True)

    # ---- exit ----

    async def _maybe_exit(self) -> None:
        if not self.positions:
            return
        # All positions share the same side and were opened on the same
        # signal — use the first one's entry context for trigger checks.
        pos = next(iter(self.positions.values()))

        # ---- ARM-AFTER-CONVERGENCE ----
        # While the gap is still wider than `entry_gap * arm_gap_factor`, the
        # position is "unarmed": SL-tick and TP-revert are suppressed.  We
        # still check emergency stops below (sl_pct, sl_usdt, convergence_exit_ticks,
        # max-loss, gap-flip ABORT).  Once armed, we stay armed for the
        # remainder of the trade — gap re-widening doesn't disarm us.
        if self.settings.arm_after_convergence and not pos.armed:
            entry_g = pos.entry_gap_pct or 0.0
            factor = float(self.settings.arm_gap_factor or 0.0)
            arm_threshold = entry_g * factor
            cur_gap = abs(self.gap_pct)
            if entry_g > 0.0 and cur_gap <= arm_threshold:
                for p in self.positions.values():
                    p.armed = True
                self.logger.log(
                    f"trade #{self.trades_count} ARMED — gap converged "
                    f"{entry_g:.4f}% → {cur_gap:.4f}% (≤ {arm_threshold:.4f}%); "
                    f"SL-ticks & TP-revert активированы"
                )

        # Stop loss check on MEXC adverse move (in ticks).
        sl_distance = self.settings.sl_ticks * self.tick
        if pos.side == Side.OPEN_LONG:
            adverse = pos.entry_price - self.mexc.bid
        else:
            adverse = self.mexc.ask - pos.entry_price
        sl_hit = pos.armed and sl_distance > 0 and adverse >= sl_distance

        # Stop loss by absolute PnL (USDT) and / or percent of notional.
        # Aggregates across ALL accounts so a small loss on a tiny account
        # plus a big loss on a fat account triggers the same way as one
        # big account losing the whole amount.  Whichever fires first wins.
        sl_pct_hit = False
        sl_usdt_hit = False
        sl_pct = float(self.settings.sl_pct or 0.0)
        sl_usdt = float(self.settings.sl_usdt or 0.0)
        if (sl_pct > 0.0 or sl_usdt > 0.0) and self.positions:
            cs = self.contract.contract_size if self.contract else 1.0
            total_pnl = 0.0
            total_notional = 0.0
            for p in self.positions.values():
                exit_ref = self.mexc.bid if p.side == Side.OPEN_LONG else self.mexc.ask
                if not exit_ref:
                    continue
                if p.side == Side.OPEN_LONG:
                    total_pnl += (exit_ref - p.entry_price) * p.vol_contracts * cs
                else:
                    total_pnl += (p.entry_price - exit_ref) * p.vol_contracts * cs
                total_notional += p.entry_price * p.vol_contracts * cs
            if sl_usdt > 0.0 and (-total_pnl) >= sl_usdt:
                sl_usdt_hit = True
            if sl_pct > 0.0 and total_notional > 0.0:
                pct = (-total_pnl) / total_notional * 100.0
                if pct >= sl_pct:
                    sl_pct_hit = True

        # TP: leader retraced from extreme by exit_revert_ticks ticks.
        # Gated on `armed` so we don't TP-out while the gap is still wide:
        # if Binance briefly dips back to the entry mid while MEXC hasn't
        # caught up yet, the position is still "in the money" arbitrage-wise.
        revert_distance = self.settings.exit_revert_ticks * self.tick
        if pos.side == Side.OPEN_LONG:
            revert = pos.binance_extreme - self.leader.mid
        else:
            revert = self.leader.mid - pos.binance_extreme
        tp_hit = pos.armed and revert_distance > 0 and revert >= revert_distance

        # Convergence TP.
        conv_hit = False
        if self.settings.convergence_exit_ticks > 0 and self.tick > 0:
            conv_distance = self.settings.convergence_exit_ticks * self.tick
            if pos.side == Side.OPEN_LONG:
                gap_abs = self.leader.mid - self.mexc.mid
            else:
                gap_abs = self.mexc.mid - self.leader.mid
            conv_hit = gap_abs <= conv_distance

        if not (sl_hit or sl_pct_hit or sl_usdt_hit or tp_hit or conv_hit):
            return

        if conv_hit:
            reason = "CONV"
        elif tp_hit:
            reason = "TP"
        elif sl_usdt_hit:
            reason = "SL$"
        elif sl_pct_hit:
            reason = "SL%"
        else:
            reason = "SL"

        async with self._busy:
            if self.state != State.IN_POSITION or not self.positions:
                return
            await self._close_all(reason=reason, force_market=False)

    async def _close_all(self, *, reason: str, force_market: bool) -> None:
        """Close every open position across all accounts.  `force_market=True`
        always uses MARKET (used by ABORT path); otherwise the configured
        `close_order_type` is used."""
        items = list(self.positions.items())
        if not items:
            return

        if force_market:
            close_order_type = OrderType.MARKET
        else:
            close_order_type = self.settings.close_order_type_code

        first_side = items[0][1].side
        side_txt = "LONG" if first_side == Side.OPEN_LONG else "SHORT"
        close_ref_disp = self.mexc.bid if first_side == Side.OPEN_LONG else self.mexc.ask

        async def _close_one(idx: int, p: OpenPosition) -> tuple[int, float | None]:
            close_side = (
                Side.CLOSE_LONG if p.side == Side.OPEN_LONG else Side.CLOSE_SHORT
            )
            close_ref = self.mexc.bid if p.side == Side.OPEN_LONG else self.mexc.ask
            cs = self.contract.contract_size if self.contract else 1.0

            if self.settings.paper_mode or idx >= len(self.clients):
                if p.side == Side.OPEN_LONG:
                    pnl = (close_ref - p.entry_price) * p.vol_contracts * cs
                else:
                    pnl = (p.entry_price - close_ref) * p.vol_contracts * cs
                return idx, pnl

            c = self.clients[idx]
            close_limit_price = self._adjusted_limit_price(
                close_side, close_ref, close_order_type
            )
            position_id = p.position_id
            if position_id == 0:
                try:
                    ps = await c.open_positions(self.settings.symbol)
                    wanted = 1 if p.side == Side.OPEN_LONG else 2
                    for q in ps:
                        if q.position_type == wanted and q.hold_vol > 0:
                            position_id = q.position_id
                            break
                except MexcError as e:
                    self.logger.log(
                        f"MEXC[{idx}]: open_positions (close lookup) failed: {e}"
                    )
            if position_id == 0:
                self.logger.log(
                    f"MEXC[{idx}]: cannot close — no position on exchange. Skipping."
                )
                return idx, None
            try:
                resp = await c.close_position(
                    symbol=self.settings.symbol,
                    side=close_side,
                    vol=p.vol_contracts,
                    position_id=position_id,
                    leverage=self.settings.leverage,
                    open_type=self.settings.open_type_code,
                    order_type=close_order_type,
                    price=close_limit_price,
                )
                self.logger.log(f"MEXC[{idx}] {reason}-close resp: {resp}")
            except MexcError as e:
                self.logger.log(f"MEXC[{idx}]: {reason}-close failed: {e}")
                return idx, None
            if p.side == Side.OPEN_LONG:
                pnl = (close_ref - p.entry_price) * p.vol_contracts * cs
            else:
                pnl = (p.entry_price - close_ref) * p.vol_contracts * cs
            return idx, pnl

        results = await asyncio.gather(*(_close_one(i, p) for i, p in items))
        success = sum(1 for _, r in results if r is not None)
        total_pnl = sum(r for _, r in results if r is not None)

        self.realized_pnl += total_pnl
        # NB: trades_count was incremented at OPEN time so we don't double-count here.
        self.logger.log(
            f"trade #{self.trades_count} CLOSE {reason} {side_txt} "
            f"({success}/{len(items)} accts) @ {close_ref_disp:.6f} "
            f"pnl_total={total_pnl:+.4f} USDT "
            f"(cum PnL={self.realized_pnl:+.4f})"
        )
        self.positions = {}
        self.state = State.COOLDOWN
        self._cooldown_until = time.monotonic() + max(0.0, self.settings.cooldown_sec)
