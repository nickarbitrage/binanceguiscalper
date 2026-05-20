"""Bot configuration / runtime settings.

Supports up to 5 simultaneous trading pairs ("multi-symbol mode").
The first symbol is represented by the flat fields on `Settings`; any
ADDITIONAL symbols (2..5) live in `Settings.symbol_configs` as
`SymbolConfig` entries that override the same per-symbol fields.

Globals (UIDs, proxy, paper_mode, fee_monitor, orphan-sweeper period) are
SHARED across all symbols and live only on `Settings`.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path

from rascor.utils.proxy import build_proxy_url

SETTINGS_PATH = Path.home() / ".rascor" / "settings.json"

# Maximum number of additional symbols beyond the primary one.  4 extra
# + 1 primary = 5 total.  Going higher requires a per-account rate-limiter;
# at 5 symbols the bot is well below MEXC's per-account rate limits.
MAX_EXTRA_SYMBOLS: int = 4


# The fields below are *per-symbol*: each trading pair can have its own
# value.  Everything not listed here is global (shared across all symbols).
SYMBOL_FIELDS: tuple[str, ...] = (
    "symbol",
    "leader_exchange",
    "volume_min_usdt",
    "volume_max_usdt",
    "leverage",
    "entry_ticks",
    "entry_pct",
    "exit_revert_ticks",
    "convergence_exit_ticks",
    "max_gap_pct",
    "sl_ticks",
    "sl_pct",
    "sl_usdt",
    "cooldown_sec",
    "max_loss_usdt",
    "max_trades",
    "order_type",
    "close_order_type",
    "open_type",
    "slippage_ticks",
    "max_signal_age_ms",
    "max_mexc_drift_ticks",
    "entry_edge_ticks",
    "entry_cancel_ms",
    "post_fill_check_ms",
    "arm_after_convergence",
    "arm_gap_factor",
)


@dataclass
class SymbolConfig:
    """Per-symbol overrides used for symbols 2..N (the primary symbol uses
    the flat fields on `Settings` itself).

    Every per-symbol field from `Settings` is mirrored here with the SAME
    default values so a freshly-added second symbol gets sensible defaults.
    """
    enabled: bool = True

    symbol: str = "UNI_USDT"
    leader_exchange: str = "BYBIT"

    volume_min_usdt: float = 30.0
    volume_max_usdt: float = 30.0
    leverage: int = 20

    entry_ticks: int = 0
    entry_pct: float = 0.03
    exit_revert_ticks: int = 1
    convergence_exit_ticks: int = 0
    max_gap_pct: float = 2.7
    sl_ticks: int = 2
    sl_pct: float = 0.0
    sl_usdt: float = 0.0
    cooldown_sec: float = 3.0
    max_loss_usdt: float = 0.0
    max_trades: int = 0

    order_type: str = "LIMIT-CANCEL"
    close_order_type: str = "MARKET"
    open_type: str = "ISOLATED"
    slippage_ticks: int = 2

    max_signal_age_ms: int = 0
    max_mexc_drift_ticks: int = 2
    entry_edge_ticks: int = 1
    entry_cancel_ms: int = 500
    post_fill_check_ms: int = 0

    arm_after_convergence: bool = True
    arm_gap_factor: float = 0.5


@dataclass
class Settings:
    # Account — list of MEXC u_id cookie values (one per account).  Each entry
    # is a separate logged-in mexc.com session; the bot opens / closes the
    # same trade in parallel on every account in this list.  GLOBAL (every
    # symbol trades on every UID).
    uids: list[str] = field(default_factory=list)

    # ---- primary symbol (symbol #1) -- per-symbol fields, see SYMBOL_FIELDS ----

    # Pair
    symbol: str = "UNI_USDT"  # MEXC futures symbol (UNDERSCORE)
    leader_exchange: str = "BYBIT"  # BYBIT or BINANCE — exchange we treat as the leader

    # Sizing — random uniform spread between min and max for every entry on
    # every account.  Set min == max for a fixed size.  Volume is the *notional*
    # in quote currency (USDT/USDC); leverage no longer multiplies it.
    volume_min_usdt: float = 30.0
    volume_max_usdt: float = 30.0
    leverage: int = 20

    # Strategy thresholds
    # Optional tick-based entry gate (cross-book). If entry_ticks > 0 this
    # takes precedence over the percentage threshold below:
    #   LONG  when (leader.bid - mexc.ask) >= entry_ticks * tick
    #   SHORT when (mexc.bid  - leader.ask) >= entry_ticks * tick
    # Default 0 (disabled) — primary trigger is entry_pct (%).
    entry_ticks: int = 0
    entry_pct: float = 0.03            # Вход от (%): main trigger when entry_ticks=0
    exit_revert_ticks: int = 1         # Выход: откат лидера (тиков)
    # Convergence exit (OPTIONAL, off by default): close when the leader-vs-MEXC
    # gap has shrunk to this many ticks or fewer. 0 = disabled. The primary
    # exit is `exit_revert_ticks` (leader-retracement TP).
    convergence_exit_ticks: int = 0
    max_gap_pct: float = 2.7           # Макс. разрыв (%, 0=off) — anomaly filter
    sl_ticks: int = 2                  # Стоп-лосс (тиков)
    # Auto stop-loss in PERCENT of position notional.  E.g. 0.5 = close when
    # unrealized PnL ≤ -0.5% of the position's quote-currency notional.
    # 0 = disabled.  Works in parallel with sl_ticks; whichever fires first
    # closes the position.
    sl_pct: float = 0.0
    # Auto stop-loss in absolute QUOTE currency (USDT/USDC).  E.g. 2.0 =
    # close when unrealized PnL ≤ -2.00 USDT for a single account.  0 = off.
    sl_usdt: float = 0.0
    cooldown_sec: float = 3.0          # Cooldown after each trade
    max_loss_usdt: float = 0.0         # 0 = off
    max_trades: int = 0                # 0 = off

    # Order params
    # LIMIT-CANCEL = passive limit at favorable price + auto-cancel after
    # `entry_cancel_ms` if not filled (the bot's own logic, MEXC sees plain
    # LIMIT).  IOC-LIMIT / MARKET / LIMIT / POST-ONLY / FOK all map directly
    # to MEXC native types.
    order_type: str = "LIMIT-CANCEL"
    # Order type used when closing a position. Default MARKET for fastest
    # exit once any TP/SL/convergence trigger fires.
    close_order_type: str = "MARKET"
    open_type: str = "ISOLATED"        # ISOLATED | CROSS
    # Number of ticks to "deepen" a LIMIT/IOC-LIMIT price by so it crosses the
    # book and actually fills. Acts as a hard slippage cap for IOC-LIMIT
    # (protected market). Ignored for MARKET orders.
    slippage_ticks: int = 2

    # Anti-spread / protected-market extras
    # If >0, refuse to submit an entry if the signal is older than this many
    # milliseconds (stale signal filter).  0 = disabled (default).
    max_signal_age_ms: int = 0
    # If >0, refuse to submit an entry if MEXC mid has drifted more than this
    # many ticks from the mid that was used to compute the signal.
    max_mexc_drift_ticks: int = 2
    # For LIMIT-CANCEL entries: anchor the favorable price to the leader's
    # opposite-side quote.  BUY uses `leader.bid - entry_edge_ticks * tick`,
    # SELL uses `leader.ask + entry_edge_ticks * tick`.  Larger value = more
    # conservative (only fills if there's at least N ticks of edge left).
    entry_edge_ticks: int = 1
    # For LIMIT-CANCEL entries: poll for fill this many milliseconds, then
    # cancel the LIMIT explicitly if no position appeared.
    entry_cancel_ms: int = 500

    # ---- Global (shared across all symbols) ----
    # Background safety-net: every N seconds the bot fetches all open orders
    # for the active symbol on every account and cancels them.  Catches
    # orphan LIMITs that the per-trade cancel-after-timeout might have
    # missed due to a network glitch / race.  0 = disabled.  GLOBAL.
    auto_cancel_period_sec: float = 2.0

    # Post-fill sanity check: after a successful OPEN, wait this many ms and
    # verify the gap didn't collapse/flip during the submit→fill round-trip.
    # If the gap reversed we close the fresh position immediately (MARKET).
    # 0 = disabled (default).
    post_fill_check_ms: int = 0

    # ---- ARM-AFTER-CONVERGENCE ---- (per-symbol)
    # While the leader-vs-MEXC gap is still wider than `entry_gap * arm_gap_factor`
    # the position is considered "unarmed": tick-based SL (`sl_ticks`) and the
    # leader-revert TP (`exit_revert_ticks`) are SUPPRESSED.  This prevents the
    # bot from bailing on a 1-tick MEXC wiggle while there is still real
    # decorrelation left to harvest.  Emergency stops (`sl_pct`, `sl_usdt`,
    # `convergence_exit_ticks`, max-loss, gap-flip ABORT) always work.
    # Default ON because most "trade closes immediately for -1 tick" complaints
    # come from this being off.
    arm_after_convergence: bool = True
    # Fraction of the entry-time gap below which the position becomes "armed".
    # 0.5 = arm when current gap has shrunk to half of entry gap. 0 = arm
    # immediately (legacy behaviour).
    arm_gap_factor: float = 0.5

    # ---- FEE MONITOR ---- (global — applies to every symbol's contract_detail)
    # Periodically poll MEXC `contract_detail` and watch makerFeeRate /
    # takerFeeRate.  If maker fee rises above this threshold (default 0 means
    # "only tolerate 0% maker, anything above kills the bot"), close all
    # positions MARKET and stop the engine.  Scalping with a non-zero maker
    # fee is usually unprofitable, so this is a safety net for the case
    # where MEXC removes a zero-fee promo from a symbol mid-session.
    fee_monitor_enabled: bool = True
    fee_monitor_period_sec: float = 60.0
    # Maximum tolerable maker fee rate (decimal, e.g. 0.0 = "must be exactly 0",
    # 0.0001 = "tolerate up to 0.01%").
    max_maker_fee_rate: float = 0.0

    # ---- Modes (global) ----
    paper_mode: bool = True            # Default ON for safety

    # ---- Proxy (HTTP / SOCKS5) (global) ----
    use_proxy: bool = False
    proxy_type: str = "HTTP"           # HTTP | SOCKS5
    proxy_host: str = ""
    proxy_port: str = ""
    proxy_user: str = ""
    proxy_pass: str = ""

    # ---- Extra symbols (symbol #2 .. #N) ----
    # Each entry overrides every per-symbol field from this `Settings`.
    # Up to MAX_EXTRA_SYMBOLS additional pairs may be added.
    symbol_configs: list[SymbolConfig] = field(default_factory=list)

    @property
    def proxy_url(self) -> str | None:
        if not self.use_proxy or not self.proxy_host:
            return None
        scheme = "socks5" if self.proxy_type.upper() == "SOCKS5" else "http"
        return build_proxy_url(
            scheme=scheme,
            host=self.proxy_host,
            port=self.proxy_port,
            user=self.proxy_user,
            password=self.proxy_pass,
        )

    _ORDER_TYPE_CODES = {
        "LIMIT": 1,
        "LIMIT-CANCEL": 1,    # bot wraps LIMIT with poll+cancel timeout
        "POST-ONLY": 2,
        "IOC-LIMIT": 3,
        "FOK": 4,
        "MARKET": 5,
    }

    @property
    def order_type_code(self) -> int:
        # MEXC futures order type codes:
        # 1: limit, 2: post-only, 3: IOC, 4: FOK, 5: market, 6: convert market price to current
        return self._ORDER_TYPE_CODES.get(self.order_type.upper(), 1)

    @property
    def is_limit_cancel_entry(self) -> bool:
        return self.order_type.upper() == "LIMIT-CANCEL"

    @property
    def close_order_type_code(self) -> int:
        return self._ORDER_TYPE_CODES.get(self.close_order_type.upper(), 5)

    @property
    def open_type_code(self) -> int:
        return 1 if self.open_type.upper() == "ISOLATED" else 2

    # ---- back-compat / convenience accessors ----

    @property
    def uid(self) -> str:
        """First UID from the list, or empty if none.  Kept for legacy callers."""
        return self.uids[0] if self.uids else ""

    @property
    def volume_usdt(self) -> float:
        """Mean of [min, max] — used only as a coarse display value (e.g. log
        line at startup).  Real volume per trade is drawn fresh from the range.
        """
        return (self.volume_min_usdt + self.volume_max_usdt) / 2.0

    # ---- multi-symbol helpers ----

    def primary_as_symbol_config(self) -> SymbolConfig:
        """Return symbol #1 (the flat fields of this Settings) as a SymbolConfig.

        Useful for GUI code that wants to treat every symbol uniformly.
        """
        kwargs = {f: getattr(self, f) for f in SYMBOL_FIELDS}
        return SymbolConfig(enabled=True, **kwargs)

    def with_symbol_overrides(self, sc: SymbolConfig) -> Settings:
        """Return a NEW Settings whose per-symbol fields come from `sc`.

        Global fields (UIDs, proxy, paper, fee_monitor, sweeper period,
        post_fill_check_ms) are inherited from `self`.  The new Settings'
        `symbol_configs` is cleared so each engine sees only its own pair.
        """
        return replace(
            self,
            symbol_configs=[],
            **{f: getattr(sc, f) for f in SYMBOL_FIELDS},
        )

    def iter_engine_settings(self) -> list[Settings]:
        """Return one fully-materialised Settings per ENABLED symbol.

        Index 0 is the primary symbol; the rest come from `symbol_configs`
        (only those with `enabled=True`).  Use this from the engine
        manager to spawn one StrategyEngine per pair.
        """
        result: list[Settings] = [replace(self, symbol_configs=[])]
        for sc in self.symbol_configs:
            if not sc.enabled:
                continue
            result.append(self.with_symbol_overrides(sc))
        return result

    # ---- persistence ----

    def save(self, path: Path | None = None) -> None:
        path = path or SETTINGS_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        d = asdict(self)
        # Don't persist UIDs to disk — they're sensitive credentials.
        d["uids"] = []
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
        # ---- migration: old single-UID field -> list ----
        if "uids" not in data and "uid" in data:
            old_uid = str(data.pop("uid") or "").strip()
            data["uids"] = [old_uid] if old_uid else []
        elif "uid" in data:
            data.pop("uid", None)
        # ---- migration: single volume -> min/max range ----
        if (
            "volume_min_usdt" not in data
            and "volume_max_usdt" not in data
            and "volume_usdt" in data
        ):
            old_vol = float(data.pop("volume_usdt") or 0.0)
            data["volume_min_usdt"] = old_vol
            data["volume_max_usdt"] = old_vol
        else:
            data.pop("volume_usdt", None)
        # ---- migration: pre-LIMIT-CANCEL settings.json ----
        if (
            "entry_cancel_ms" not in data
            and str(data.get("order_type", "")).upper() == "IOC-LIMIT"
        ):
            data["order_type"] = "LIMIT-CANCEL"
        # ---- migration: symbol_configs list (v1.0.14 added multi-symbol) ----
        raw_extras = data.pop("symbol_configs", None) or []
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        s = cls(**valid)
        extras: list[SymbolConfig] = []
        for entry in raw_extras:
            if not isinstance(entry, dict):
                continue
            entry_clean = {
                k: v for k, v in entry.items()
                if k in {f.name for f in fields(SymbolConfig)}
            }
            try:
                extras.append(SymbolConfig(**entry_clean))
            except TypeError:
                # Skip malformed entries rather than refusing to load.
                continue
        s.symbol_configs = extras
        return s
