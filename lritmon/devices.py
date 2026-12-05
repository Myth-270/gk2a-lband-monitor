"""Detect connected SDRs (original).

Uses the vendor command-line tools when present (`hackrf_info`, `rtl_test`)
and falls back to USB IDs (`lsusb` on Linux) so a device can still be shown
when its tools are missing.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys

USB_IDS = {
    "1d50:6089": "hackrf",       # HackRF One
    "1d50:cc15": "hackrf",       # rad1o
    "0bda:2838": "rtlsdr",       # RTL2838 (RTL-SDR Blog, Nooelec, most dongles)
    "0bda:2832": "rtlsdr",
}


def _run(cmd: list[str], timeout: float = 6.0) -> str:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired as e:
        out = e.stdout or b""
        err = e.stderr or b""
        if isinstance(out, bytes):
            out = out.decode(errors="replace")
        if isinstance(err, bytes):
            err = err.decode(errors="replace")
        return out + err
    except OSError:
        return ""


def _hackrf() -> list[dict]:
    if not shutil.which("hackrf_info"):
        return []
    out = _run(["hackrf_info"])
    devs = []
    for i, m in enumerate(re.finditer(r"Serial number:\s*(?:0x)?([0-9a-fA-F]+)", out)):
        serial = m.group(1).lstrip("0") or "0"
        devs.append({"id": f"hackrf:{serial}", "kind": "hackrf", "serial": m.group(1),
                     "name": f"HackRF One ({serial[-8:]})", "tools": True})
    if not devs and "Found HackRF" in out:
        devs.append({"id": "hackrf:0", "kind": "hackrf", "serial": None, "name": "HackRF One", "tools": True})
    return devs


def _rtlsdr() -> list[dict]:
    if not shutil.which("rtl_test"):
        return []
    # `rtl_test -t` lists devices then exits; if it keeps running, the timeout ends it
    out = _run(["rtl_test", "-t"], timeout=4.0)
    devs = []
    for m in re.finditer(r"^\s*(\d+):\s+(.+?),\s*(.+?),\s*SN:\s*(\S+)", out, re.M):
        idx, vendor, product, sn = m.groups()
        devs.append({"id": f"rtlsdr:{idx}", "kind": "rtlsdr", "serial": idx,
                     "name": f"{product.strip()} (SN {sn})", "tools": True})
    return devs


def _usb_fallback(found_kinds: set[str]) -> list[dict]:
    if not sys.platform.startswith("linux") or not shutil.which("lsusb"):
        return []
    out = _run(["lsusb"])
    devs = []
    for line in out.splitlines():
        m = re.search(r"ID ([0-9a-f]{4}:[0-9a-f]{4})", line)
        if m and m.group(1) in USB_IDS:
            kind = USB_IDS[m.group(1)]
            if kind in found_kinds:
                continue
            tool = "hackrf_info" if kind == "hackrf" else "rtl_test"
            devs.append({"id": f"{kind}:usb", "kind": kind, "serial": None,
                         "name": ("HackRF" if kind == "hackrf" else "RTL-SDR") + " (USB, tools missing or device busy)",
                         "tools": bool(shutil.which(tool))})
    return devs


def detect() -> dict:
    devs = _hackrf() + _rtlsdr()
    devs += _usb_fallback({d["kind"] for d in devs})
    return {
        "devices": devs,
        "tools": {"hackrf_transfer": bool(shutil.which("hackrf_transfer")), "rtl_sdr": bool(shutil.which("rtl_sdr"))},
    }


if __name__ == "__main__":
    import json
    print(json.dumps(detect(), indent=2))
