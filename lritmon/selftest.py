"""End-to-end self test on synthetic signals (no hardware needed)."""
from __future__ import annotations

import math
import shutil
import tempfile

import numpy as np

from . import simulate
from .receiver import Receiver, RxConfig
from .sources import Source, SourceInfo


class ArraySource(Source):
    realtime = False

    def __init__(self, x: np.ndarray, fs: float, chunk: int = 1 << 16):
        self.x, self.chunk, self.i = x, chunk, 0
        self.info = SourceInfo("array", fs, 0.0, "cf32", "synthetic")

    def start(self):
        self.i = 0

    def read(self):
        if self.i >= len(self.x):
            return None
        y = self.x[self.i:self.i + self.chunk]
        self.i += self.chunk
        return y

    def stop(self):
        pass


def decode(x, fs, if_offset=0.0):
    out = tempfile.mkdtemp(prefix="lritmon_selftest_")
    rx = Receiver(ArraySource(x, fs), RxConfig(out_dir=out, if_offset=if_offset, write_cadu=False))
    rx.run()
    s = rx.stats.summary()
    shutil.rmtree(out, ignore_errors=True)
    return s


def run(quick: bool = True) -> int:
    cases = [
        # fs, Es/N0, LO error, ppm, variant, label
        (1.024e6, 6.0, 15e3, 30, 0, "RTL-SDR rate, 15 kHz LO error"),
        (2.0e6, 3.0, -30e3, -20, 3, "HackRF rate, -30 kHz LO error, G2 inverted+swapped"),
        (2.0e6, 0.5, 5e3, 0, 5, "weak signal (Eb/N0 3.5 dB)"),
    ]
    ok_all = True
    print("lrit-monitor self test (synthetic GK-2A LRIT)")
    for fs, esn0, fo, ppm, var, label in cases:
        cadus, _ = simulate.make_cadus(60, seed=7)
        x = simulate.modulate(cadus, fs, esn0_db=esn0, freq_offset=fo - 250e3, clock_ppm=ppm, variant=var)
        s = decode(x, fs, if_offset=-250e3)
        good = s["rs_ok"] >= 55
        meas = s["esn0_db"]["mean"]
        ok_all &= good
        print(f"  [{'PASS' if good else 'FAIL'}] {label:52s} CADUs {s['rs_ok']:3d}/60  "
              f"Es/N0 set {esn0:4.1f} measured {meas if meas is None else round(meas, 2)} dB  "
              f"first lock {s['first_lock_s']} s")
    if not quick:
        print("\n  Es/N0 sweep: channel BER from Viterbi re-encoding vs BPSK theory")
        print("  Es/N0[dB]  meas.Es/N0  BER(meas)   BER(theory)  RS ok")
        for esn0 in np.arange(-1.0, 7.1, 1.0):
            cadus, _ = simulate.make_cadus(40, seed=3)
            x = simulate.modulate(cadus, 1.024e6, esn0_db=esn0, freq_offset=2e3)
            s = decode(x, 1.024e6)
            th = 0.5 * math.erfc(math.sqrt(10 ** (esn0 / 10)))
            e = s["esn0_db"]["mean"]
            b = s["viterbi_ber"]["mean"]
            print(f"  {esn0:8.1f}  {e if e is None else f'{e:9.2f}'}  {b if b is None else f'{b:9.5f}'}   "
                  f"{th:10.5f}   {s['rs_ok']}/40")
    print("RESULT:", "PASS" if ok_all else "FAIL")
    return 0 if ok_all else 1
