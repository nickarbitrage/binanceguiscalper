"""Fetch and intersect futures symbol lists from MEXC, Bybit, and Binance.

* MEXC contract symbols look like ``BTC_USDT``.
* Bybit linear symbols look like ``BTCUSDT``.
* Binance USD-M futures symbols look like ``BTCUSDT``.

We normalise by stripping ``_`` and intersect on the resulting base+quote
string. The returned list is in MEXC format (with underscore) since that is
what the user types in the GUI / sends to the MEXC trading endpoint.

Low-priced meme coins on Bybit / Binance are listed with a price-scaling
prefix (``1000PEPEUSDT`` = 1 contract is 1000 PEPE).  MEXC lists them
without the prefix (``PEPE_USDT``).  To match across venues we expose both
the native symbol and an automatic price-scale factor so the feeds can
divide the leader's bid/ask back to per-unit terms before comparing with
MEXC.
"""
from __future__ import annotations

import asyncio
import re

from rascor.utils.proxy import open_aiohttp_session

MEXC_DETAIL = "https://contract.mexc.com/api/v1/contract/detail"
BYBIT_INSTRUMENTS = "https://api.bybit.com/v5/market/instruments-info"
BINANCE_EXCHANGE_INFO = "https://fapi.binance.com/fapi/v1/exchangeInfo"

# Maps our normalised ``BASE_QUOTE`` form (e.g. ``BTC_USDC``) to the actual
# native symbol on each exchange (e.g. Bybit ``BTCPERP``, Binance ``BTCUSDC``).
# Populated by the fetch_*_symbols() functions; consumed by the WS feeds.
_BYBIT_SYMBOL_MAP: dict[str, str] = {}
_BINANCE_SYMBOL_MAP: dict[str, str] = {}

# Parallel maps keeping the price scale for each normalised symbol.
# 1.0 for normal pairs, 1000.0 for ``1000PEPEUSDT`` style listings, etc.
_BYBIT_PRICE_SCALE: dict[str, float] = {}
_BINANCE_PRICE_SCALE: dict[str, float] = {}

# Matches ``1000PEPE`` / ``10000SATS`` style prefixed bases.  Group 1 captures
# the multiplier digits (always ``1`` followed by one or more zeros), group 2
# captures the un-prefixed base coin.
_PREFIX_RE = re.compile(r"^(10+)([A-Z][A-Z0-9]*)$")

# Fallback list of well-known low-priced coins that are listed with a price
# multiplier on Binance/Bybit but plain on MEXC.  Used if the symbol map has
# not been populated yet (user hasn't clicked "Refresh symbols" on startup).
# Format: ``{normalised_base: (native_prefix, scale)}``.  Quote is preserved.
_KNOWN_PREFIXED: dict[str, tuple[str, float]] = {
    "PEPE": ("1000PEPE", 1000.0),
    "SHIB": ("1000SHIB", 1000.0),
    "BONK": ("1000BONK", 1000.0),
    "FLOKI": ("1000FLOKI", 1000.0),
    "RATS": ("1000RATS", 1000.0),
    "LUNC": ("1000LUNC", 1000.0),
    "XEC": ("1000XEC", 1000.0),
    "SATS": ("1000SATS", 1000.0),
    "CAT": ("1000CAT", 1000.0),
    "CHEEMS": ("1000CHEEMS", 1000.0),
    "WHY": ("1000WHY", 1000.0),
    "MOG": ("1000MOG", 1000.0),
    "X": ("1000X", 1000.0),
    "NEIROCTO": ("1000NEIROCTO", 1000.0),
    "TOSHI": ("1000TOSHI", 1000.0),
    "TURBO": ("1000TURBO", 1000.0),
    "LADYS": ("1000LADYS", 1000.0),
    "APU": ("1000APU", 1000.0),
    "BTT": ("1000BTT", 1000.0),
    "HAMSTER": ("1000HAMSTER", 1000.0),
    "BEER": ("1000BEER", 1000.0),
    "WEN": ("1000WEN", 1000.0),
    "OMI": ("1000OMI", 1000.0),
    "TOMI": ("1000TOMI", 1000.0),
    "MUMU": ("1000MUMU", 1000.0),
    "RECORD": ("1000RECORD", 1000.0),
}


async def fetch_mexc_symbols(proxy_url: str | None = None) -> set[str]:
    """Return MEXC contract symbols (e.g. ``{"BTC_USDT", ...}``) currently trading."""
    session, http_proxy = await open_aiohttp_session(proxy_url)
    try:
        async with session.get(MEXC_DETAIL, proxy=http_proxy) as resp:
            data = await resp.json(content_type=None)
    finally:
        await session.close()
    out: set[str] = set()
    for item in (data or {}).get("data") or []:
        if item.get("state") in (0, 1, "0", "1", None):
            sym = item.get("symbol")
            if sym:
                out.add(sym)
    return out


def _register_leader_symbol(
    symbol_map: dict[str, str],
    scale_map: dict[str, float],
    out: set[str],
    base: str,
    quote: str,
    native: str,
) -> None:
    """Register a single leader symbol into the given map / set, also adding
    the un-prefixed alias for 1000-style listings."""
    norm = f"{base}_{quote}"
    out.add(norm)
    # Don't clobber an existing un-scaled entry (scale=1.0) with the same key.
    if symbol_map.get(norm) is None or scale_map.get(norm, 1.0) != 1.0:
        symbol_map[norm] = native
        scale_map[norm] = 1.0
    # If the base looks like ``1000X`` / ``10000Y``, also register the
    # un-prefixed alias with a scale factor.
    m = _PREFIX_RE.match(base)
    if m:
        try:
            scale = float(int(m.group(1)))
        except ValueError:
            scale = 1.0
        alias = f"{m.group(2)}_{quote}"
        # Only register if no real (scale=1.0) listing for this alias exists.
        if scale_map.get(alias, 0.0) != 1.0:
            out.add(alias)
            symbol_map[alias] = native
            scale_map[alias] = scale


async def fetch_bybit_symbols(proxy_url: str | None = None) -> set[str]:
    """Return Bybit linear-futures symbols in ``BASE_QUOTE`` form (MEXC normalised).

    Includes both USDT-perps and USDC-perps.  Uses the API's ``baseCoin`` /
    ``quoteCoin`` fields so we don't have to guess the naming convention
    (Bybit's USDC perps are sometimes ``BTCPERP``, sometimes ``BTCUSDC``).

    Bybit paginates with a 500-default page size; we follow ``nextPageCursor``.
    """
    session, http_proxy = await open_aiohttp_session(proxy_url)
    syms: set[str] = set()
    try:
        cursor: str | None = None
        for _ in range(20):
            params: dict[str, str] = {
                "category": "linear",
                "limit": "1000",
                "status": "Trading",
            }
            if cursor:
                params["cursor"] = cursor
            async with session.get(
                BYBIT_INSTRUMENTS, params=params, proxy=http_proxy
            ) as resp:
                data = await resp.json(content_type=None)
            result = (data or {}).get("result") or {}
            for item in result.get("list") or []:
                if not item.get("contractType", "").startswith("LinearPerp"):
                    continue
                base = (item.get("baseCoin") or "").upper()
                quote = (item.get("quoteCoin") or "").upper()
                native = (item.get("symbol") or "").upper()
                if base and native and quote in ("USDT", "USDC"):
                    _register_leader_symbol(
                        _BYBIT_SYMBOL_MAP, _BYBIT_PRICE_SCALE,
                        syms, base, quote, native,
                    )
            cursor = result.get("nextPageCursor") or None
            if not cursor:
                break
    finally:
        await session.close()
    return syms


async def fetch_binance_symbols(proxy_url: str | None = None) -> set[str]:
    """Return Binance USD-M perpetual symbols in ``BASE_QUOTE`` form.

    Includes both USDT- and USDC-margined PERPETUALs (skips COIN-M, quarterly).
    """
    session, http_proxy = await open_aiohttp_session(proxy_url)
    try:
        async with session.get(BINANCE_EXCHANGE_INFO, proxy=http_proxy) as resp:
            data = await resp.json(content_type=None)
    finally:
        await session.close()
    out: set[str] = set()
    for item in (data or {}).get("symbols") or []:
        if (
            item.get("contractType") == "PERPETUAL"
            and item.get("status") == "TRADING"
        ):
            base = (item.get("baseAsset") or "").upper()
            quote = (item.get("quoteAsset") or "").upper()
            native = (item.get("symbol") or "").upper()
            if base and native and quote in ("USDT", "USDC"):
                _register_leader_symbol(
                    _BINANCE_SYMBOL_MAP, _BINANCE_PRICE_SCALE,
                    out, base, quote, native,
                )
    return out


async def intersect_symbols(
    proxy_url: str | None = None, leader: str = "BYBIT"
) -> list[str]:
    """Return MEXC ∩ leader USDT/USDC-perp symbols, in MEXC ``BASE_QUOTE`` format,
    sorted alphabetically.  ``leader`` is "BYBIT" or "BINANCE".

    Errors fall back to whichever list succeeded; if both fail, returns [].
    """
    mexc_task = asyncio.create_task(_safe_fetch(fetch_mexc_symbols, proxy_url))
    if leader.upper() == "BINANCE":
        leader_task = asyncio.create_task(_safe_fetch(fetch_binance_symbols, proxy_url))
    else:
        leader_task = asyncio.create_task(_safe_fetch(fetch_bybit_symbols, proxy_url))
    mexc_set, leader_set = await asyncio.gather(mexc_task, leader_task)

    # MEXC: keep only USDT/USDC-quoted pairs (already in BASE_QUOTE format).
    mexc_norm = {
        s for s in mexc_set if s.endswith("_USDT") or s.endswith("_USDC")
    }
    # Leader fetchers already normalise to BASE_QUOTE (with 1000-prefix aliases).
    leader_norm = leader_set

    if not leader_norm:
        # Leader fetch failed (geo-blocked etc). Fall back to MEXC list.
        return sorted(mexc_norm)
    if not mexc_norm:
        return sorted(leader_norm)
    return sorted(mexc_norm & leader_norm)


async def _safe_fetch(fn, proxy_url):
    try:
        return await fn(proxy_url)
    except Exception:  # network error, partial data — caller decides
        return set()


def _fallback_prefixed_lookup(mexc_symbol: str) -> tuple[str, float] | None:
    """If ``mexc_symbol`` is a known 1000-prefixed meme coin, return
    ``(native_leader_symbol, scale)`` for the fallback list.  Otherwise None.
    """
    norm = mexc_symbol.upper()
    if "_" not in norm:
        return None
    base, _, quote = norm.partition("_")
    entry = _KNOWN_PREFIXED.get(base)
    if entry is None:
        return None
    native_prefix, scale = entry
    return (f"{native_prefix}{quote}", scale)


def mexc_to_bybit_symbol(mexc_symbol: str) -> str:
    """Convert MEXC normalised form (e.g. ``BTC_USDT``, ``BTC_USDC``) to the
    actual Bybit symbol.

    For USDT pairs the convention is identical apart from the underscore
    (``BTC_USDT`` → ``BTCUSDT``).  For USDC pairs Bybit uses a special
    naming scheme (``BTC_USDC`` → ``BTCPERP``) — the registry populated by
    :func:`fetch_bybit_symbols` records the exact native symbol; if the
    registry has no entry (offline / not yet fetched) we fall back to
    the well-known 1000-prefix list, then to the simple strip-underscore rule.
    """
    norm = mexc_symbol.upper()
    cached = _BYBIT_SYMBOL_MAP.get(norm)
    if cached:
        return cached
    fb = _fallback_prefixed_lookup(norm)
    if fb is not None:
        return fb[0]
    if norm.endswith("_USDC"):
        return norm[:-len("_USDC")] + "PERP"
    return norm.replace("_", "")


def mexc_to_binance_symbol(mexc_symbol: str) -> str:
    """Convert MEXC normalised form (e.g. ``BTC_USDT``) to Binance's symbol
    (``BTCUSDT``).  Binance USDC perps use ``BTCUSDC`` directly.

    Handles 1000-prefixed meme coins: ``PEPE_USDT`` on MEXC corresponds to
    ``1000PEPEUSDT`` on Binance.  If the registry hasn't been populated yet
    we fall back to the well-known 1000-prefix list.
    """
    norm = mexc_symbol.upper()
    cached = _BINANCE_SYMBOL_MAP.get(norm)
    if cached:
        return cached
    fb = _fallback_prefixed_lookup(norm)
    if fb is not None:
        return fb[0]
    return norm.replace("_", "")


def bybit_price_scale(mexc_symbol: str) -> float:
    """Return the price scale factor for the given MEXC symbol on Bybit.

    For most symbols this is 1.0; for 1000-prefixed listings (e.g. ``PEPE_USDT``
    ↔ ``1000PEPEUSDT``) it's 1000.0, meaning the leader's reported bid/ask
    must be divided by this factor to compare with MEXC's per-unit price.
    """
    norm = mexc_symbol.upper()
    if norm in _BYBIT_PRICE_SCALE:
        return _BYBIT_PRICE_SCALE[norm]
    fb = _fallback_prefixed_lookup(norm)
    if fb is not None:
        return fb[1]
    return 1.0


def binance_price_scale(mexc_symbol: str) -> float:
    """Return the price scale factor for the given MEXC symbol on Binance.

    For most symbols this is 1.0; for 1000-prefixed listings (e.g. ``PEPE_USDT``
    ↔ ``1000PEPEUSDT``) it's 1000.0, meaning the leader's reported bid/ask
    must be divided by this factor to compare with MEXC's per-unit price.
    """
    norm = mexc_symbol.upper()
    if norm in _BINANCE_PRICE_SCALE:
        return _BINANCE_PRICE_SCALE[norm]
    fb = _fallback_prefixed_lookup(norm)
    if fb is not None:
        return fb[1]
    return 1.0


async def ensure_leader_symbol_maps_loaded(
    proxy_url: str | None = None, leader: str = "BYBIT"
) -> None:
    """Ensure the symbol maps for the chosen leader have been populated at
    least once.  Safe to call repeatedly — a no-op when the maps are
    already non-empty.  Used by the engine on startup so the WS feeds
    always have an up-to-date native symbol and scale even if the user
    never clicked "Refresh symbols" in the GUI.
    """
    leader_u = leader.upper()
    if leader_u == "BINANCE":
        if _BINANCE_SYMBOL_MAP:
            return
        await _safe_fetch(fetch_binance_symbols, proxy_url)
    else:
        if _BYBIT_SYMBOL_MAP:
            return
        await _safe_fetch(fetch_bybit_symbols, proxy_url)
