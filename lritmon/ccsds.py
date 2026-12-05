"""CCSDS TM sync and channel coding helpers for GK-2A LRIT.

Original code for this project, except the Reed-Solomon arithmetic, which is
delegated to the `reedsolo` library (MIT / Unlicense). The Berlekamp dual-basis
conversion matrix is the standard one from CCSDS 131.0-B (the same constants
Phil Karn's libfec publishes as `tal[]`).

Frame layout used by GK-2A LRIT (KMA LRIT/HRIT Mission Specific Implementation):
  CADU = 4-byte ASM 0x1ACFFC1D + 1020 bytes randomised, RS(255,223) interleaved I=4
  VCDU = 892 bytes (6-byte primary header + 886-byte M_PDU)
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import reedsolo

ASM = 0x1ACFFC1D
ASM_BITS = np.array([(ASM >> (31 - i)) & 1 for i in range(32)], dtype=np.uint8)
CADU_BYTES = 1024
CADU_BITS = CADU_BYTES * 8
RS_I = 4
RS_N = 255
RS_K = 223
FRAME_BYTES = CADU_BYTES - 4  # 1020
VCDU_BYTES = RS_K * RS_I  # 892


# --------------------------------------------------------------------------
# CCSDS pseudo-randomiser, h(x) = x^8 + x^7 + x^5 + x^3 + 1, seed all ones
# --------------------------------------------------------------------------
def _pn_sequence(n: int) -> np.ndarray:
    sr = [1] * 8
    out = np.zeros(n, dtype=np.uint8)
    for i in range(n):
        b = 0
        for _ in range(8):
            bit = sr[0]
            b = (b << 1) | bit
            fb = sr[0] ^ sr[3] ^ sr[5] ^ sr[7]
            sr = sr[1:] + [fb]
        out[i] = b
    return out


PN = _pn_sequence(FRAME_BYTES)  # starts ff 48 0e c0 9a 0d 70 bc ...


def derandomize(frame: np.ndarray) -> np.ndarray:
    return np.bitwise_xor(frame, PN[: len(frame)])


# --------------------------------------------------------------------------
# Reed-Solomon (255,223), CCSDS flavour, dual basis, interleave depth 4
# --------------------------------------------------------------------------
_TAL = (0x8D, 0xEF, 0xEC, 0x86, 0xFA, 0x99, 0xAF, 0x7B)
TO_DUAL = np.zeros(256, dtype=np.uint8)    # conventional -> dual (Taltab)
FROM_DUAL = np.zeros(256, dtype=np.uint8)  # dual -> conventional (Tal1tab)
for _i in range(256):
    v = 0
    for _j in range(8):
        for _k in range(8):
            if _i & (1 << _k):
                v ^= _TAL[7 - _k] & (1 << _j)
    TO_DUAL[_i] = v
    FROM_DUAL[v] = _i


def _gf_mul(a: int, b: int, poly: int = 0x187) -> int:
    r = 0
    while b:
        if b & 1:
            r ^= a
        b >>= 1
        a <<= 1
        if a & 0x100:
            a ^= poly
    return r


def _alpha_pow(n: int) -> int:
    g = 1
    for _ in range(n):
        g = _gf_mul(g, 2)
    return g


# Roots are alpha^(11*j), j = 112..143. reedsolo expresses this as a field
# generator of alpha^11 with first consecutive root 112.
_RS = reedsolo.RSCodec(32, nsize=255, fcr=112, prim=0x187, generator=_alpha_pow(11), c_exp=8)


@dataclass
class RSResult:
    ok: bool
    corrections: list[int]  # per codeword, -1 = uncorrectable
    data: np.ndarray        # 892-byte VCDU (corrected where possible)

    @property
    def total(self) -> int:
        return sum(c for c in self.corrections if c > 0)


def rs_decode(frame: np.ndarray) -> RSResult:
    """Deinterleave and decode one 1020-byte (derandomised) frame."""
    out = frame.copy()
    corr = []
    for i in range(RS_I):
        cw = FROM_DUAL[frame[i::RS_I]]
        try:
            msg, _full, errata = _RS.decode(bytearray(cw.tobytes()))
            fixed = np.frombuffer(bytes(_full), dtype=np.uint8)
            out[i::RS_I] = TO_DUAL[fixed]
            corr.append(len(errata))
        except reedsolo.ReedSolomonError:
            corr.append(-1)
    return RSResult(ok=all(c >= 0 for c in corr), corrections=corr, data=out[:VCDU_BYTES])


def rs_encode(vcdu: np.ndarray) -> np.ndarray:
    """892-byte VCDU -> 1020-byte interleaved frame (dual basis). Used by the simulator."""
    assert len(vcdu) == VCDU_BYTES
    frame = np.zeros(FRAME_BYTES, dtype=np.uint8)
    for i in range(RS_I):
        data = FROM_DUAL[vcdu[i::RS_I]]
        cw = np.frombuffer(bytes(_RS.encode(bytearray(data.tobytes()))), dtype=np.uint8)
        frame[i::RS_I] = TO_DUAL[cw]
    return frame


# --------------------------------------------------------------------------
# VCDU primary header
# --------------------------------------------------------------------------
@dataclass
class VCDUHeader:
    version: int
    scid: int
    vcid: int
    counter: int
    replay: int

    @classmethod
    def parse(cls, b: np.ndarray) -> "VCDUHeader":
        b = [int(x) for x in b[:6]]
        return cls(
            version=b[0] >> 6,
            scid=((b[0] & 0x3F) << 2) | (b[1] >> 6),
            vcid=b[1] & 0x3F,
            counter=(b[2] << 16) | (b[3] << 8) | b[4],
            replay=b[5] >> 7,
        )


def make_vcdu_header(scid: int, vcid: int, counter: int) -> np.ndarray:
    return np.array(
        [
            (0x1 << 6) | ((scid >> 2) & 0x3F),
            ((scid & 0x3) << 6) | (vcid & 0x3F),
            (counter >> 16) & 0xFF,
            (counter >> 8) & 0xFF,
            counter & 0xFF,
            0,
        ],
        dtype=np.uint8,
    )


# --------------------------------------------------------------------------
# Frame synchroniser on a hard-decision bit stream
# --------------------------------------------------------------------------
@dataclass
class SyncedFrame:
    bits_start: int      # global index of first ASM bit
    asm_errors: int
    inverted: bool
    frame: np.ndarray    # 1020 bytes, still randomised
    sym_errors: int      # Viterbi re-encode symbol errors inside this CADU
    soft: np.ndarray     # 2*CADU_BITS soft symbols (for per-frame SNR)


@dataclass
class FrameSync:
    search_max_errors: int = 3
    lock_max_errors: int = 8
    unlock_after: int = 4
    bits: np.ndarray = field(default_factory=lambda: np.zeros(0, np.uint8))
    errs: np.ndarray = field(default_factory=lambda: np.zeros(0, np.uint8))
    soft: np.ndarray = field(default_factory=lambda: np.zeros(0, np.float32))
    base: int = 0          # global bit index of bits[0]
    locked: bool = False
    inverted: bool = False
    misses: int = 0

    _ref = (2.0 * ASM_BITS.astype(np.float32) - 1.0)[::-1].copy()

    def push(self, bits: np.ndarray, errs: np.ndarray, soft: np.ndarray) -> list[SyncedFrame]:
        self.bits = np.concatenate([self.bits, bits])
        self.errs = np.concatenate([self.errs, errs])
        self.soft = np.concatenate([self.soft, soft])
        frames: list[SyncedFrame] = []
        while True:
            if not self.locked:
                if not self._search():
                    break
            if len(self.bits) < CADU_BITS:
                break
            head = self.bits[:32] ^ (1 if self.inverted else 0)
            nerr = int(np.count_nonzero(head != ASM_BITS))
            if nerr > self.lock_max_errors:
                self.misses += 1
                if self.misses >= self.unlock_after:
                    self.locked = False
                    self._drop(1)
                    continue
            else:
                self.misses = 0
            data = self.bits[32:CADU_BITS] ^ (1 if self.inverted else 0)
            frames.append(
                SyncedFrame(
                    bits_start=self.base,
                    asm_errors=nerr,
                    inverted=self.inverted,
                    frame=np.packbits(data),
                    sym_errors=int(self.errs[:CADU_BITS].sum()),
                    soft=self.soft[: 2 * CADU_BITS].copy(),
                )
            )
            self._drop(CADU_BITS)
        # keep memory bounded while searching in noise
        if not self.locked and len(self.bits) > 4 * CADU_BITS:
            self._drop(len(self.bits) - 2 * CADU_BITS)
        return frames

    def _drop(self, n: int) -> None:
        self.bits = self.bits[n:]
        self.errs = self.errs[n:]
        self.soft = self.soft[2 * n:]
        self.base += n

    def _search(self) -> bool:
        if len(self.bits) < 32:
            return False
        x = 2.0 * self.bits.astype(np.float32) - 1.0
        c = np.convolve(x, self._ref, mode="valid")  # c[k] = sum x[k+i]*asm[i]
        # errors = (32 - |c|)/2 ; positive -> normal, negative -> inverted
        # prefer the first acceptable hit, not the global best
        good = np.nonzero(np.abs(c) >= 32 - 2 * self.search_max_errors)[0]
        if len(good) == 0:
            # discard what can no longer contain an ASM start
            self._drop(max(0, len(self.bits) - 31))
            return False
        best = int(good[0])
        self.inverted = bool(c[best] < 0)
        self._drop(best)
        self.locked = True
        self.misses = 0
        return True
