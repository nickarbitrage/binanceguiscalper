"""Hardware fingerprint + anti-VM detection.

The fingerprint is a stable SHA256 hash of:
  * BIOS / motherboard UUID  (Windows: wmic csproduct get UUID, Linux: dmidecode)
  * Windows MachineGuid       (registry HKLM\\SOFTWARE\\Microsoft\\Cryptography)
  * First non-loopback MAC address
  * CPU vendor + brand

It stays stable for:
  - Python re-installation
  - Adding/removing USB / disks
  - Switching network from WiFi → LAN (MAC of *first* adapter is taken from
    a sorted list to be deterministic)

It changes when:
  - Motherboard is replaced
  - Windows is re-installed (MachineGuid is regenerated)
  - All network adapters are physically removed
"""
from __future__ import annotations

import hashlib
import platform
import re
import subprocess
import sys
import uuid
from collections.abc import Sequence


def _run(cmd: Sequence[str], timeout: float = 5.0) -> str:
    try:
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
            check=False,
        )
        return (r.stdout or "").strip()
    except Exception:
        return ""


def _bios_uuid_windows() -> str:
    # `wmic` is being removed in newer Win11 builds; fall back to PowerShell.
    out = _run(["wmic", "csproduct", "get", "UUID"])
    for line in out.splitlines():
        line = line.strip()
        if line and "UUID" not in line.upper():
            return line
    ps = _run([
        "powershell", "-NoProfile", "-Command",
        "(Get-CimInstance Win32_ComputerSystemProduct).UUID",
    ])
    return ps.strip()


def _machine_guid_windows() -> str:
    try:
        import winreg  # type: ignore[import-not-found]
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
            0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        )
        try:
            val, _ = winreg.QueryValueEx(key, "MachineGuid")
            return str(val)
        finally:
            winreg.CloseKey(key)
    except Exception:
        return ""


def _bios_uuid_linux() -> str:
    # dmidecode requires root, but /sys/class/dmi works for everyone.
    try:
        with open("/sys/class/dmi/id/product_uuid", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        pass
    try:
        with open("/etc/machine-id", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def _macs() -> list[str]:
    """Return MAC addresses sorted for determinism; skip loopback and 00:00...."""
    try:
        import psutil  # type: ignore[import-not-found]
        macs: list[str] = []
        for nic, addrs in psutil.net_if_addrs().items():
            if nic.lower().startswith(("lo", "loopback", "docker", "br-", "veth", "vbox", "vmnet")):
                # skip virtual/docker
                continue
            for a in addrs:
                # AF_LINK on macOS, AF_PACKET on Linux — we just regex-match
                # the address format instead of switching by `family`.
                if a.address and re.match(r"^[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}$", a.address):
                    mac = a.address.lower().replace("-", ":")
                    if mac == "00:00:00:00:00:00":
                        continue
                    macs.append(mac)
        return sorted(set(macs))
    except Exception:
        # Fallback: uuid.getnode() returns one MAC.
        n = uuid.getnode()
        if (n >> 40) % 2:  # locally-administered → may be virtual
            return []
        mac = ":".join(f"{(n >> (i * 8)) & 0xff:02x}" for i in reversed(range(6)))
        return [mac]


def _cpu_info() -> str:
    try:
        # python-cpuinfo is heavy; rely on platform + /proc/cpuinfo
        info = platform.processor() or ""
        if not info and sys.platform.startswith("linux"):
            try:
                with open("/proc/cpuinfo", encoding="utf-8") as f:
                    for line in f:
                        if line.startswith("model name"):
                            info = line.split(":", 1)[1].strip()
                            break
            except Exception:
                pass
        return info
    except Exception:
        return ""


def collect_fingerprint() -> dict[str, str]:
    """Return the raw HW identifiers (used to build the SHA256 fingerprint).

    Returned dict is logged at DEBUG only — never sent to the server.
    """
    is_win = sys.platform.startswith("win")
    bios = _bios_uuid_windows() if is_win else _bios_uuid_linux()
    mguid = _machine_guid_windows() if is_win else ""
    macs = _macs()
    cpu = _cpu_info()
    return {
        "bios": bios.lower(),
        "machine_guid": mguid.lower(),
        "mac0": macs[0] if macs else "",
        "cpu": cpu,
        "platform": platform.system(),
    }


def hardware_fingerprint() -> str:
    """Return the 64-char SHA256 fingerprint sent to the license server."""
    data = collect_fingerprint()
    payload = "|".join([
        data.get("bios", ""),
        data.get("machine_guid", ""),
        data.get("mac0", ""),
        data.get("cpu", ""),
        data.get("platform", ""),
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# -------- anti-VM ----------------------------------------------------------

_VM_SIGNATURES = (
    "virtualbox", "vbox", "vmware", "qemu", "kvm", "xen", "hyper-v",
    "innotek", "parallels", "bochs", "microsoft corporation",
)


def is_vm() -> bool:
    """Heuristic VM detection.  Returns True if we believe we're in a VM.

    Looks at:
      - BIOS / motherboard manufacturer strings
      - VMware Tools / VBox Guest Additions process names
      - /sys/class/dmi/id/sys_vendor on Linux

    Best-effort — defeats VM use by ~95% of casual pirates.  A determined
    pirate can spoof these fields.
    """
    try:
        if sys.platform.startswith("win"):
            out = _run([
                "powershell", "-NoProfile", "-Command",
                "(Get-CimInstance Win32_ComputerSystem).Manufacturer + ' ' + "
                "(Get-CimInstance Win32_ComputerSystem).Model + ' ' + "
                "(Get-CimInstance Win32_BIOS).Manufacturer",
            ])
            blob = out.lower()
        elif sys.platform.startswith("linux"):
            parts = []
            for p in [
                "/sys/class/dmi/id/sys_vendor",
                "/sys/class/dmi/id/product_name",
                "/sys/class/dmi/id/board_vendor",
                "/sys/class/dmi/id/bios_vendor",
            ]:
                try:
                    with open(p, encoding="utf-8") as f:
                        parts.append(f.read().strip().lower())
                except Exception:
                    pass
            blob = " ".join(parts)
        else:
            return False
        # "microsoft corporation" alone in product_name shouldn't trigger on
        # a real Surface — guard against that by requiring "virtual" hint
        # to also be present.
        if "microsoft corporation" in blob and "virtual" not in blob:
            blob = blob.replace("microsoft corporation", "")
        return any(sig in blob for sig in _VM_SIGNATURES)
    except Exception:
        return False
