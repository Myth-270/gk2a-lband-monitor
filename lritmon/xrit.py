"""GK-2A LRIT data layer: VCDU -> M_PDU -> CP_PDU -> TP_File -> S_PDU (DES) -> xRIT -> images.

Original implementation. The packet layering, the KMA key-message format and
the decryption scheme follow the KMA document "The Decryption Method of COMS
xRIT Data" (NMSC, 2011) and its sample programs, the CCSDS 727.0 / CGMS LRIT
specifications, and were cross-checked against xrit-rx by sam210723 (MIT),
which this module uses as a reference (no code copied).
"""
from __future__ import annotations

import io
import os
import queue
import re
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np
from Crypto.Cipher import DES
from PIL import Image

# Demo key message: made up for this project (random keys, MAC 0A0B0C0D0E0F, indexes
# 0xF001-0xF01E). It only decrypts the simulator's test images, never real GK-2A data.
DEMO_KEY = os.path.join(os.path.dirname(__file__), "assets", "demo_key", "EncryptionKeyMessage_0A0B0C0D0E0F.bin")
DEMO_INDEX = 0xF001
APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY_DIRS = [os.path.join(APP_ROOT, "keys"), os.path.join(os.path.expanduser("~"), ".lritmon", "keys")]
USER_KEY_DIR = KEY_DIRS[1]
# Like SatDump, the KMA key is not shipped: on first use the public sample program
# published by KMA/NMSC is downloaded (archived copy) and its key message extracted.
KMA_SAMPLE_URL = ("https://web.archive.org/web/20210502102522if_/http://nmsc.kma.go.kr/resources/enhome/"
                  "resources/satellites/coms/COMS_Decryption_Sample_Cpp.zip")
KMA_SAMPLE_NAME = "EncryptionKeyMessage_001F2904C905.bin"
KMA_SAMPLE_SHA256 = "cba57cfffda855025d9c593b4e04e4243b18c3750dac3e98705438e37077ac6a"
_KEYNAME = re.compile(r"EncryptionKeyMessage_([0-9A-Fa-f]{12})\.bin$")
FILL_APID = 2047
LRIT_SEGMENTS = 10

# --------------------------------------------------------------------------- CRC


def _crc_table():
    t = []
    for i in range(256):
        crc, c = 0, i << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if (crc ^ c) & 0x8000 else (crc << 1)
            c <<= 1
            crc &= 0xFFFF
        t.append(crc)
    return t


_CRC = _crc_table()


def crc16(data: bytes) -> int:
    """CRC-16/CCITT-FALSE."""
    crc = 0xFFFF
    for b in data:
        crc = ((crc << 8) ^ _CRC[((crc >> 8) ^ b) & 0xFF]) & 0xFFFF
    return crc


# --------------------------------------------------------------------------- keys


def load_keys(path: str = DEMO_KEY, mac: str | None = None) -> dict[int, bytes]:
    """Decrypt a KMA EncryptionKeyMessage (550 bytes) with the station MAC address.

    Layout: 8-byte header, 30 x (2-byte index + 16-byte DES-encrypted item), 2-byte CRC.
    Each decrypted item is an 8-byte key followed by 8 bytes of 0x08 padding.
    DES key = MAC (6 bytes) + 2 zero bytes. The MAC is taken from the file name
    (EncryptionKeyMessage_<MAC>.bin) unless given."""
    if mac is None:
        m = _KEYNAME.search(os.path.basename(path))
        if not m:
            raise ValueError("key file must be named EncryptionKeyMessage_<12-digit MAC>.bin")
        mac = m.group(1)
    with open(path, "rb") as f:
        km = f.read()
    if len(km) != 550:
        raise ValueError("key message must be 550 bytes")
    if crc16(km[:548]) != int.from_bytes(km[548:550], "big"):
        raise ValueError("key message CRC mismatch")
    d = DES.new(bytes.fromhex(mac) + b"\x00\x00", DES.MODE_ECB)
    keys = {}
    for i in range(30):
        o = 8 + i * 18
        item = d.decrypt(km[o + 2:o + 18])
        if item[8:] != b"\x08" * 8:
            raise ValueError("wrong MAC address for this key message")
        keys[int.from_bytes(km[o:o + 2], "big")] = item[:8]
    return keys


def make_key_message(keys: dict[int, bytes], mac: str, header: bytes = b"\x00" * 8) -> bytes:
    """Build a key message in the KMA layout (used to make the demo key and in tests)."""
    assert len(keys) == 30
    e = DES.new(bytes.fromhex(mac) + b"\x00\x00", DES.MODE_ECB)
    body = header + b"".join(i.to_bytes(2, "big") + e.encrypt(k + b"\x08" * 8) for i, k in sorted(keys.items()))
    return body + crc16(body).to_bytes(2, "big")


def find_key_file(key_dir: str = "") -> str | None:
    """The user's KMA key message: EncryptionKeyMessage_<MAC>.bin in key_dir, the app's
    keys/ folder or ~/.lritmon/keys/ (first match)."""
    for d in ([key_dir] if key_dir else []) + KEY_DIRS:
        try:
            names = sorted(n for n in os.listdir(d) if _KEYNAME.search(n))
        except OSError:
            continue
        if names:
            return os.path.join(d, names[0])
    return None


def fetch_sample_key(dest_dir: str = USER_KEY_DIR, url: str = KMA_SAMPLE_URL, timeout: float = 30) -> str:
    """Download KMA's public decryption sample, extract the key message, check its
    SHA-256 and save it to dest_dir. Returns the saved path; raises on failure."""
    import hashlib
    import urllib.request
    import zipfile
    with urllib.request.urlopen(url, timeout=timeout) as r:
        data = r.read()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        name = next((n for n in z.namelist() if os.path.basename(n) == KMA_SAMPLE_NAME), None)
        if name is None:
            raise ValueError("key message not found in the KMA sample zip")
        km = z.read(name)
    if hashlib.sha256(km).hexdigest() != KMA_SAMPLE_SHA256:
        raise ValueError("downloaded key message does not match the expected checksum")
    os.makedirs(dest_dir, exist_ok=True)
    path = os.path.join(dest_dir, KMA_SAMPLE_NAME)
    with open(path, "wb") as f:
        f.write(km)
    return path


def load_station_keys(key_dir: str = "") -> tuple[dict[int, bytes], str | None, str]:
    """Demo keys plus the user's KMA keys if a key file is found.
    Returns (keys, key_file, error)."""
    keys = load_keys(DEMO_KEY)
    path = find_key_file(key_dir)
    if not path:
        return keys, None, "no KMA key file found"
    try:
        return {**keys, **load_keys(path)}, path, ""
    except (OSError, ValueError) as e:
        return keys, path, f"{os.path.basename(path)}: {e}"


# --------------------------------------------------------------------------- xRIT file


@dataclass
class XritFile:
    raw: bytes
    file_type: int = 0
    headers: dict = field(default_factory=dict)   # type -> payload bytes (first occurrence)
    name: str = ""
    key_index: int = 0
    data: bytes = b""
    decrypted: bool = False

    @classmethod
    def parse(cls, raw: bytes) -> "XritFile":
        if len(raw) < 16 or raw[0] != 0:
            raise ValueError("not an xRIT file")
        x = cls(raw=raw, file_type=raw[3])
        total = int.from_bytes(raw[4:8], "big")
        dlen = int.from_bytes(raw[8:16], "big") // 8
        off = int.from_bytes(raw[1:3], "big")
        while off + 3 <= total:
            t = raw[off]
            ln = int.from_bytes(raw[off + 1:off + 3], "big")
            if ln < 3:
                break
            x.headers.setdefault(t, raw[off + 3:off + ln])
            off += ln
        x.name = x.headers.get(4, b"").split(b"\x00")[0].decode("ascii", "replace").strip()
        kh = x.headers.get(7, b"")
        x.key_index = int.from_bytes(kh[-2:], "big") if len(kh) >= 2 else 0
        x.data = raw[total:total + dlen]
        return x

    def decrypt(self, keys: dict[int, bytes]) -> bool:
        """DES-ECB decrypt the data field in place. Returns False if the key is unknown."""
        if self.key_index == 0:
            return True
        k = keys.get(self.key_index)
        if k is None:
            return False
        pad = (-len(self.data)) % 8
        self.data = DES.new(k, DES.MODE_ECB).decrypt(self.data + b"\x00" * pad)[:len(self.data)]
        self.decrypted = True
        return True

    @property
    def image_structure(self):
        h = self.headers.get(1)
        if not h or len(h) < 6:
            return None
        return {"bpp": h[0], "columns": int.from_bytes(h[1:3], "big"), "lines": int.from_bytes(h[3:5], "big"),
                "compression": h[5]}


def decode_image(x: XritFile) -> Image.Image | None:
    """Image segment -> 8-bit greyscale PIL image (JPEG via Pillow, or raw)."""
    st = x.image_structure
    d = x.data
    if d[:2] == b"\xff\xd8":
        try:
            im = Image.open(io.BytesIO(d))
            im.load()
            return im.convert("L")
        except Exception:
            try:  # lossless JPEG (COMS HRIT) needs imagecodecs, optional
                import imagecodecs
                a = imagecodecs.ljpeg_decode(d)
                if a.dtype != np.uint8:
                    a = (a.astype(np.float32) / max(1, a.max()) * 255).astype(np.uint8)
                return Image.fromarray(a)
            except Exception:
                return None
    if st and st["compression"] == 0 and st["columns"] and st["lines"]:
        n = st["columns"] * st["lines"]
        if st["bpp"] <= 8 and len(d) >= n:
            return Image.fromarray(np.frombuffer(d[:n], np.uint8).reshape(st["lines"], st["columns"]))
        if st["bpp"] > 8 and len(d) >= 2 * n:
            a = np.frombuffer(d[:2 * n], ">u2").reshape(st["lines"], st["columns"])
            return Image.fromarray((a >> max(0, st["bpp"] - 8)).astype(np.uint8))
    return None


_NAME = re.compile(r"^IMG_(?P<mode>[A-Z0-9]+)_(?P<seq>\d+)_(?P<chan>[A-Z0-9]+)_(?P<date>\d{8})_(?P<time>\d{6})_(?P<seg>\d{2})")


# --------------------------------------------------------------------------- products


class ImageAssembler:
    """Collects image segments into full-disk images and writes PNGs (in a worker thread)."""

    def __init__(self, out_dir: str, on_image=None, satellite: str = "GK2A"):
        self.out_dir = out_dir
        self.on_image = on_image
        self.sat = satellite
        self.products: dict[tuple, dict] = {}
        self.q: queue.Queue = queue.Queue()
        self.saved: list[str] = []
        threading.Thread(target=self._worker, daemon=True).start()

    def add(self, x: XritFile, img: Image.Image) -> None:
        m = _NAME.match(x.name)
        if not m:
            return
        key = (m["mode"], m["chan"], m["date"], m["time"])
        # a new product on the same channel means the previous one is finished
        for k in [k for k in self.products if k[:2] == key[:2] and k != key]:
            self._emit(k)
        p = self.products.setdefault(key, {"segs": {}, "t": time.time()})
        p["segs"][int(m["seg"])] = img
        if len(p["segs"]) >= LRIT_SEGMENTS:
            self._emit(key)

    def flush(self) -> None:
        for k in list(self.products):
            self._emit(k)
        self.q.join()

    def _emit(self, key) -> None:
        p = self.products.pop(key, None)
        if p:
            self.q.put((key, p["segs"]))

    def _worker(self) -> None:
        while True:
            key, segs = self.q.get()
            try:
                self._save(key, segs)
            except Exception:
                pass
            self.q.task_done()

    def _save(self, key, segs) -> None:
        mode, chan, date, tm = key
        w = max(s.size[0] for s in segs.values())
        h = max(s.size[1] for s in segs.values())
        n = max(LRIT_SEGMENTS, max(segs))
        full = Image.new("L", (w, h * n))
        for i, s in segs.items():
            full.paste(s, (0, h * (i - 1)))
        d = os.path.join(self.out_dir, date, mode)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{self.sat}_{mode}_{chan}_{date}_{tm}.png")
        full.save(path)
        self.saved.append(path)
        if self.on_image:
            self.on_image(path, {"mode": mode, "channel": chan, "segments": len(segs), "of": n})


# --------------------------------------------------------------------------- demultiplexer


@dataclass
class DemuxStats:
    vcdus: int = 0
    vcdu_gaps: int = 0
    packets: int = 0
    crc_errors: int = 0
    files_ok: int = 0
    files_bad: int = 0
    decrypt_fail: int = 0
    images: int = 0
    other_files: int = 0
    last_file: str = ""


class _Channel:
    def __init__(self):
        self.counter = None
        self.buf = b""
        self.synced = False
        self.tp: dict[int, list] = {}  # apid -> [bytearray, ok]


class Demux:
    """Turns VCDUs into decrypted xRIT files and assembled images."""

    def __init__(self, out_dir: str, keys: dict[int, bytes] | None = None, on_image=None, on_file=None,
                 save_other: bool = True):
        self.keys = keys if keys is not None else load_keys()
        self.out_dir = out_dir
        self.images = ImageAssembler(out_dir, on_image)
        self.on_file = on_file
        self.save_other = save_other
        self.ch: dict[int, _Channel] = defaultdict(_Channel)
        self.stats = DemuxStats()
        self.lock = threading.Lock()

    # VCDU (892 bytes) ------------------------------------------------------
    def push(self, vcdu: bytes) -> None:
        if len(vcdu) < 10:
            return
        vcid = vcdu[1] & 0x3F
        if vcid == 63:
            return
        self.stats.vcdus += 1
        c = self.ch[vcid]
        cnt = int.from_bytes(vcdu[2:5], "big")
        if c.counter is not None and cnt != (c.counter + 1) % (1 << 24):
            self.stats.vcdu_gaps += 1
            c.synced = False
            c.buf = b""
            for st in c.tp.values():
                st[1] = False  # a packet went missing inside this file
        c.counter = cnt
        fhp = ((vcdu[6] & 0x07) << 8) | vcdu[7]
        zone = vcdu[8:]
        if not c.synced:
            if fhp == 0x7FF:
                return
            c.buf = zone[fhp:]
            c.synced = True
        elif fhp == 0x7FF:
            c.buf += zone
        else:
            # finish whatever packet was pending, then realign on the pointer
            self._parse(c, c.buf + zone[:fhp], final=True)
            c.buf = zone[fhp:]
        c.buf = self._parse(c, c.buf)

    def _parse(self, c: _Channel, buf: bytes, final: bool = False) -> bytes:
        while len(buf) >= 6:
            ln = int.from_bytes(buf[4:6], "big") + 1
            if len(buf) < 6 + ln:
                break
            self._packet(c, buf[:6 + ln])
            buf = buf[6 + ln:]
        return b"" if final else buf

    # CP_PDU -------------------------------------------------------------------
    def _packet(self, c: _Channel, pkt: bytes) -> None:
        apid = ((pkt[0] & 0x07) << 8) | pkt[1]
        if apid == FILL_APID:
            return
        seq = pkt[2] >> 6
        payload = pkt[6:]
        if apid == 0 and len(payload) <= 2:   # EOF marker after a file
            return
        self.stats.packets += 1
        ok = len(payload) >= 2 and crc16(payload[:-2]) == int.from_bytes(payload[-2:], "big")
        if not ok:
            self.stats.crc_errors += 1
        data = payload[:-2]
        if seq in (1, 3):            # FIRST / SINGLE
            c.tp[apid] = [bytearray(data), ok]
        elif apid in c.tp:           # CONTINUE / LAST
            c.tp[apid][0] += data
            c.tp[apid][1] &= ok
        else:
            return
        if seq in (2, 3):            # LAST / SINGLE
            buf, good = c.tp.pop(apid)
            self._tp_file(bytes(buf), good)

    # TP_File -> S_PDU -> xRIT ----------------------------------------------
    def _tp_file(self, tp: bytes, good: bool) -> None:
        if len(tp) < 10:
            return
        length = int.from_bytes(tp[2:10], "big") // 8
        body = tp[10:]
        if not good or len(body) < length:
            self.stats.files_bad += 1
            return
        try:
            x = XritFile.parse(body[:length])
        except Exception:
            self.stats.files_bad += 1
            return
        if not x.decrypt(self.keys):
            self.stats.decrypt_fail += 1
            return
        self.stats.files_ok += 1
        self.stats.last_file = x.name
        self.handle_file(x)

    def handle_file(self, x: XritFile) -> None:
        if x.file_type == 0 and x.name.startswith("IMG"):
            img = decode_image(x)
            if img is not None:
                self.stats.images += 1
                self.images.add(x, img)
                return
        self.stats.other_files += 1
        if self.save_other and x.name:
            self._save_other(x)

    def _save_other(self, x: XritFile) -> None:
        d = x.data
        ext = ("png" if d[:4] == b"\x89PNG" else "gif" if d[:3] == b"GIF" else "jpg" if d[:2] == b"\xff\xd8"
               else "txt" if x.file_type == 2 else "bin")
        stem = os.path.splitext(os.path.basename(x.name))[0]
        m = re.search(r"_(\d{8})_", x.name)
        sub = os.path.join(self.out_dir, m.group(1) if m else "misc", "ADD")
        os.makedirs(sub, exist_ok=True)
        path = os.path.join(sub, f"{stem}.{ext}")
        with open(path, "wb") as f:
            f.write(d)
        if self.on_file:
            self.on_file(path)

    def flush(self) -> None:
        self.images.flush()


# --------------------------------------------------------------------------- packetiser (simulator / tests)


def encrypt_xrit(raw: bytes, key_index: int, keys: dict[int, bytes]) -> bytes:
    """Set the key-index header and DES-encrypt the data field (inverse of XritFile.decrypt)."""
    x = XritFile.parse(raw)
    total = int.from_bytes(raw[4:8], "big")
    hdr = bytearray(raw[:total])
    off = int.from_bytes(hdr[1:3], "big")
    while off + 3 <= total:
        if hdr[off] == 7:
            ln = int.from_bytes(hdr[off + 1:off + 3], "big")
            hdr[off + ln - 2:off + ln] = key_index.to_bytes(2, "big")
            break
        off += int.from_bytes(hdr[off + 1:off + 3], "big")
    pad = (-len(x.data)) % 8
    enc = DES.new(keys[key_index], DES.MODE_ECB).encrypt(x.data + b"\x00" * pad)
    hdr[8:16] = (len(enc) * 8).to_bytes(8, "big")
    return bytes(hdr) + enc


def make_xrit(name: str, data: bytes, file_type: int = 0, image: tuple | None = None) -> bytes:
    """Minimal xRIT file: primary header, optional image structure, annotation, key header (index 0)."""
    hdrs = b""
    if image:
        bpp, cols, lines, comp = image
        hdrs += bytes([1]) + (9).to_bytes(2, "big") + bytes([bpp]) + cols.to_bytes(2, "big") + \
            lines.to_bytes(2, "big") + bytes([comp])
    nm = name.encode()
    hdrs += bytes([4]) + (3 + len(nm)).to_bytes(2, "big") + nm
    hdrs += bytes([7]) + (7).to_bytes(2, "big") + b"\x00\x00\x00\x00"
    total = 16 + len(hdrs)
    prim = bytes([0]) + (16).to_bytes(2, "big") + bytes([file_type]) + total.to_bytes(4, "big") + \
        (len(data) * 8).to_bytes(8, "big")
    return prim + hdrs + data


def packetise(files: list[bytes], vcid: int = 0, scid: int = 195, apid: int = 10, start_counter: int = 0,
              max_packet: int = 8190) -> list[bytes]:
    """xRIT files -> TP_Files -> CP_PDUs (with CRC) -> M_PDUs -> 892-byte VCDUs."""
    stream = bytearray()
    starts = []
    pseq = 0
    for fi, raw in enumerate(files):
        tp = fi.to_bytes(2, "big") + (len(raw) * 8).to_bytes(8, "big") + raw
        chunks = [tp[i:i + max_packet] for i in range(0, len(tp), max_packet)]
        for ci, ch in enumerate(chunks):
            seq = 3 if len(chunks) == 1 else 1 if ci == 0 else 2 if ci == len(chunks) - 1 else 0
            payload = ch + crc16(ch).to_bytes(2, "big")
            hdr = ((apid & 0x7FF) | 0).to_bytes(2, "big") + (((seq << 14) | (pseq & 0x3FFF))).to_bytes(2, "big") + \
                (len(payload) - 1).to_bytes(2, "big")
            starts.append(len(stream))
            stream += hdr + payload
            pseq += 1
    zone = 884
    # pad with a fill packet so the last zone is complete
    rem = (-len(stream)) % zone
    if rem:
        if rem < 7:
            rem += zone
        starts.append(len(stream))
        stream += (0x07FF).to_bytes(2, "big") + (0xC000).to_bytes(2, "big") + (rem - 7).to_bytes(2, "big") + \
            b"\x00" * (rem - 6)
    vcdus = []
    sset = sorted(starts)
    si = 0
    for k in range(len(stream) // zone):
        lo, hi = k * zone, (k + 1) * zone
        while si < len(sset) and sset[si] < lo:
            si += 1
        fhp = sset[si] - lo if si < len(sset) and sset[si] < hi else 0x7FF
        c = start_counter + k
        h = bytes([0x40 | ((scid >> 2) & 0x3F), ((scid & 3) << 6) | vcid, (c >> 16) & 255, (c >> 8) & 255, c & 255, 0])
        vcdus.append(h + fhp.to_bytes(2, "big") + bytes(stream[lo:hi]))
    return vcdus
