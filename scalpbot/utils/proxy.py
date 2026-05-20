"""Proxy + SSL helpers — ported from rascor."""
from __future__ import annotations

import ssl as _ssl
from typing import Any

import aiohttp
from aiohttp_socks import ProxyConnector

try:
    import certifi as _certifi
    _CERTIFI_CAFILE: str | None = _certifi.where()
except ImportError:
    _CERTIFI_CAFILE = None


def _build_ssl_context() -> _ssl.SSLContext | None:
    if not _CERTIFI_CAFILE:
        return None
    try:
        return _ssl.create_default_context(cafile=_CERTIFI_CAFILE)
    except Exception:
        return None


PUBLIC_NAMESERVERS: list[str] = [
    "1.1.1.1",
    "1.0.0.1",
    "8.8.8.8",
    "8.8.4.4",
    "9.9.9.9",
]


def _have_aiodns() -> bool:
    try:
        import aiodns  # noqa: F401
        return True
    except ImportError:
        return False


def _build_resolver() -> aiohttp.abc.AbstractResolver | None:
    if not _have_aiodns():
        return None
    try:
        from aiohttp.resolver import AsyncResolver
        return AsyncResolver(nameservers=PUBLIC_NAMESERVERS)
    except Exception:
        return None


def is_socks(url: str | None) -> bool:
    if not url:
        return False
    s = url.lower()
    return s.startswith("socks5") or s.startswith("socks4")


async def open_aiohttp_session(
    proxy_url: str | None, *, timeout_total: float = 30.0
) -> tuple[aiohttp.ClientSession, str | None]:
    timeout = aiohttp.ClientTimeout(total=timeout_total)
    resolver = _build_resolver()
    ssl_ctx = _build_ssl_context()
    if proxy_url and is_socks(proxy_url):
        connector = ProxyConnector.from_url(proxy_url, resolver=resolver, ssl=ssl_ctx)
        return aiohttp.ClientSession(connector=connector, timeout=timeout), None
    if resolver is not None or ssl_ctx is not None:
        connector = aiohttp.TCPConnector(resolver=resolver, ssl=ssl_ctx)
        return aiohttp.ClientSession(connector=connector, timeout=timeout), proxy_url
    return aiohttp.ClientSession(timeout=timeout), proxy_url


def public_dns_available() -> bool:
    return _have_aiodns()
