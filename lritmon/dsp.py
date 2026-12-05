"""BPSK demodulator: tuning-offset mixer, decimating FIR, coarse FFT frequency
acquisition, RRC matched filter, Gardner timing recovery and Costas loop.

Original implementation (numpy + numba). Algorithms are textbook:
  - Gardner, "A BPSK/QPSK timing-error detector for sampled receivers", IEEE TCOM 1986
  - Costas loop with 2nd-order PI filter (loop gains as in Rice, Digital Communications, 2009)
  - M2M4 SNR estimator (Pauluzzi & Beaulieu, IEEE TCOM 2000)
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from numba import njit
from scipy.signal import firwin


# --------------------------------------------------------------------------
# filters
# --------------------------------------------------------------------------
def rrc_taps(sps: float, alpha: float, span: int = 10) -> np.ndarray:
    n = int(math.ceil(span * sps)) | 1
    t = (np.arange(n) - (n - 1) / 2) / sps
    h = np.zeros(n)
    for i, ti in enumerate(t):
        if abs(ti) < 1e-9:
            h[i] = 1 - alpha + 4 * alpha / math.pi
        elif alpha > 0 and abs(abs(4 * alpha * ti) - 1) < 1e-9:
            h[i] = (alpha / math.sqrt(2)) * ((1 + 2 / math.pi) * math.sin(math.pi / (4 * alpha))
                                            + (1 - 2 / math.pi) * math.cos(math.pi / (4 * alpha)))
        else:
            h[i] = (math.sin(math.pi * ti * (1 - alpha)) + 4 * alpha * ti * math.cos(math.pi * ti * (1 + alpha))) / (
                math.pi * ti * (1 - (4 * alpha * ti) ** 2))
    return (h / math.sqrt(np.sum(h ** 2))).astype(np.float32)


@njit(cache=True)
def _fir_decim(buf, taps, start, D):
    L = taps.shape[0]
    n_out = 0
    if start < buf.shape[0]:
        n_out = (buf.shape[0] - 1 - start) // D + 1
    out = np.empty(n_out, dtype=np.complex64)
    k = 0
    n = start
    while n < buf.shape[0]:
        acc_r = 0.0
        acc_i = 0.0
        for j in range(L):
            v = buf[n - j]
            acc_r += taps[j] * v.real
            acc_i += taps[j] * v.imag
        out[k] = complex(acc_r, acc_i)
        k += 1
        n += D
    return out, n


class FirDecimator:
    """Stateful FIR filter + integer decimation (D = 1 gives a plain FIR)."""

    def __init__(self, taps: np.ndarray, D: int):
        self.taps = np.ascontiguousarray(taps, dtype=np.float32)
        self.D = D
        L = len(taps)
        self.hist = np.zeros(L - 1, dtype=np.complex64)
        self.start = L - 1

    def process(self, x: np.ndarray) -> np.ndarray:
        buf = np.concatenate([self.hist, x.astype(np.complex64)])
        y, nxt = _fir_decim(buf, self.taps, self.start, self.D)
        L1 = len(self.taps) - 1
        self.start = nxt - len(x)
        self.hist = buf[len(buf) - L1:] if L1 else buf[:0]
        return y


class NCO:
    def __init__(self, fs: float, freq: float = 0.0):
        self.fs = fs
        self.freq = freq
        self.phase = 0.0

    def mix(self, x: np.ndarray) -> np.ndarray:
        if self.freq == 0.0:
            return x
        w = -2 * math.pi * self.freq / self.fs
        ph = self.phase + w * np.arange(len(x))
        self.phase = float((self.phase + w * len(x)) % (2 * math.pi))
        return (x * np.exp(1j * ph).astype(np.complex64)).astype(np.complex64)


# --------------------------------------------------------------------------
# symbol synchroniser + Costas loop (one numba kernel)
# --------------------------------------------------------------------------
# state vector layout
S_T, S_OMEGA, S_OMEGA_NOM, S_PREV_RE, S_PREV_IM, S_PHASE, S_FREQ, S_AMP, \
    S_KMU, S_KOMEGA, S_ALPHA, S_BETA, S_LOCK, S_OMEGA_LIM = range(14)


@njit(cache=True)
def _interp(x, t):
    i = int(math.floor(t))
    mu = t - i
    # cubic Lagrange on x[i-1], x[i], x[i+1], x[i+2]
    xm1 = x[i - 1]
    x0 = x[i]
    x1 = x[i + 1]
    x2 = x[i + 2]
    c0 = -mu * (mu - 1) * (mu - 2) / 6.0
    c1 = (mu + 1) * (mu - 1) * (mu - 2) / 2.0
    c2 = -(mu + 1) * mu * (mu - 2) / 2.0
    c3 = (mu + 1) * mu * (mu - 1) / 6.0
    return c0 * xm1 + c1 * x0 + c2 * x1 + c3 * x2


@njit(cache=True)
def _sync_costas(x, st, out):
    N = x.shape[0]
    t = st[S_T]
    omega = st[S_OMEGA]
    prev = complex(st[S_PREV_RE], st[S_PREV_IM])
    phase = st[S_PHASE]
    freq = st[S_FREQ]
    amp = st[S_AMP]
    lock = st[S_LOCK]
    k = 0
    while True:
        t_mid = t + omega * 0.5
        t_sym = t + omega
        if math.floor(t_sym) + 2 >= N or k >= out.shape[0]:
            break
        mid = _interp(x, t_mid)
        cur = _interp(x, t_sym)
        a2 = amp * amp + 1e-12
        # Gardner TED
        e = ((prev.real - cur.real) * mid.real + (prev.imag - cur.imag) * mid.imag) / a2
        if e > 1.0:
            e = 1.0
        elif e < -1.0:
            e = -1.0
        omega += st[S_KOMEGA] * e
        lim = st[S_OMEGA_LIM]
        if omega > st[S_OMEGA_NOM] + lim:
            omega = st[S_OMEGA_NOM] + lim
        elif omega < st[S_OMEGA_NOM] - lim:
            omega = st[S_OMEGA_NOM] - lim
        t = t_sym + st[S_KMU] * e
        prev = cur
        # AGC
        amp = 0.999 * amp + 0.001 * abs(cur)
        z = cur / (amp + 1e-12) * complex(math.cos(-phase), math.sin(-phase))
        # Costas (BPSK)
        err = z.real * z.imag
        if err > 1.0:
            err = 1.0
        elif err < -1.0:
            err = -1.0
        freq += st[S_BETA] * err
        phase += freq + st[S_ALPHA] * err
        if phase > math.pi:
            phase -= 2 * math.pi
        elif phase < -math.pi:
            phase += 2 * math.pi
        p2 = z.real * z.real + z.imag * z.imag + 1e-12
        lock = 0.998 * lock + 0.002 * ((z.real * z.real - z.imag * z.imag) / p2)
        out[k] = z
        k += 1
    st[S_T] = t
    st[S_OMEGA] = omega
    st[S_PREV_RE] = prev.real
    st[S_PREV_IM] = prev.imag
    st[S_PHASE] = phase
    st[S_FREQ] = freq
    st[S_AMP] = amp
    st[S_LOCK] = lock
    return k


def loop_gains(bn: float, zeta: float = 0.707, kd: float = 1.0) -> tuple[float, float]:
    th = bn / (zeta + 1 / (4 * zeta))
    d = 1 + 2 * zeta * th + th * th
    return 4 * zeta * th / d / kd, 4 * th * th / d / kd


def m2m4_snr(z: np.ndarray) -> float:
    """Complex M2M4 SNR estimate (linear S/N), constant-modulus signal."""
    if len(z) < 16:
        return float("nan")
    p = np.abs(z) ** 2
    m2 = float(np.mean(p))
    m4 = float(np.mean(p * p))
    s = math.sqrt(max(2 * m2 * m2 - m4, 0.0))
    n = m2 - s
    return s / n if n > 1e-12 else float("inf")


def esn0_from_soft(r: np.ndarray) -> float:
    """Es/N0 (dB) from real-axis BPSK soft symbols, real M2M4:
    M2 = S + s2, M4 = S^2 + 6 S s2 + 3 s2^2  ->  Es/N0 = S / (2 s2)."""
    r = r.astype(np.float64)
    m2 = float(np.mean(r * r))
    m4 = float(np.mean(r ** 4))
    S = math.sqrt(max((3 * m2 * m2 - m4) / 2.0, 0.0))
    s2 = m2 - S
    if s2 <= 1e-12 or S <= 0:
        return float("nan") if S <= 0 else 60.0
    return 10 * math.log10(S / (2 * s2))


# --------------------------------------------------------------------------
# full demodulator
# --------------------------------------------------------------------------
@dataclass
class DemodConfig:
    fs: float                  # input sample rate
    symbol_rate: float = 128e3
    if_offset: float = 0.0     # signal sits at +if_offset Hz in the input band
    rrc_alpha: float = 0.5
    min_sps: float = 3.5
    timing_bw: float = 0.005
    costas_bw: float = 0.005
    max_freq_offset: float = 60e3
    coarse_fft: int = 1 << 15


class Demodulator:
    def __init__(self, cfg: DemodConfig):
        self.cfg = cfg
        self.D = max(1, int(cfg.fs // (cfg.min_sps * cfg.symbol_rate)))
        self.fs_d = cfg.fs / self.D
        self.sps = self.fs_d / cfg.symbol_rate
        self.mixer = NCO(cfg.fs, cfg.if_offset)
        ntaps = max(31, 8 * self.D + 1)
        if self.D > 1:
            lp = firwin(ntaps, (cfg.symbol_rate * (1 + cfg.rrc_alpha) / 2 + cfg.max_freq_offset) / (cfg.fs / 2))
        else:
            lp = np.array([1.0])
        self.decim = FirDecimator(lp, self.D)
        self.fine = NCO(self.fs_d, 0.0)  # coarse-acquisition NCO at decimated rate
        self.rrc = FirDecimator(rrc_taps(self.sps, cfg.rrc_alpha), 1)
        self.st = np.zeros(14, dtype=np.float64)
        self.st[S_T] = 2.0
        self.st[S_OMEGA] = self.st[S_OMEGA_NOM] = self.sps
        self.st[S_OMEGA_LIM] = self.sps * 0.005
        self.st[S_AMP] = 1.0
        kp, ki = loop_gains(cfg.timing_bw, kd=2.0)
        self.st[S_KMU], self.st[S_KOMEGA] = kp * self.sps, ki * self.sps
        a, b = loop_gains(cfg.costas_bw)
        self.st[S_ALPHA], self.st[S_BETA] = a, b
        self.tail = np.zeros(0, dtype=np.complex64)
        self.acc = []
        self.acc_n = 0
        self.coarse_conf = 0.0
        self.symbols_out = 0
        self.const = np.zeros(0, dtype=np.complex64)
        self.snr_lin = float("nan")
        self._pre_agc = 1.0

    @property
    def carrier_lock(self) -> float:
        return float(self.st[S_LOCK])

    @property
    def freq_offset_hz(self) -> float:
        return self.fine.freq + self.st[S_FREQ] * self.cfg.symbol_rate / (2 * math.pi)

    def _coarse(self, x: np.ndarray) -> None:
        self.acc.append(x)
        self.acc_n += len(x)
        if self.acc_n < self.cfg.coarse_fft:
            return
        y = np.concatenate(self.acc)[-self.cfg.coarse_fft:]
        self.acc, self.acc_n = [], 0
        n = len(y)
        spec = np.abs(np.fft.fft(y * y * np.hanning(n))) ** 2
        f = np.fft.fftfreq(n, 1 / self.fs_d)
        m = np.abs(f) <= 2 * self.cfg.max_freq_offset
        idx = np.nonzero(m)[0]
        k = idx[np.argmax(spec[idx])]
        conf = float(spec[k] / (np.median(spec[idx]) + 1e-20))
        self.coarse_conf = conf
        est = f[k] / 2
        if self.carrier_lock < 0.35 and conf > 30 and abs(est) > 0.25 * self.cfg.symbol_rate / 1000:
            self.fine.freq += est
            self.st[S_FREQ] = 0.0

    def process(self, x: np.ndarray) -> np.ndarray:
        """Input complex64 at fs; returns complex symbols after carrier recovery."""
        x = self.mixer.mix(x)
        x = self.decim.process(x)
        # slow block AGC to keep numbers sane
        p = float(np.sqrt(np.mean(np.abs(x) ** 2)) + 1e-12)
        self._pre_agc = 0.9 * self._pre_agc + 0.1 * p
        x = (x / self._pre_agc).astype(np.complex64)
        x = self.fine.mix(x)
        self._coarse(x)
        x = self.rrc.process(x)
        buf = np.concatenate([self.tail, x])
        out = np.empty(int(len(buf) / self.sps) + 8, dtype=np.complex64)
        k = _sync_costas(buf, self.st, out)
        cut = max(0, int(math.floor(self.st[S_T])) - 2)
        self.tail = buf[cut:]
        self.st[S_T] -= cut
        sym = out[:k]
        self.symbols_out += k
        if k:
            self.const = sym[-1024:]
            snr = m2m4_snr(sym[-4096:])
            self.snr_lin = snr
        return sym
