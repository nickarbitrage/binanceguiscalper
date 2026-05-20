"""Proxy URL helpers — supports HTTP and SOCKS5 for aiohttp + curl_cffi."""
from __future__ import annotations

import ssl as _ssl
from typing import Any

import aiohttp
from aiohttp_socks import ProxyConnector

# --- SSL: pin certifi's root CA bundle ---
#
# On Windows, the bundled Python interpreter often can't reach the system
# certificate store (especially when running from a portable embeddable
# .zip), so SSL handshakes to `contract.mexc.com` / `api.bybit.com` fail
# with `[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer
# certificate`.  Loading certifi's bundled root CAs (Mozilla NSS list,
# updated regularly) avoids depending on the OS trust store entirely.
try:
    import certifi as _certifi
    _CERTIFI_CAFILE: str | None = _certifi.where()
except ImportError:
    _CERTIFI_CAFILE = None


def _build_ssl_context() -> _ssl.SSLContext | None:
    """Return an SSLContext that trusts certifi's CA bundle, or None when
    certifi is unavailable (falls back to aiohttp's default behaviour)."""
    if not _CERTIFI_CAFILE:
        return None
    try:
        return _ssl.create_default_context(cafile=_CERTIFI_CAFILE)
    except Exception:  # noqa: BLE001
        return None

# Bypass user's broken / blocked system DNS by talking to Cloudflare's
# anycast resolver directly.  Order matters: first responder wins.  These
# nameservers run on UDP/TCP 53 and answer for ANY hostname (no filtering
# of `binance.com` like some Russian ISP DNS servers do).
PUBLIC_NAMESERVERS: list[str] = [
    "1.1.1.1",        # Cloudflare primary
    "1.0.0.1",        # Cloudflare secondary
    "8.8.8.8",        # Google primary
    "8.8.4.4",        # Google secondary
    "9.9.9.9",        # Quad9
]


def _have_aiodns() -> bool:
    try:
        import aiodns  # noqa: F401
        return True
    except ImportError:
        return False


def _build_resolver() -> aiohttp.abc.AbstractResolver | None:
    """Return an aiohttp AsyncResolver pinned to public DNS, or None on
    failure.

    MUST be called from inside a running asyncio event loop (aiohttp's
    AsyncResolver constructor calls ``asyncio.get_running_loop()``).
    Falls back to None (i.e. caller uses default ThreadedResolver / system
    DNS) if aiodns is missing or AsyncResolver can't be built.
    """
    if not _have_aiodns():
        return None
    try:
        from aiohttp.resolver import AsyncResolver
        return AsyncResolver(nameservers=PUBLIC_NAMESERVERS)
    except Exception:  # noqa: BLE001
        return None


def build_proxy_url(*, scheme: str, host: str, port: str, user: str, password: str) -> str | None:
    """Build a proxy URL like `http://user:pass@host:port` or `socks5://...`.

    Returns None if proxy is not configured (no host).
    """
    if not host:
        return None
    s = (scheme or "http").lower()
    if s not in ("http", "https", "socks5", "socks5h", "socks4"):
        s = "http"
    auth = ""
    if user:
        auth = f"{user}:{password}@" if password else f"{user}@"
    portp = f":{port}" if port else ""
    return f"{s}://{auth}{host}{portp}"


def is_socks(url: str | None) -> bool:
    if not url:
        return False
    s = url.lower()
    return s.startswith("socks5") or s.startswith("socks4")


async def open_aiohttp_session(
    proxy_url: str | None, *, timeout_total: float = 30.0
) -> tuple[aiohttp.ClientSession, str | None]:
    """Open an aiohttp.ClientSession that knows how to use the given proxy URL.

    Returns (session, http_proxy_for_request_kwarg).

    * For SOCKS proxies, we use ProxyConnector (no `proxy=` kwarg needed; the
      connector handles proxying transparently).
    * For HTTP proxies, we return the URL via the second tuple element so the
      caller can pass it as `proxy=` to `session.ws_connect(...)` / `request(...)`.

    Both branches pin DNS to public Cloudflare / Google / Quad9 nameservers
    (when aiodns is available) so that broken or hostile ISP DNS doesn't
    kill the bot with `Could not contact DNS servers`.
    """
    timeout = aiohttp.ClientTimeout(total=timeout_total)
    resolver = _build_resolver()
    ssl_ctx = _build_ssl_context()
    if proxy_url and is_socks(proxy_url):
        connector = ProxyConnector.from_url(proxy_url, resolver=resolver, ssl=ssl_ctx)
        return aiohttp.ClientSession(connector=connector, timeout=timeout), None
    # We need a custom TCPConnector if either a resolver or an SSL context
    # is configured — passing `ssl=` to ws_connect/request alone doesn't
    # work for ws_connect's auto-TLS path.
    if resolver is not None or ssl_ctx is not None:
        connector = aiohttp.TCPConnector(resolver=resolver, ssl=ssl_ctx)
        return aiohttp.ClientSession(connector=connector, timeout=timeout), proxy_url
    return aiohttp.ClientSession(timeout=timeout), proxy_url


def public_dns_available() -> bool:
    """Cheap, loop-independent check: True iff aiodns is importable so that
    `_build_resolver()` will produce a custom resolver when called inside
    a running event loop.  Used for startup diagnostic logging."""
    return _have_aiodns()


# convenience: choose the right call for both ws_connect and request
async def session_request(
    session: aiohttp.ClientSession,
    method: str,
    url: str,
    *,
    proxy: str | None,
    json: Any | None = None,
    headers: dict[str, str] | None = None,
) -> aiohttp.ClientResponse:
    return await session.request(
        method, url, json=json, headers=headers, proxy=proxy
    )
