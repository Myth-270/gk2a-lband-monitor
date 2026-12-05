import os

import numpy as np
from PIL import Image

from lritmon import simulate, xrit


def test_demo_key_message_decrypts():
    keys = xrit.load_keys()
    assert len(keys) == 30
    assert min(keys) == 0xF001 and max(keys) == 0xF01E
    assert all(len(k) == 8 for k in keys.values())


def test_key_message_roundtrip_and_wrong_mac():
    keys = {100 + i: bytes([i] * 8) for i in range(30)}
    km = xrit.make_key_message(keys, "001122334455")
    import pytest, tempfile
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "EncryptionKeyMessage_001122334455.bin")
        open(p, "wb").write(km)
        assert xrit.load_keys(p) == keys
        with pytest.raises(ValueError):
            xrit.load_keys(p, mac="001122334456")


def test_sample_key_download(tmp_path, monkeypatch):
    """The SatDump-style first-run download: zip -> key message -> checksum -> keys folder."""
    import hashlib, zipfile
    km = open(xrit.DEMO_KEY, "rb").read()
    z = tmp_path / "sample.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("COMS_Decryption_Sample_Cpp/" + xrit.KMA_SAMPLE_NAME, km)
    monkeypatch.setattr(xrit, "KMA_SAMPLE_SHA256", hashlib.sha256(km).hexdigest())
    out = xrit.fetch_sample_key(str(tmp_path / "keys"), url=z.as_uri())
    assert open(out, "rb").read() == km
    monkeypatch.setattr(xrit, "KMA_SAMPLE_SHA256", "0" * 64)
    import pytest
    with pytest.raises(ValueError):
        xrit.fetch_sample_key(str(tmp_path / "keys2"), url=z.as_uri())


def _run(vcdus, tmp_path):
    got = []
    d = xrit.Demux(str(tmp_path), xrit.load_keys(), on_image=lambda path, info: got.append({**info, "path": path}))
    for v in vcdus:
        d.push(v)
    d.flush()
    return d, got


def test_packets_to_full_disk(tmp_path):
    d, got = _run(simulate.make_image_vcdus(), tmp_path)
    assert d.stats.crc_errors == 0 and d.stats.decrypt_fail == 0
    assert d.stats.files_ok == 10 and d.stats.images == 10
    assert len(got) == 1 and got[0]["segments"] == 10
    im = np.asarray(Image.open(got[0]["path"]))
    assert im.shape[:2] == (2200, 2200)
    assert im[1100, 1100] > 50 and im[5, 5] < 10   # earth lit, space black


def test_lost_vcdu_gives_partial_image(tmp_path):
    v = simulate.make_image_vcdus()
    del v[len(v) // 2]
    d, got = _run(v, tmp_path)
    assert d.stats.vcdu_gaps >= 1
    assert d.stats.images == 9
    assert len(got) == 1 and got[0]["segments"] == 9 and os.path.exists(got[0]["path"])
