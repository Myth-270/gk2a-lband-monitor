"""Receive pipeline, per-CADU logging and long-run link statistics (original).

Everything is timed on the *stream clock* (samples consumed / sample rate),
so a live run and a replay of its recorded IQ give identical statistics.
Wall-clock UTC is logged next to it for cross-checking with other tools.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import math
import os
import queue
import threading
import time
from collections import Counter, deque
from dataclasses import asdict, dataclass, field

import numpy as np

from . import ccsds
from .dsp import Demodulator, DemodConfig, esn0_from_soft
from .sources import Source
from .viterbi import VARIANTS, StreamingViterbi

CADU_FIELDS = [
    "idx", "utc", "t_stream_s", "scid", "vcid", "vc_counter", "vc_gap", "esn0_db", "ebn0_db",
    "viterbi_ber", "asm_errors", "inverted", "rs_ok", "rs_cw0", "rs_cw1", "rs_cw2", "rs_cw3",
    "rs_total", "freq_offset_hz", "carrier_lock", "code_variant",
]
MINUTE_FIELDS = [
    "minute_utc", "locked_s", "cadus", "rs_ok", "rs_fail", "rs_corrections", "frames_lost",
    "esn0_mean_db", "esn0_min_db", "esn0_max_db", "viterbi_ber_mean",
]
EVENT_FIELDS = ["utc", "t_stream_s", "event", "detail"]


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


@dataclass
class RxConfig:
    symbol_rate: float = 128e3
    rrc_alpha: float = 0.5
    if_offset: float = 0.0
    lock_timeout_s: float = 2.0          # no good CADU for this long = lock lost
    code_variant: int | None = None      # None = auto-detect
    out_dir: str = "runs"
    write_cadu: bool = True
    record_iq: bool = False
    fill_vcid: int = 63
    label: str = ""
    save: bool = True                    # False = statistics in memory only, no files


@dataclass
class LinkStats:
    """Long-run statistics, all times in stream seconds."""
    run_s: float = 0.0
    first_lock_s: float | None = None
    locked_s: float = 0.0
    lock_losses: int = 0
    outages: list = field(default_factory=list)   # (start_s, duration_s)
    reacq_s: list = field(default_factory=list)   # duration of each outage that ended
    cadus: int = 0
    rs_ok: int = 0
    rs_fail: int = 0
    rs_corrections: int = 0
    frames_lost: int = 0
    vcid: Counter = field(default_factory=Counter)
    esn0: list = field(default_factory=list)      # per good CADU (kept for percentiles)
    ber: list = field(default_factory=list)
    last_good_s: float | None = None
    dropped_samples: int = 0

    def summary(self) -> dict:
        def pct(a, q):
            return float(np.percentile(a, q)) if a else None
        ongoing = 0.0
        if self.last_good_s is not None and self.run_s - self.last_good_s > 0:
            ongoing = self.run_s - self.last_good_s
        span = self.run_s - (self.first_lock_s or 0.0)
        e = [x for x in self.esn0 if not math.isnan(x)]
        data_ok = sum(v for k, v in self.vcid.items() if k != 63)  # fill frames carry no counter loss
        return {
            "run_s": round(self.run_s, 3),
            "first_lock_s": None if self.first_lock_s is None else round(self.first_lock_s, 3),
            "locked_s": round(self.locked_s, 3),
            "uptime_pct_of_run": round(100 * self.locked_s / self.run_s, 3) if self.run_s else 0.0,
            "uptime_pct_after_first_lock": round(100 * self.locked_s / span, 3) if span > 0 else 0.0,
            "lock_losses": self.lock_losses,
            "outage_longest_s": round(max([d for _, d in self.outages] + [ongoing, 0.0]), 3),
            "reacquire_mean_s": round(float(np.mean(self.reacq_s)), 3) if self.reacq_s else None,
            "cadus": self.cadus,
            "rs_ok": self.rs_ok,
            "rs_fail": self.rs_fail,
            "rs_ok_pct": round(100 * self.rs_ok / self.cadus, 3) if self.cadus else 0.0,
            "rs_corrections": self.rs_corrections,
            "frames_lost_vc_counter": self.frames_lost,
            "frame_loss_pct": round(100 * self.frames_lost / (self.frames_lost + data_ok), 4)
            if (self.frames_lost + data_ok) else 0.0,
            "esn0_db": {"mean": pct(e, 50) and round(float(np.mean(e)), 3), "p5": pct(e, 5), "median": pct(e, 50),
                        "p95": pct(e, 95)},
            "ebn0_db_mean": round(float(np.mean(e)) + 3.0103, 3) if e else None,
            "viterbi_ber": {"mean": float(np.mean(self.ber)) if self.ber else None,
                            "p95": pct(self.ber, 95)},
            "vcid_counts": {str(k): v for k, v in sorted(self.vcid.items())},
            "dropped_samples": self.dropped_samples,
        }


class Receiver:
    def __init__(self, source: Source, cfg: RxConfig):
        self.source = source
        self.cfg = cfg
        fs = source.info.fs
        self.demod = Demodulator(DemodConfig(fs=fs, symbol_rate=cfg.symbol_rate, if_offset=cfg.if_offset,
                                             rrc_alpha=cfg.rrc_alpha))
        self.vit = StreamingViterbi(variant=cfg.code_variant)
        self.sync = ccsds.FrameSync()
        self.stats = LinkStats()
        self.lock = threading.RLock()
        self.running = False
        self.finished = False
        self.error: str | None = None
        self.start_utc = utcnow()
        self.samples = 0
        self.recent = deque(maxlen=200)            # recent CADU rows for the UI
        self.history = deque(maxlen=3600)          # 1 s bins
        self.events = deque(maxlen=200)
        self.spectrum = np.zeros(256, dtype=np.float32) - 100
        self._spec_next = 0.0
        self._vc_last: dict[int, int] = {}
        self._minute: dict | None = None
        self._sec: dict | None = None
        self._frame_locked = False
        self._unlocked_windows = 0
        self._rs_fail_run = 0
        self._esn0_now = float("nan")
        self._ber_now = float("nan")
        stamp = self.start_utc.strftime("%Y%m%dT%H%M%SZ")
        name = stamp + (("_" + cfg.label) if cfg.label else "")
        self.vcdu_sinks: list = []               # callables receiving each good 892-byte VCDU
        if cfg.save:
            self.run_dir = os.path.abspath(os.path.join(cfg.out_dir, name))
            os.makedirs(self.run_dir, exist_ok=True)
        else:
            self.run_dir = None
        self._open_files()
        self.event("start", f"source={source.info.kind} fs={fs:.0f} center={source.info.center:.0f} "
                            f"{source.info.detail}")

    # ------------------------------------------------------------------ files
    def _open_files(self) -> None:
        d = self.run_dir
        if d is None:  # not saving: same code path, files go nowhere
            nul = os.devnull
            self._f_cadu, self._f_min, self._f_evt = (open(nul, "w", newline="") for _ in range(3))
            self._w_cadu = csv.DictWriter(self._f_cadu, CADU_FIELDS)
            self._w_min = csv.DictWriter(self._f_min, MINUTE_FIELDS)
            self._w_evt = csv.DictWriter(self._f_evt, EVENT_FIELDS)
            self._f_bin = self._f_vcdu = self._f_iq = None
            return
        self._f_cadu = open(os.path.join(d, "cadus.csv"), "w", newline="")
        self._w_cadu = csv.DictWriter(self._f_cadu, CADU_FIELDS)
        self._w_cadu.writeheader()
        self._f_min = open(os.path.join(d, "minutes.csv"), "w", newline="")
        self._w_min = csv.DictWriter(self._f_min, MINUTE_FIELDS)
        self._w_min.writeheader()
        self._f_evt = open(os.path.join(d, "events.csv"), "w", newline="")
        self._w_evt = csv.DictWriter(self._f_evt, EVENT_FIELDS)
        self._w_evt.writeheader()
        self._f_bin = open(os.path.join(d, "frames.cadu"), "wb") if self.cfg.write_cadu else None
        # raw 892-byte VCDUs: xrit-rx can replay this with input = file
        self._f_vcdu = open(os.path.join(d, "frames.vcdu"), "wb") if self.cfg.write_cadu else None
        fmt = self.source.info.fmt
        self._f_iq = open(os.path.join(d, f"baseband.{fmt}"), "wb") if self.cfg.record_iq else None

    def _close_files(self) -> None:
        for f in (self._f_cadu, self._f_min, self._f_evt, self._f_bin, self._f_vcdu, self._f_iq):
            if f:
                f.close()

    # ------------------------------------------------------------------ helpers
    @property
    def t_stream(self) -> float:
        return self.samples / self.source.info.fs

    def utc_at(self, t: float) -> dt.datetime:
        return self.start_utc + dt.timedelta(seconds=t)

    def event(self, name: str, detail: str = "") -> None:
        t = self.t_stream
        row = {"utc": iso(self.utc_at(t)), "t_stream_s": f"{t:.3f}", "event": name, "detail": detail}
        with self.lock:
            self.events.append(row)
            self._w_evt.writerow(row)
            self._f_evt.flush()

    # ------------------------------------------------------------------ run
    def run(self) -> None:
        self.running = True
        q: queue.Queue = queue.Queue(maxsize=64)

        def reader():
            try:
                while self.running:
                    x = self.source.read()
                    if x is None:
                        break
                    try:
                        q.put(x, timeout=None if not self.source.realtime else 0.5)
                    except queue.Full:
                        with self.lock:
                            self.stats.dropped_samples += len(x)
                            self.samples += len(x)
            except Exception as e:  # pragma: no cover
                self.error = f"source: {e}"
            q.put(None)

        try:
            self.source.start()
        except Exception as e:
            self.error = str(e)
            self.event("error", str(e))
            self.running = False
            self.finished = True
            self._close_files()
            raise
        threading.Thread(target=reader, daemon=True).start()
        last_summary = time.monotonic()
        try:
            while self.running:
                x = q.get()
                if x is None:
                    break
                self._process(x)
                if time.monotonic() - last_summary > 10:
                    self.write_summary()
                    last_summary = time.monotonic()
        except Exception as e:
            self.error = f"pipeline: {e}"
            self.event("error", self.error)
            raise
        finally:
            self.running = False
            self.source.stop()
            self._finish()

    def stop(self) -> None:
        self.running = False

    def _finish(self) -> None:
        with self.lock:
            self._update_lock(final=True)
            self._flush_second(force=True)
            self._flush_minute(force=True)
        self.event("stop", "")
        self.write_summary()
        self._close_files()
        self.finished = True

    def _process(self, x: np.ndarray) -> None:
        if self._f_iq:
            self._f_iq.write(self._raw_bytes(x))
        self._update_spectrum(x)
        sym = self.demod.process(x)
        with self.lock:
            self.samples += len(x)
        soft = sym.real.astype(np.float32)
        if len(soft) > 2048:
            self._esn0_now = esn0_from_soft(soft[-8192:])
        for bits, errs, s, ber in self.vit.push(soft):
            self._ber_now = ber
            for fr in self.sync.push(bits, errs, s):
                self._handle_frame(fr)
            # frames keep arriving but none pass RS (e.g. after a one-symbol timing slip):
            # drop frame sync and re-probe the code variant instead of waiting for a lucky slip back
            if self._rs_fail_run >= 6 and self.cfg.code_variant is None:
                self.vit.resync()
                self.sync.locked = False
                self._rs_fail_run = 0
            # if Viterbi is happy but no frame ever syncs, re-probe the code variant
            if not self.sync.locked:
                self._unlocked_windows += 1
                if self._unlocked_windows > 8 and self.cfg.code_variant is None:
                    self.vit.resync()
                    self._unlocked_windows = 0
            else:
                self._unlocked_windows = 0
        with self.lock:
            self._update_lock()
            self._tick_second()

    def _raw_bytes(self, x: np.ndarray) -> bytes:
        fmt = self.source.info.fmt
        v = np.empty(2 * len(x), dtype=np.float32)
        v[0::2], v[1::2] = x.real, x.imag
        if fmt == "cu8":
            return np.clip(np.round(v * 128 + 127.4), 0, 255).astype(np.uint8).tobytes()
        if fmt == "cs8":
            return np.clip(np.round(v * 128), -128, 127).astype(np.int8).tobytes()
        if fmt == "cs16":
            return np.clip(np.round(v * 32768), -32768, 32767).astype(np.int16).tobytes()
        return v.tobytes()

    def _update_spectrum(self, x: np.ndarray) -> None:
        if self.t_stream < self._spec_next or len(x) < 4096:
            return
        self._spec_next = self.t_stream + 0.25
        n = 2048
        segs = x[: (len(x) // n) * n].reshape(-1, n)[:8]
        p = np.mean(np.abs(np.fft.fft(segs * np.hanning(n), axis=1)) ** 2, axis=0)
        p = np.fft.fftshift(10 * np.log10(p + 1e-20))
        p = p.reshape(256, -1).mean(axis=1).astype(np.float32)
        with self.lock:
            self.spectrum = p if self.spectrum.max() < -90 else 0.7 * self.spectrum + 0.3 * p

    # ------------------------------------------------------------------ frames
    def _handle_frame(self, fr: ccsds.SyncedFrame) -> None:
        frame = ccsds.derandomize(fr.frame)
        rs = ccsds.rs_decode(frame)
        hdr = ccsds.VCDUHeader.parse(rs.data)
        t = (self.vit_bit_time(fr.bits_start))
        esn0 = esn0_from_soft(fr.soft)
        ber = fr.sym_errors / (2 * ccsds.CADU_BITS)
        gap = ""
        with self.lock:
            st = self.stats
            st.cadus += 1
            if rs.ok:
                st.rs_ok += 1
                self._rs_fail_run = 0
                st.rs_corrections += rs.total
                st.vcid[hdr.vcid] += 1
                if hdr.vcid != self.cfg.fill_vcid:
                    last = self._vc_last.get(hdr.vcid)
                    if last is not None:
                        g = (hdr.counter - last - 1) % (1 << 24)
                        if g > 100000:   # counter reset / reordering, do not count as loss
                            g = 0
                        st.frames_lost += g
                        gap = g
                    self._vc_last[hdr.vcid] = hdr.counter
                if not math.isnan(esn0):
                    st.esn0.append(esn0)
                st.ber.append(ber)
                self._good_frame(t)
            else:
                st.rs_fail += 1
                self._rs_fail_run += 1
            row = {
                "idx": st.cadus, "utc": iso(self.utc_at(t)), "t_stream_s": f"{t:.4f}",
                "scid": hdr.scid if rs.ok else "", "vcid": hdr.vcid if rs.ok else "",
                "vc_counter": hdr.counter if rs.ok else "", "vc_gap": gap,
                "esn0_db": f"{esn0:.3f}", "ebn0_db": f"{esn0 + 3.0103:.3f}", "viterbi_ber": f"{ber:.5f}",
                "asm_errors": fr.asm_errors, "inverted": int(fr.inverted), "rs_ok": int(rs.ok),
                "rs_cw0": rs.corrections[0], "rs_cw1": rs.corrections[1], "rs_cw2": rs.corrections[2],
                "rs_cw3": rs.corrections[3], "rs_total": rs.total if rs.ok else -1,
                "freq_offset_hz": f"{self.demod.freq_offset_hz:.1f}",
                "carrier_lock": f"{self.demod.carrier_lock:.3f}", "code_variant": self.vit.variant,
            }
            self._w_cadu.writerow(row)
            self.recent.append(row)
            self._minute_add(t, row, rs.ok, esn0, ber, gap)
            self._sec_add(rs.ok, esn0, ber)
        if rs.ok and self._f_bin:
            # SatDump-style CADU: ASM + derandomised, RS-corrected frame
            corrected = self._reinterleave(frame, rs)
            self._f_bin.write(bytes([0x1A, 0xCF, 0xFC, 0x1D]) + corrected.tobytes())
        if rs.ok:
            vcdu = rs.data.tobytes()
            if self._f_vcdu:
                self._f_vcdu.write(vcdu)
            for sink in self.vcdu_sinks:
                try:
                    sink(vcdu)
                except Exception:
                    pass
        if self.stats.cadus % 64 == 0:
            self._f_cadu.flush()

    @staticmethod
    def _reinterleave(frame: np.ndarray, rs: ccsds.RSResult) -> np.ndarray:
        out = frame.copy()
        out[: ccsds.VCDU_BYTES] = rs.data
        return out

    def vit_bit_time(self, bit_index: int) -> float:
        # decoded bit k <-> channel symbols 2k, 2k+1 (+ demod group delay, < 1 ms)
        return (2 * (bit_index + self.vit.M)) / self.cfg.symbol_rate

    # ------------------------------------------------------------------ lock tracking
    def _good_frame(self, t: float) -> None:
        st = self.stats
        T = self.cfg.lock_timeout_s
        if st.first_lock_s is None:
            st.first_lock_s = t
            self._frame_locked = True
            self.event("lock", f"first lock after {t:.2f} s")
        elif st.last_good_s is not None:
            d = t - st.last_good_s
            if d <= T:
                st.locked_s += max(d, 0.0)
            else:
                st.reacq_s.append(d)
                if self._frame_locked:  # loss not yet reported by the timer
                    st.lock_losses += 1
                    st.outages.append((st.last_good_s, d))
                else:
                    st.outages[-1] = (st.last_good_s, d)
                self._frame_locked = True
                self.event("lock", f"reacquired after {d:.2f} s outage")
        st.last_good_s = t

    def _update_lock(self, final: bool = False) -> None:
        st = self.stats
        st.run_s = self.t_stream
        if st.last_good_s is None or not self._frame_locked:
            return
        if self.t_stream - st.last_good_s > self.cfg.lock_timeout_s or final:
            if final and self.t_stream - st.last_good_s <= self.cfg.lock_timeout_s:
                st.locked_s += self.t_stream - st.last_good_s
                return
            self._frame_locked = False
            st.lock_losses += 1
            st.outages.append((st.last_good_s, self.t_stream - st.last_good_s))
            self.event("unlock", f"no valid CADU for {self.cfg.lock_timeout_s:.1f} s")

    # ------------------------------------------------------------------ aggregates
    def _sec_add(self, ok, esn0, ber):
        s = self._sec_bucket()
        s["cadus"] += 1
        s["rs_fail"] += 0 if ok else 1
        if ok and not math.isnan(esn0):
            s["esn0"].append(esn0)
            s["ber"].append(ber)

    def _sec_bucket(self):
        sec = int(self.t_stream)
        if self._sec is None or self._sec["t"] != sec:
            self._flush_second()
            self._sec = {"t": sec, "cadus": 0, "rs_fail": 0, "esn0": [], "ber": []}
        return self._sec

    def _tick_second(self):
        self._sec_bucket()

    def _flush_second(self, force: bool = False):
        s = self._sec
        if not s:
            return
        self.history.append({
            "t": s["t"], "utc": iso(self.utc_at(s["t"])), "cadus": s["cadus"], "rs_fail": s["rs_fail"],
            "esn0": round(float(np.mean(s["esn0"])), 3) if s["esn0"] else None,
            "esn0_demod": None if math.isnan(self._esn0_now) else round(self._esn0_now, 3),
            "ber": round(float(np.mean(s["ber"])), 5) if s["ber"] else None,
            "locked": int(self._frame_locked),
            "freq": round(self.demod.freq_offset_hz, 1),
        })
        self._sec = None

    def _minute_add(self, t, row, ok, esn0, ber, gap):
        m = self.utc_at(t).replace(second=0, microsecond=0)
        if self._minute is None or self._minute["m"] != m:
            self._flush_minute()
            self._minute = {"m": m, "cadus": 0, "rs_ok": 0, "rs_fail": 0, "corr": 0, "lost": 0, "esn0": [],
                            "ber": [], "locked_at_start": self.stats.locked_s}
        b = self._minute
        b["cadus"] += 1
        if ok:
            b["rs_ok"] += 1
            b["corr"] += int(row["rs_total"])
            b["lost"] += gap or 0
            if not math.isnan(esn0):
                b["esn0"].append(esn0)
            b["ber"].append(ber)
        else:
            b["rs_fail"] += 1

    def _flush_minute(self, force: bool = False):
        b = self._minute
        if not b:
            return
        e = b["esn0"]
        self._w_min.writerow({
            "minute_utc": b["m"].strftime("%Y-%m-%dT%H:%MZ"),
            "locked_s": f"{self.stats.locked_s - b['locked_at_start']:.2f}",
            "cadus": b["cadus"], "rs_ok": b["rs_ok"], "rs_fail": b["rs_fail"], "rs_corrections": b["corr"],
            "frames_lost": b["lost"],
            "esn0_mean_db": f"{np.mean(e):.3f}" if e else "", "esn0_min_db": f"{np.min(e):.3f}" if e else "",
            "esn0_max_db": f"{np.max(e):.3f}" if e else "",
            "viterbi_ber_mean": f"{np.mean(b['ber']):.5f}" if b["ber"] else "",
        })
        self._f_min.flush()
        self._minute = None

    # ------------------------------------------------------------------ api
    def write_summary(self) -> dict:
        with self.lock:
            s = {
                "software": "lrit-monitor",
                "start_utc": iso(self.start_utc),
                "source": asdict(self.source.info),
                "config": asdict(self.cfg),
                "demod": {"decimation": self.demod.D, "fs_demod": self.demod.fs_d, "sps": self.demod.sps},
                "code_variant": dict(zip(("symbol_offset", "swap_ab", "invert_b"), VARIANTS[self.vit.variant])),
                "stats": self.stats.summary(),
            }
        if self.run_dir is None:
            return s
        tmp = os.path.join(self.run_dir, "session.json.tmp")
        with open(tmp, "w") as f:
            json.dump(s, f, indent=2, default=str)
        os.replace(tmp, os.path.join(self.run_dir, "session.json"))
        return s

    def status(self) -> dict:
        with self.lock:
            st = self.stats
            c = self.demod.const[-256:]
            return {
                "utc": iso(utcnow()),
                "start_utc": iso(self.start_utc),
                "running": self.running,
                "finished": self.finished,
                "error": self.error,
                "run_dir": self.run_dir,
                "source": asdict(self.source.info),
                "t_stream_s": round(self.t_stream, 3),
                "signal_hz": self.source.info.center + self.cfg.if_offset,
                "frame_lock": self._frame_locked,
                "viterbi_sync": self.vit.synced,
                "carrier_lock": round(self.demod.carrier_lock, 3),
                "freq_offset_hz": round(self.demod.freq_offset_hz, 1),
                "esn0_db": None if math.isnan(self._esn0_now) else round(self._esn0_now, 2),
                "ebn0_db": None if math.isnan(self._esn0_now) else round(self._esn0_now + 3.0103, 2),
                "viterbi_ber": None if math.isnan(self._ber_now) else round(self._ber_now, 5),
                "code_variant": self.vit.variant,
                "stats": st.summary(),
                "constellation": np.round(np.stack([c.real, c.imag], 1), 3).tolist(),
                "spectrum": {"center_hz": self.source.info.center, "fs": self.source.info.fs,
                             "db": np.round(self.spectrum, 1).tolist()},
            }
