"""Soft-decision Viterbi decoder for the CCSDS K=7, r=1/2 convolutional code.

Original implementation (numba-accelerated). Polynomials are the CCSDS pair
171/133 (octal). With the shift-register convention used here
(reg = (reg << 1) | bit, newest bit in the LSB) they become 0x4F and 0x6D,
the same constants libfec uses.

Soft symbol convention: positive value = coded bit 1, negative = coded bit 0.
"""
from __future__ import annotations

import numpy as np
from numba import njit

POLY_A = 0x4F
POLY_B = 0x6D
K = 7
NSTATES = 64


def _parity(x: int) -> int:
    return bin(x).count("1") & 1


# expected output bits for each 7-bit register value
OUT_A = np.array([_parity(r & POLY_A) for r in range(128)], dtype=np.int8)
OUT_B = np.array([_parity(r & POLY_B) for r in range(128)], dtype=np.int8)


@njit(cache=True)
def conv_encode(bits, out_a, out_b, state0=0):
    n = bits.shape[0]
    out = np.empty(2 * n, dtype=np.uint8)
    reg = state0
    for i in range(n):
        reg = ((reg << 1) | bits[i]) & 0x7F
        out[2 * i] = out_a[reg]
        out[2 * i + 1] = out_b[reg]
    return out


@njit(cache=True)
def _viterbi_block(soft, out_a, out_b):
    """Decode len(soft)//2 bits with unknown start/end state."""
    n = soft.shape[0] // 2
    metric = np.zeros(NSTATES, dtype=np.float32)
    new = np.empty(NSTATES, dtype=np.float32)
    dec = np.empty((n, NSTATES), dtype=np.uint8)
    # antipodal expected values
    ea = np.empty(128, dtype=np.float32)
    eb = np.empty(128, dtype=np.float32)
    for r in range(128):
        ea[r] = 2.0 * out_a[r] - 1.0
        eb[r] = 2.0 * out_b[r] - 1.0
    for i in range(n):
        s0 = soft[2 * i]
        s1 = soft[2 * i + 1]
        best = -1e30
        for s in range(NSTATES):
            p0 = s >> 1
            p1 = p0 | 32
            r0 = s            # reg = (h<<6)|s with h = 0
            r1 = s | 64
            m0 = metric[p0] + s0 * ea[r0] + s1 * eb[r0]
            m1 = metric[p1] + s0 * ea[r1] + s1 * eb[r1]
            if m1 > m0:
                new[s] = m1
                dec[i, s] = 1
            else:
                new[s] = m0
                dec[i, s] = 0
            if new[s] > best:
                best = new[s]
        for s in range(NSTATES):
            metric[s] = new[s] - best
    # traceback from best end state
    s = 0
    bm = metric[0]
    for k in range(1, NSTATES):
        if metric[k] > bm:
            bm = metric[k]
            s = k
    bits = np.empty(n, dtype=np.uint8)
    for i in range(n - 1, -1, -1):
        bits[i] = s & 1
        h = dec[i, s]
        s = (s >> 1) | (h << 5)
    return bits


def viterbi_decode(soft: np.ndarray) -> np.ndarray:
    return _viterbi_block(np.ascontiguousarray(soft, dtype=np.float32), OUT_A, OUT_B)


@njit(cache=True)
def _reencode_errors(bits, soft, out_a, out_b):
    """Per decoded bit: number (0..2) of channel symbols that disagree with the re-encoded stream.
    The first K-1 bits have no known history and are reported as 0 errors."""
    n = bits.shape[0]
    errs = np.zeros(n, dtype=np.uint8)
    reg = 0
    for i in range(n):
        reg = ((reg << 1) | bits[i]) & 0x7F
        if i >= 6:
            e = 0
            ha = 1 if soft[2 * i] > 0 else 0
            hb = 1 if soft[2 * i + 1] > 0 else 0
            if ha != out_a[reg]:
                e += 1
            if hb != out_b[reg]:
                e += 1
            errs[i] = e
    return errs


def reencode_errors(bits: np.ndarray, soft: np.ndarray) -> np.ndarray:
    return _reencode_errors(bits, np.ascontiguousarray(soft, dtype=np.float32), OUT_A, OUT_B)


# --------------------------------------------------------------------------
# Code "variants": the unknowns between the demodulator and the decoder.
#   offset : which symbol starts a pair (0/1)
#   swap   : symbol order inside a pair (A,B) vs (B,A)
#   inv_b  : second polynomial output inverted (some CCSDS profiles do this)
# BPSK phase ambiguity needs no variant: the code is transparent, so a 180 deg
# flip just inverts the decoded bits and the frame sync handles it.
# --------------------------------------------------------------------------
VARIANTS = [(o, s, i) for o in (0, 1) for s in (False, True) for i in (False, True)]


def apply_variant(pairs: np.ndarray, swap: bool, inv_b: bool) -> np.ndarray:
    """pairs: (n,2) soft symbols already aligned for the offset."""
    p = pairs[:, ::-1] if swap else pairs
    if inv_b:
        p = p.copy()
        p[:, 1] = -p[:, 1]
    return np.ascontiguousarray(p.reshape(-1))


def variant_encode(bits: np.ndarray, swap: bool, inv_b: bool) -> np.ndarray:
    """Encode bits and apply a variant's transform on the channel side (for the simulator)."""
    sym = conv_encode(bits.astype(np.uint8), OUT_A, OUT_B).reshape(-1, 2).copy()
    if inv_b:
        sym[:, 1] ^= 1
    if swap:
        sym = sym[:, ::-1]
    return np.ascontiguousarray(sym.reshape(-1))


class StreamingViterbi:
    """Windowed Viterbi over a continuous soft-symbol stream.

    Each window decodes N + 2M bits and keeps the middle N, which keeps the
    result equivalent to a long traceback without unbounded memory.
    Also tracks which code variant fits the stream (auto-detect)."""

    def __init__(self, n_bits: int = 16384, margin: int = 128, ber_threshold: float = 0.15,
                 outsync_after: int = 2, variant: int | None = None, hold_threshold: float = 0.115):
        self.N = n_bits
        self.M = margin
        self.ber_threshold = ber_threshold
        self.outsync_after = outsync_after
        # staying in sync needs a lower BER than entering it: after a one-symbol timing
        # slip the stream matches the neighbouring variant, which still decodes to BER
        # ~0.13. The correct variant stays below ~0.09 down to Es/N0 = -0.5 dB.
        self.hold_threshold = hold_threshold
        self.buf = np.zeros(0, dtype=np.float32)
        self.fixed_variant = variant
        if variant is not None:
            self.synced = True
        self.variant = variant if variant is not None else 0
        self._parity = 0  # current symbol offset applied
        self.synced = False
        self.bad = 0
        self.last_ber = 0.5
        self.bits_out = 0  # global index of next emitted bit

    def resync(self) -> None:
        """Force a new variant search (called when frame sync stays lost)."""
        self.synced = False
        self.bad = 0

    def _set_offset(self, off: int) -> None:
        if off != self._parity:
            self.buf = self.buf[1:]
            self._parity = off

    def _try_variants(self, window: np.ndarray) -> tuple[int, float]:
        probe = window[: 2 * 2048]
        bers = []
        for idx, (off, swap, inv) in enumerate(VARIANTS):
            w = probe[off:]
            w = w[: (len(w) // 2) * 2].reshape(-1, 2)
            s = apply_variant(w, swap, inv)
            b = viterbi_decode(s)
            e = reencode_errors(b, s)
            bers.append(float(e[64:-64].sum()) / (2 * len(e[64:-64])))
        order = np.argsort(bers)
        best, second = bers[order[0]], bers[order[1]]
        # a wrong variant still decodes to BER ~0.12-0.15, so demand clear separation
        if best > 0.85 * second:
            return self.variant, 1.0
        return int(order[0]), best

    def push(self, soft: np.ndarray):
        """Returns list of (bits, sym_errors_per_bit, soft_pairs_flat, ber)."""
        self.buf = np.concatenate([self.buf, soft.astype(np.float32)])
        out = []
        need = 2 * (self.N + 2 * self.M) + 2
        while len(self.buf) >= need:
            if not self.synced and self.fixed_variant is None:
                v, ber = self._try_variants(self.buf[:need])
                if ber < self.ber_threshold:
                    self.variant = v
                    self.synced = True
                    self.bad = 0
                    # the probe measured the offset relative to the buffer as it is now,
                    # so apply it here (after a timing slip the parity has changed)
                    if VARIANTS[v][0]:
                        self.buf = self.buf[1:]
                    self._parity = VARIANTS[v][0]
                    if len(self.buf) < need:
                        break
            off, swap, inv = VARIANTS[self.variant]
            self._set_offset(off)
            w = self.buf[: 2 * (self.N + 2 * self.M)].reshape(-1, 2)
            s = apply_variant(w, swap, inv)
            bits = viterbi_decode(s)
            errs = reencode_errors(bits, s)
            M, N = self.M, self.N
            ber = float(errs[M:M + N].sum()) / (2 * N)
            self.last_ber = ber
            # entering sync only happens through the probe above (a wrong variant can
            # still decode to BER ~0.13); here we only decide when sync is lost
            if ber < self.hold_threshold:
                self.bad = 0
            elif self.synced and self.fixed_variant is None:
                self.bad += 1
                if self.bad >= self.outsync_after:
                    self.synced = False
            out.append((bits[M:M + N], errs[M:M + N], s[2 * M:2 * (M + N)], ber))
            self.bits_out += N
            self.buf = self.buf[2 * N:]
        return out
