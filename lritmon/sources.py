"""IQ sample sources.

RTL-SDR and HackRF are driven through their standard command-line tools
(`rtl_sdr`, `hackrf_transfer`) writing raw IQ to stdout. This avoids fragile
Python bindings and works with the stock packages on Linux, macOS and
Windows (PothosSDR / Zadig installs). SoapySDR is supported if its Python
module is installed. Files can be replayed for reproducible analysis.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass

import numpy as np

FORMATS = {"cu8": (np.uint8, 1), "cs8": (np.int8, 1), "cs16": (np.int16, 2), "cf32": (np.float32, 4)}


def to_complex(raw: bytes, fmt: str) -> np.ndarray:
    dt, _ = FORMATS[fmt]
    a = np.frombuffer(raw, dtype=dt)
    a = a[: len(a) // 2 * 2]
    if fmt == "cu8":
        f = (a.astype(np.float32) - 127.4) / 128.0
    elif fmt == "cs8":
        f = a.astype(np.float32) / 128.0
    elif fmt == "cs16":
        f = a.astype(np.float32) / 32768.0
    else:
        f = a
    return (f[0::2] + 1j * f[1::2]).astype(np.complex64)


@dataclass
class SourceInfo:
    kind: str
    fs: float
    center: float
    fmt: str
    detail: str = ""


class Source:
    info: SourceInfo
    realtime = True
    bytes_per_chunk = 1 << 18

    def start(self) -> None: ...
    def read(self) -> np.ndarray | None: ...  # None = end of stream
    def stop(self) -> None: ...


class ProcessSource(Source):
    def __init__(self, cmd: list[str], info: SourceInfo):
        self.cmd = cmd
        self.info = info
        self.proc: subprocess.Popen | None = None
        self.stderr_tail: list[str] = []

    def start(self) -> None:
        exe = shutil.which(self.cmd[0])
        if not exe:
            raise RuntimeError(f"'{self.cmd[0]}' not found on PATH. Install the {self.info.kind} tools first.")
        self.proc = subprocess.Popen(self.cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        threading.Thread(target=self._drain_stderr, daemon=True).start()

    def _drain_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        for line in iter(self.proc.stderr.readline, b""):
            self.stderr_tail = (self.stderr_tail + [line.decode(errors="replace").rstrip()])[-20:]

    def read(self) -> np.ndarray | None:
        assert self.proc and self.proc.stdout
        buf = bytearray()
        while len(buf) < self.bytes_per_chunk:
            b = self.proc.stdout.read(self.bytes_per_chunk - len(buf))
            if not b:
                if buf:
                    break
                return None
            buf += b
        return to_complex(bytes(buf), self.info.fmt)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def rtlsdr(center: float, fs: float = 1.024e6, gain: float | None = 40.0, ppm: int = 0,
           bias_tee: bool = False, device: str | None = None) -> ProcessSource:
    cmd = ["rtl_sdr", "-f", str(int(center)), "-s", str(int(fs))]
    if gain is not None:
        cmd += ["-g", str(gain)]
    if ppm:
        cmd += ["-p", str(ppm)]
    if bias_tee:
        cmd += ["-T"]  # rtl-sdr-blog driver; on stock librtlsdr use `rtl_biast -b 1` beforehand
    if device:
        cmd += ["-d", device]
    cmd += ["-"]
    return ProcessSource(cmd, SourceInfo("rtlsdr", fs, center, "cu8", " ".join(cmd)))


def hackrf(center: float, fs: float = 2.0e6, lna: int = 32, vga: int = 30, amp: bool = False,
           bias_tee: bool = False, serial: str | None = None) -> ProcessSource:
    cmd = ["hackrf_transfer", "-r", "-", "-f", str(int(center)), "-s", str(int(fs)),
           "-l", str(lna), "-g", str(vga), "-a", "1" if amp else "0"]
    if bias_tee:
        cmd += ["-p", "1"]
    if serial:
        cmd += ["-d", serial]
    return ProcessSource(cmd, SourceInfo("hackrf", fs, center, "cs8", " ".join(cmd)))


class FileSource(Source):
    def __init__(self, path: str, fs: float, fmt: str = "cs8", center: float = 0.0, throttle: bool = False,
                 loop: bool = False):
        if fmt not in FORMATS:
            raise ValueError(f"format must be one of {list(FORMATS)}")
        self.path = path
        self.info = SourceInfo("file", fs, center, fmt, os.path.basename(path))
        self.throttle = throttle
        self.realtime = throttle
        self.loop = loop
        self.f = None
        self._t0 = 0.0
        self._n = 0

    def start(self) -> None:
        self.f = open(self.path, "rb")
        self._t0 = time.monotonic()
        self._n = 0

    def read(self) -> np.ndarray | None:
        assert self.f
        b = self.f.read(self.bytes_per_chunk)
        if not b:
            if self.loop:
                self.f.seek(0)
                b = self.f.read(self.bytes_per_chunk)
            else:
                return None
        x = to_complex(b, self.info.fmt)
        self._n += len(x)
        if self.throttle:
            ahead = self._n / self.info.fs - (time.monotonic() - self._t0)
            if ahead > 0:
                time.sleep(ahead)
        return x

    def stop(self) -> None:
        if self.f:
            self.f.close()


class SoapySource(Source):
    """Experimental: any SoapySDR device (Airspy, LimeSDR, SDRplay, also RTL/HackRF)."""

    def __init__(self, center: float, fs: float, args: str = "", gain: float | None = None, bias_tee: bool = False):
        import SoapySDR  # noqa: F401  (raises ImportError if missing)
        self.args = args
        self.center, self.fs, self.gain, self.bias_tee = center, fs, gain, bias_tee
        self.info = SourceInfo("soapy", fs, center, "cf32", args)
        self.dev = None

    def start(self) -> None:
        import SoapySDR
        from SoapySDR import SOAPY_SDR_CF32, SOAPY_SDR_RX
        self._rx = SOAPY_SDR_RX
        self.dev = SoapySDR.Device(self.args)
        self.dev.setSampleRate(SOAPY_SDR_RX, 0, self.fs)
        self.dev.setFrequency(SOAPY_SDR_RX, 0, self.center)
        if self.gain is not None:
            self.dev.setGain(SOAPY_SDR_RX, 0, self.gain)
        if self.bias_tee:
            try:
                self.dev.writeSetting("biastee", "true")
            except Exception:
                pass
        self.stream = self.dev.setupStream(SOAPY_SDR_RX, SOAPY_SDR_CF32)
        self.dev.activateStream(self.stream)
        self.buf = np.zeros(1 << 16, dtype=np.complex64)

    def read(self) -> np.ndarray | None:
        out = []
        n = 0
        while n < (1 << 17):
            sr = self.dev.readStream(self.stream, [self.buf], len(self.buf), timeoutUs=1_000_000)
            if sr.ret > 0:
                out.append(self.buf[: sr.ret].copy())
                n += sr.ret
        return np.concatenate(out)

    def stop(self) -> None:
        if self.dev:
            self.dev.deactivateStream(self.stream)
            self.dev.closeStream(self.stream)
