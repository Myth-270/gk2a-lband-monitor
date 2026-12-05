"""Synthetic GK-2A LRIT baseband generator (original).

Builds real CCSDS frames (VCDU header, RS(255,223) I=4 dual basis,
randomiser, ASM, K=7 r=1/2 convolutional code), BPSK-modulates them with RRC
pulses and adds carrier offset, clock offset and AWGN at a chosen Es/N0.
Used for the self-test and to validate the decoder before touching hardware.
"""
from __future__ import annotations

import math

import numpy as np
from scipy.signal import resample_poly

from . import ccsds
from .dsp import rrc_taps
from .viterbi import VARIANTS, variant_encode


def make_cadus(n: int, scid: int = 195, vcids=(0, 4, 63), seed: int = 0) -> tuple[np.ndarray, list]:
    rng = np.random.default_rng(seed)
    counters = {v: 0 for v in vcids}
    out = []
    meta = []
    for i in range(n):
        vcid = vcids[i % len(vcids)]
        vcdu = rng.integers(0, 256, ccsds.VCDU_BYTES, dtype=np.uint8)
        vcdu[:6] = ccsds.make_vcdu_header(scid, vcid, counters[vcid])
        counters[vcid] += 1
        frame = ccsds.rs_encode(vcdu)
        frame = ccsds.derandomize(frame)  # randomise == derandomise (xor)
        cadu = np.concatenate([np.array([0x1A, 0xCF, 0xFC, 0x1D], np.uint8), frame])
        out.append(cadu)
        meta.append((vcid, counters[vcid] - 1))
    return np.concatenate(out), meta


def cadus_from_vcdus(vcdus: list[bytes], lead_fill: int = 16, tail_fill: int = 24, scid: int = 195) -> np.ndarray:
    """Wrap given 892-byte VCDUs into CADUs, with fill frames (VCID 63) around them for acquisition."""
    out = []
    fill = [bytes(ccsds.make_vcdu_header(scid, 63, i)) + bytes(886) for i in range(lead_fill + tail_fill)]
    for v in fill[:lead_fill] + list(vcdus) + fill[lead_fill:]:
        frame = ccsds.derandomize(ccsds.rs_encode(np.frombuffer(v, np.uint8).copy()))
        out.append(np.concatenate([np.array([0x1A, 0xCF, 0xFC, 0x1D], np.uint8), frame]))
    return np.concatenate(out)


def make_image_vcdus(stamp: str = "20260101_000006", quality: int = 40, key_index: int = 0xF001) -> list[bytes]:
    """A synthetic GK-2A LRIT IR105 full disk: Blue Marble brightness rendered from 128.2E,
    split into 10 JPEG segments, DES-encrypted with the demo key table (assets/demo_key), packetised."""
    import io

    from PIL import Image

    from . import imaging, xrit
    n = 2200
    lat, lon, valid = imaging._latlon(n, n, (n - 1) / 2, (n - 1) / 2, n - 16.0, imaging.GK2A_LON)
    under = imaging._underlay(imaging.UNDERLAY)
    rgb = imaging._sample(under, lat, lon)
    lum = rgb @ np.array([0.3, 0.5, 0.2], np.float32)
    # IR-like: cold (bright) at high latitude, oceans dark-ish, land mid-grey
    ir = 0.35 + 0.55 * lum + 0.35 * (np.abs(lat) / 90.0) ** 2
    img = np.where(valid, np.clip(ir, 0, 1) * 255, 0).astype(np.uint8)
    keys = xrit.load_keys()
    files = []
    for i in range(10):
        seg = Image.fromarray(img[i * 220:(i + 1) * 220])
        b = io.BytesIO()
        seg.save(b, "JPEG", quality=quality)
        name = f"IMG_FD_001_IR105_{stamp}_{i + 1:02d}.lrit"
        raw = xrit.make_xrit(name, b.getvalue(), 0, (8, n, 220, 1))
        files.append(xrit.encrypt_xrit(raw, key_index, keys))
    return xrit.packetise(files)


def modulate(cadus: np.ndarray, fs: float, symbol_rate: float = 128e3, esn0_db: float = 6.0,
             freq_offset: float = 0.0, clock_ppm: float = 0.0, variant: int = 0,
             rrc_alpha: float = 0.5, seed: int = 1, invert: bool = False) -> np.ndarray:
    rng = np.random.default_rng(seed)
    bits = np.unpackbits(cadus)
    if invert:
        bits ^= 1
    _off, swap, inv = VARIANTS[variant]
    sym = variant_encode(bits, swap, inv).astype(np.float32) * 2 - 1
    if _off:
        sym = np.concatenate([[1.0], sym]).astype(np.float32)
    # pulse-shape at an integer oversampling, then resample to fs
    up = 8
    frac = (fs / (symbol_rate * (1 + clock_ppm * 1e-6))) / up
    from fractions import Fraction
    r = Fraction(frac).limit_denominator(2000)
    x = np.zeros(len(sym) * up, dtype=np.float32)
    x[::up] = sym
    x = np.convolve(x, rrc_taps(up, rrc_alpha, span=12), mode="same")
    x = resample_poly(x, r.numerator, r.denominator).astype(np.float32)
    # signal power per symbol -> scale so Es = 1 at the matched filter output
    sps_out = fs / symbol_rate
    p_sig = float(np.mean(x ** 2))
    x = x / math.sqrt(p_sig * sps_out)  # energy per symbol = 1
    n = len(x)
    t = np.arange(n) / fs
    phase0 = rng.uniform(0, 2 * math.pi)
    y = x.astype(np.complex64) * np.exp(1j * (2 * math.pi * freq_offset * t + phase0)).astype(np.complex64)
    n0 = 10 ** (-esn0_db / 10)  # Es = 1
    sigma = math.sqrt(n0 / 2)   # per real dimension, per sample, for unit-energy-per-sample noise in fs bw
    noise = (rng.normal(0, sigma, n) + 1j * rng.normal(0, sigma, n)).astype(np.complex64)
    return (y + noise).astype(np.complex64)


def to_cs8(x: np.ndarray, scale: float | None = None) -> bytes:
    if scale is None:
        scale = 40.0 / (np.sqrt(np.mean(np.abs(x) ** 2)) + 1e-12)
    v = np.empty(2 * len(x), dtype=np.float32)
    v[0::2] = x.real * scale
    v[1::2] = x.imag * scale
    return np.clip(np.round(v), -127, 127).astype(np.int8).tobytes()
