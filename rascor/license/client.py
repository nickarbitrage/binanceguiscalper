"""rascor license client — talks to the Cloudflare Worker.

Responsibilities:
  1. First-run activation:  POST /api/v1/activate
  2. Periodic heartbeat (every 5 min) while bot is running.
  3. On heartbeat failure with 'banned' / 'hardware_mismatch' / 'expired':
     fire `on_revoke()` callback so the engine can close positions + stop.
  4. Persist a local SIGNED cache so the bot can run offline for up to
     `OFFLINE_GRACE_SECONDS` after the last successful heartbeat.

Threat model: see ``worker/DEPLOY.md``.  All real auth lives on the server.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import aiohttp

from rascor.license.fingerprint import hardware_fingerprint, is_vm

# ---- CONFIGURATION --------------------------------------------------------
# This is the only place where the public server URL lives.  At build time
# (or after Cloudflare deployment) you replace this string with the real URL
# printed by `wrangler deploy`.
LICENSE_SERVER_URL: str = os.environ.get(
    "RASCOR_LICENSE_SERVER",
    "https://rascor-license.PLACEHOLDER.workers.dev",
)
HEARTBEAT_PERIOD_SECONDS: float = 300.0       # 5 min
OFFLINE_GRACE_SECONDS:    float = 86400.0     # 24 h
HTTP_TIMEOUT_SECONDS:     float = 15.0

# Local cache lives under ~/.rascor/license.dat.  Its integrity is protected
# by a SHA256-MAC keyed by the hardware fingerprint itself — if the user
# edits the file by hand the MAC won't match and the bot treats the cache
# as missing (forcing a re-activate against the server).
CACHE_DIR  = Path.home() / ".rascor"
CACHE_FILE = CACHE_DIR / "license.dat"


# ---- DATA CLASSES ---------------------------------------------------------

@dataclass
class LicenseState:
    code: str
    type: str                  # 'daily' | 'lifetime'
    fingerprint: str           # SHA256 of HW
    activated_at: int
    expires_at: int | None     # None for lifetime
    last_heartbeat: int        # unix seconds


class LicenseError(Exception):
    """Raised when the license check fails and the bot must NOT start."""


# ---- CACHE I/O ------------------------------------------------------------

def _cache_mac(payload: bytes, fp: str) -> str:
    return hmac.new(fp.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def _load_cache(fp: str) -> LicenseState | None:
    if not CACHE_FILE.exists():
        return None
    try:
        blob = CACHE_FILE.read_bytes()
        if b"\n--MAC--\n" not in blob:
            return None
        payload, sep, mac_part = blob.partition(b"\n--MAC--\n")
        if not sep:
            return None
        mac = mac_part.decode("ascii").strip()
        if not hmac.compare_digest(mac, _cache_mac(payload, fp)):
            # Tampered or moved between machines.
            return None
        data = json.loads(payload.decode("utf-8"))
        if data.get("fingerprint") != fp:
            return None
        return LicenseState(
            code=data["code"],
            type=data["type"],
            fingerprint=data["fingerprint"],
            activated_at=int(data["activated_at"]),
            expires_at=(int(data["expires_at"])
                        if data.get("expires_at") is not None else None),
            last_heartbeat=int(data.get("last_heartbeat", 0)),
        )
    except Exception:
        return None


def _save_cache(state: LicenseState) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({
        "code": state.code,
        "type": state.type,
        "fingerprint": state.fingerprint,
        "activated_at": state.activated_at,
        "expires_at": state.expires_at,
        "last_heartbeat": state.last_heartbeat,
    }, separators=(",", ":")).encode("utf-8")
    mac = _cache_mac(payload, state.fingerprint).encode("ascii")
    CACHE_FILE.write_bytes(payload + b"\n--MAC--\n" + mac + b"\n")


# ---- HTTP -----------------------------------------------------------------

async def _post(path: str, body: dict, *, timeout: float = HTTP_TIMEOUT_SECONDS) -> dict:
    url = LICENSE_SERVER_URL.rstrip("/") + path
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s:
        async with s.post(url, json=body) as r:
            text = await r.text()
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                data = {"ok": False, "error": "bad_response",
                        "status": r.status, "text": text[:200]}
            data["_status"] = r.status
            return data


# ---- PUBLIC API -----------------------------------------------------------

async def activate(code: str) -> LicenseState:
    """Activate a license code on this machine.

    Raises LicenseError on failure.  Persists the cache on success.
    """
    fp = hardware_fingerprint()
    vm = is_vm()
    resp = await _post("/api/v1/activate",
                       {"code": code, "fingerprint": fp, "is_vm": vm})
    if not resp.get("ok"):
        raise LicenseError(_err_text(resp))
    state = LicenseState(
        code=code,
        type=resp["type"],
        fingerprint=fp,
        activated_at=int(resp["activated_at"]),
        expires_at=(int(resp["expires_at"]) if resp.get("expires_at") else None),
        last_heartbeat=int(time.time()),
    )
    _save_cache(state)
    return state


async def unban(unban_code: str, current_code: str) -> None:
    """Submit an unban code to clear a ban on current hardware + current_code.

    Raises LicenseError on failure.
    """
    fp = hardware_fingerprint()
    resp = await _post("/api/v1/unban", {
        "unban_code": unban_code,
        "current_code": current_code,
        "fingerprint": fp,
    })
    if not resp.get("ok"):
        raise LicenseError(_err_text(resp))


async def verify_or_load(code: str | None = None) -> LicenseState:
    """Try to obtain a valid LicenseState:

      1. If cache exists and the fingerprint matches, do a heartbeat. If
         server says OK → return cached + refreshed state.
      2. If server is unreachable but cache is < OFFLINE_GRACE_SECONDS old,
         return cached state (offline grace).
      3. If no cache, `code` must be provided → activate.

    Raises LicenseError if none of the above succeed.
    """
    fp = hardware_fingerprint()
    cached = _load_cache(fp)

    if cached is not None:
        try:
            resp = await _post("/api/v1/heartbeat",
                               {"code": cached.code, "fingerprint": fp})
            if resp.get("ok"):
                cached.last_heartbeat = int(time.time())
                cached.expires_at = (int(resp["expires_at"])
                                     if resp.get("expires_at") else cached.expires_at)
                _save_cache(cached)
                return cached
            # Server says no — surface the reason.
            raise LicenseError(_err_text(resp))
        except aiohttp.ClientError:
            # Network problem — fall back to offline grace.
            age = time.time() - cached.last_heartbeat
            if age <= OFFLINE_GRACE_SECONDS:
                return cached
            raise LicenseError(
                "license server unreachable AND offline grace expired "
                f"({int(age)}s > {int(OFFLINE_GRACE_SECONDS)}s). "
                "Connect to internet and retry."
            ) from None

    # No cache → need an activation code.
    if not code:
        raise LicenseError("no_cached_license")
    return await activate(code)


_ERR_MESSAGES: dict[str, str] = {
    "code_not_found":           "Код не найден",
    "code_revoked":             "Код отозван (revoked)",
    "code_expired":             "Срок действия кода истёк",
    "code_bound_to_other_hardware":
        "Этот код уже привязан к другому железу. Это устройство "
        "ЗАБАНЕНО. Введи unban-код или попроси новый.",
    "hardware_mismatch":        "Hardware mismatch — устройство забанено по этому коду.",
    "vm_detected":              "Запуск в виртуалке не разрешён для этого кода",
    "unban_code_already_used":  "Этот unban-код уже использован",
    "no_ban_for_this_hardware_and_code":
        "Бана для этого кода + железа нет — unban не нужен",
}


def _err_text(resp: dict) -> str:
    err = resp.get("error", "unknown_error")
    hint = resp.get("hint")
    extra = f"  ({hint})" if hint else ""
    if err in _ERR_MESSAGES:
        return _ERR_MESSAGES[err] + extra
    if err == "banned":
        return f"Устройство заблокировано: {resp.get('reason', '')}"
    if err == "code_not_active":
        return f"Код не активен (status={resp.get('status')})"
    return f"Ошибка лицензии: {err}{extra}"


# ---- BACKGROUND HEARTBEAT LOOP -------------------------------------------

async def heartbeat_loop(
    state: LicenseState,
    on_revoke: Callable[[str], Awaitable[None]],
    stop: asyncio.Event,
    *,
    period: float = HEARTBEAT_PERIOD_SECONDS,
) -> None:
    """Periodic heartbeat.  Runs until `stop` is set.

    On server-side revoke / expired / hardware mismatch → calls
    `on_revoke(reason)` once and exits.  The engine is expected to close
    positions + shut down inside that callback.

    On transient network errors → keeps trying.  Bot remains running
    under offline grace, but a separate guard in main() must enforce
    the OFFLINE_GRACE_SECONDS cutoff (we don't kill on net error alone).
    """
    fp = state.fingerprint
    code = state.code
    consecutive_net_errors = 0
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=period)
            return  # stop was set
        except TimeoutError:
            pass
        try:
            resp = await _post("/api/v1/heartbeat",
                               {"code": code, "fingerprint": fp})
        except aiohttp.ClientError:
            consecutive_net_errors += 1
            # Check offline grace cutoff.
            age = time.time() - state.last_heartbeat
            if age > OFFLINE_GRACE_SECONDS:
                await on_revoke(
                    f"license server недоступен > {int(OFFLINE_GRACE_SECONDS/3600)}ч "
                    "(offline grace истёк)"
                )
                return
            continue
        consecutive_net_errors = 0
        if resp.get("ok"):
            state.last_heartbeat = int(time.time())
            state.expires_at = (int(resp["expires_at"])
                                if resp.get("expires_at") else state.expires_at)
            _save_cache(state)
            continue
        # Server returned a hard NO — revoke.
        await on_revoke(_err_text(resp))
        return
