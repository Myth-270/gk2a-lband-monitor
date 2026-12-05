import numpy as np

from lritmon import ccsds, simulate
from lritmon.selftest import decode
from lritmon.viterbi import VARIANTS, StreamingViterbi, variant_encode


def test_pn_sequence():
    assert ccsds.PN[:8].tobytes().hex() == "ff480ec09a0d70bc"


def test_dual_basis_roundtrip():
    assert all(ccsds.FROM_DUAL[ccsds.TO_DUAL[i]] == i for i in range(256))


def test_rs_corrects_16_per_codeword():
    rng = np.random.default_rng(0)
    vcdu = rng.integers(0, 256, ccsds.VCDU_BYTES, dtype=np.uint8)
    frame = ccsds.rs_encode(vcdu)
    bad = frame.copy()
    for cw in range(4):
        pos = rng.choice(255, 16, replace=False) * 4 + cw
        bad[pos] ^= rng.integers(1, 256, 16, dtype=np.uint8)
    r = ccsds.rs_decode(bad)
    assert r.ok and r.corrections == [16, 16, 16, 16]
    assert np.array_equal(r.data, vcdu)


def test_rs_flags_uncorrectable():
    rng = np.random.default_rng(1)
    frame = ccsds.rs_encode(rng.integers(0, 256, ccsds.VCDU_BYTES, dtype=np.uint8))
    frame[0:4 * 20:4] ^= 0x55  # 20 errors in codeword 0
    r = ccsds.rs_decode(frame)
    assert not r.ok and r.corrections[0] == -1


def test_viterbi_all_variants_clean():
    rng = np.random.default_rng(2)
    bits = rng.integers(0, 2, 50000).astype(np.uint8)
    for v, (off, sw, inv) in enumerate(VARIANTS):
        soft = variant_encode(bits, sw, inv).astype(np.float32) * 2 - 1
        if off:
            soft = np.concatenate([[0.0], soft]).astype(np.float32)
        sv = StreamingViterbi()
        out = np.concatenate([r[0] for r in sv.push(soft)])
        assert np.array_equal(out, bits[128:128 + len(out)]), v


def test_end_to_end_with_offsets():
    cadus, _ = simulate.make_cadus(40, seed=5)
    x = simulate.modulate(cadus, 1.024e6, esn0_db=4, freq_offset=-20e3, clock_ppm=25, variant=2)
    s = decode(x, 1.024e6)
    assert s["rs_ok"] >= 33  # ~3 lost to acquisition, ~2 left in the decoder at end of file
    assert abs(s["esn0_db"]["mean"] - 4) < 0.4


def test_viterbi_recovers_from_symbol_slip():
    """A one-symbol timing slip (seen on the real signal) must not leave the decoder
    stuck on the neighbouring code variant, which still decodes to BER ~0.13."""
    rng = np.random.default_rng(3)
    bits = rng.integers(0, 2, 400000).astype(np.uint8)
    _off, sw, inv = VARIANTS[4]
    soft = variant_encode(bits, sw, inv).astype(np.float32) * 2 - 1
    soft = np.concatenate([[0.0], soft]).astype(np.float32)
    soft += rng.normal(0, 0.5, len(soft)).astype(np.float32)
    soft = np.delete(soft, 300000)          # the slip
    sv = StreamingViterbi()
    bers = [r[3] for r in sv.push(soft)]
    assert max(bers[:8]) < 0.05             # before the slip
    assert max(bers[-10:]) < 0.05           # recovered within a few windows after it
