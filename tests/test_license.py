"""Unit tests for the license client (cache I/O, fingerprint stability)."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from rascor.license import client as lic
from rascor.license.fingerprint import hardware_fingerprint


def test_fingerprint_is_stable_hex_sha256() -> None:
    fp1 = hardware_fingerprint()
    fp2 = hardware_fingerprint()
    assert fp1 == fp2
    assert len(fp1) == 64
    int(fp1, 16)  # parses as hex


def test_cache_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_file = tmp_path / "license.dat"
    monkeypatch.setattr(lic, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(lic, "CACHE_FILE", cache_file)
    state = lic.LicenseState(
        code="D-AAAA-BBBB-CCCC-DDDD-EEEE",
        type="daily",
        fingerprint="a" * 64,
        activated_at=int(time.time()),
        expires_at=int(time.time()) + 86400,
        last_heartbeat=int(time.time()),
    )
    lic._save_cache(state)
    assert cache_file.exists()

    loaded = lic._load_cache("a" * 64)
    assert loaded is not None
    assert loaded.code == state.code
    assert loaded.type == state.type
    assert loaded.fingerprint == state.fingerprint
    assert loaded.activated_at == state.activated_at
    assert loaded.expires_at == state.expires_at


def test_cache_rejects_wrong_fingerprint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_file = tmp_path / "license.dat"
    monkeypatch.setattr(lic, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(lic, "CACHE_FILE", cache_file)
    state = lic.LicenseState(
        code="D-XXXX-XXXX-XXXX-XXXX-XXXX",
        type="daily",
        fingerprint="a" * 64,
        activated_at=int(time.time()),
        expires_at=None,
        last_heartbeat=int(time.time()),
    )
    lic._save_cache(state)
    # Right fingerprint → loads fine.
    assert lic._load_cache("a" * 64) is not None
    # Wrong fingerprint → refuses to load (machine moved).
    assert lic._load_cache("b" * 64) is None


def test_cache_rejects_tampered_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_file = tmp_path / "license.dat"
    monkeypatch.setattr(lic, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(lic, "CACHE_FILE", cache_file)
    state = lic.LicenseState(
        code="L-XXXX-XXXX-XXXX-XXXX-XXXX",
        type="lifetime",
        fingerprint="c" * 64,
        activated_at=1700000000,
        expires_at=None,
        last_heartbeat=int(time.time()),
    )
    lic._save_cache(state)
    raw = cache_file.read_bytes()
    payload, sep, mac = raw.partition(b"\n--MAC--\n")
    # Try to extend expiry by tampering with the payload but keeping the
    # original MAC.
    data = json.loads(payload.decode())
    data["expires_at"] = 9999999999
    new_payload = json.dumps(data).encode()
    cache_file.write_bytes(new_payload + sep + mac)
    # The tampered file must be rejected by the cache loader.
    assert lic._load_cache("c" * 64) is None


def test_err_text_known_errors() -> None:
    assert "Код не найден" in lic._err_text({"error": "code_not_found"})
    assert "истёк" in lic._err_text({"error": "code_expired"})
    assert "виртуалке" in lic._err_text({"error": "vm_detected"})
    assert "Hardware mismatch" in lic._err_text({"error": "hardware_mismatch"})
    assert lic._err_text({"error": "weird_thing"}).startswith("Ошибка лицензии")
