"""Fetch Binance Futures USDT perpetual symbols."""
from __future__ import annotations

import aiohttp

SYMBOLS_URL = "https://fapi.binance.com/fapi/v1/exchangeInfo"

_FALLBACK_SYMBOLS: list[str] = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
    "DOGEUSDT", "TONUSDT", "AVAXUSDT", "ADAUSDT", "TRXUSDT",
    "LINKUSDT", "DOTUSDT", "MATICUSDT", "LTCUSDT", "BCHUSDT",
    "ATOMUSDT", "NEARUSDT", "APTUSDT", "FILUSDT", "ETCUSDT",
    "ICPUSDT", "HBARUSDT", "VETUSDT", "ALGOUSDT", "AAVEUSDT",
    "RENDERUSDT", "FTMUSDT", "STXUSDT", "GRTUSDT", "FLOWUSDT",
    "AXSUSDT", "SANDUSDT", "MANAUSDT", "EOSUSDT", "XTZUSDT",
    "MKRUSDT", "QNTUSDT",
    "1000PEPEUSDT", "1000SHIBUSDT", "1000FLOKIUSDT", "1000BONKUSDT",
    "1000SATSUSDT", "WIFUSDT", "BOMEUSDT", "MEMEUSDT", "POPCATUSDT",
    "MEWUSDT", "MOGUSDT", "PNUTUSDT", "GOATUSDT", "TURBOUSDT",
    "NEIROUSDT", "ACTUSDT", "DOGSUSDT",
    "SUIUSDT", "ARBUSDT", "OPUSDT", "INJUSDT", "TIAUSDT",
    "JUPUSDT", "SEIUSDT", "PYTHUSDT", "ENAUSDT", "ETHFIUSDT",
    "NOTUSDT", "ZKUSDT", "ZROUSDT", "EIGENUSDT", "IOUSDT",
    "WUSDT", "TAOUSDT", "ONDOUSDT", "AI16ZUSDT", "ARKMUSDT",
    "MOVEUSDT", "PENGUUSDT", "VIRTUALUSDT", "TRUMPUSDT",
    "KAITOUSDT", "IPUSDT", "LAYERUSDT", "JTOUSDT", "DRIFTUSDT",
    "PEOPLEUSDT", "UNIUSDT", "CRVUSDT", "COMPUSDT", "SNXUSDT",
    "ENSUSDT", "GMXUSDT", "DYDXUSDT", "LDOUSDT", "RUNEUSDT",
    "ORDIUSDT", "GALAUSDT", "CHZUSDT", "ENJUSDT", "ANKRUSDT",
    "SXPUSDT", "ZILUSDT", "WAVESUSDT", "IOSTUSDT", "STORJUSDT",
    "CELRUSDT", "RVNUSDT", "ROSEUSDT", "MASKUSDT", "GMTUSDT",
    "JASMYUSDT", "BLURUSDT", "MAGICUSDT", "FETUSDT", "WLDUSDT",
    "PENDLEUSDT", "SSVUSDT", "AGIXUSDT", "OCEANUSDT", "CFXUSDT",
    "ASTRUSDT", "PERPUSDT", "LRCUSDT", "ZRXUSDT", "KAVAUSDT",
    "LPTUSDT", "ALPHAUSDT", "RSRUSDT", "CKBUSDT", "FXSUSDT",
    "AEROUSDT", "VELOUSDT",
]


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    return [x for x in items if not (x in seen or seen.add(x))]


async def fetch_binance_symbols(proxy_url: str | None = None) -> list[str]:
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(SYMBOLS_URL, proxy=proxy_url) as resp:
                data = await resp.json()
    except Exception:
        return _FALLBACK_SYMBOLS

    out: list[str] = []
    for item in data.get("symbols", []):
        if (
            item.get("contractType") == "PERPETUAL"
            and item.get("status") == "TRADING"
            and item.get("quoteAsset") == "USDT"
        ):
            out.append(item["symbol"])
    if not out:
        return _FALLBACK_SYMBOLS
    return _dedupe(sorted(out))
