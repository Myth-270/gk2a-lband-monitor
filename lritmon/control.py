"""Receiver lifecycle for the app mode: pick a device, start, stop, restart (original)."""
from __future__ import annotations

import threading
import time

import os
import tempfile
from dataclasses import asdict

from . import devices, outputs, settings, sources, xrit
from .receiver import Receiver, RxConfig

GK2A_LRIT_HZ = 1692.14e6

DEFAULTS = {
    "device": "rtlsdr", "serial": None, "freq": GK2A_LRIT_HZ, "offset": 250e3, "rate": None,
    "gain": 40.0, "lna": 32, "vga": 30, "amp": False, "bias_tee": False, "ppm": 0,
    "file": None, "format": "cs8", "throttle": True, "label": "", "record_iq": False,
    "duration": 0, "out": "runs", "code_variant": None, "lock_timeout": 2.0,
    "symbol_rate": 128e3, "rrc_alpha": 0.5, "write_cadu": True, "soapy_args": "", "save": True,
}


def build_receiver(p: dict) -> Receiver:
    p = {**DEFAULTS, **{k: v for k, v in p.items() if v is not None}}
    tuned = float(p["freq"]) + float(p["offset"])
    dev = p["device"]
    serial = p["serial"] if p["serial"] not in ("", "usb", None) else None
    if dev == "rtlsdr":
        src = sources.rtlsdr(tuned, fs=float(p["rate"] or 1.024e6), gain=float(p["gain"]), ppm=int(p["ppm"]),
                             bias_tee=bool(p["bias_tee"]), device=serial)
    elif dev == "hackrf":
        src = sources.hackrf(tuned, fs=float(p["rate"] or 2.0e6), lna=int(p["lna"]), vga=int(p["vga"]),
                             amp=bool(p["amp"]), bias_tee=bool(p["bias_tee"]), serial=serial)
    elif dev == "soapy":
        src = sources.SoapySource(tuned, fs=float(p["rate"] or 2.0e6), args=p["soapy_args"],
                                  gain=float(p["gain"]), bias_tee=bool(p["bias_tee"]))
    elif dev == "file":
        if not p["file"] or not p["rate"]:
            raise ValueError("a file needs a path and a sample rate")
        src = sources.FileSource(p["file"], fs=float(p["rate"]), fmt=p["format"], center=tuned,
                                 throttle=bool(p["throttle"]))
    else:
        raise ValueError(f"unknown device {dev!r}")
    cfg = RxConfig(symbol_rate=float(p["symbol_rate"]), rrc_alpha=float(p["rrc_alpha"]), if_offset=-float(p["offset"]),
                   code_variant=p["code_variant"], out_dir=p["out"], record_iq=bool(p["record_iq"]),
                   write_cadu=bool(p["write_cadu"]), label=str(p["label"]), lock_timeout_s=float(p["lock_timeout"]),
                   save=bool(p["save"]))
    return Receiver(src, cfg)


class Controller:
    def __init__(self, rx: Receiver | None = None, out: str | None = None):
        self.rx = rx
        self.settings = settings.load()
        self.out = out or self.settings["save_dir"]
        self.udp = None
        self.tcp = None
        self.output_note = ""
        self.latest_image: dict | None = None
        self.demux = None
        self.key_error = ""
        self.key_file = None
        self._fetching = False
        self._make_demux()
        self.apply_outputs()
        self.params: dict = {}
        self.lock = threading.Lock()
        self._scan = {"devices": [], "tools": {}, "scanned_utc": None}
        self._thread: threading.Thread | None = None
        self.last_error: str | None = None

    # -------------------------------------------------------------- settings / outputs
    def update_settings(self, upd: dict) -> dict:
        self.settings = settings.save(upd)
        self.out = self.settings["save_dir"] or self.out
        self.apply_outputs()
        if "key_dir" in upd:  # reload keys
            self.demux.flush()
            self._make_demux()
            if self.rx:
                self.rx.vcdu_sinks = [x for x in (self.demux.push, self.udp, self.tcp) if x is not None]
        return self.settings_view()

    def apply_outputs(self) -> None:
        s = self.settings
        notes = []
        if s["udp_out"] and (self.udp is None or f"{self.udp.addr[0]}:{self.udp.addr[1]}" != s["udp_target"]):
            try:
                self.udp = outputs.UdpSender(s["udp_target"])
            except (OSError, ValueError) as e:
                self.udp = None
                notes.append(f"UDP output: {e}")
        elif not s["udp_out"]:
            self.udp = None
        if s["osp_server"] and (self.tcp is None or self.tcp.port != s["osp_port"]):
            if self.tcp:
                self.tcp.close()
            try:
                self.tcp = outputs.TcpServer(s["osp_port"])
            except OSError as e:
                self.tcp = None
                notes.append(f"TCP port {s['osp_port']} unavailable ({e.strerror})")
        elif not s["osp_server"] and self.tcp:
            self.tcp.close()
            self.tcp = None
        self.output_note = "; ".join(notes)
        if self.rx:
            self._attach(self.rx)

    # -------------------------------------------------------------- image decoding
    def image_dir(self) -> str:
        """Decoded images go here. With "Save images" off they go to a temp folder,
        where only the newest image is kept so the UI can still show it."""
        if self.settings.get("save_images", True):
            return self.settings.get("images_dir") or os.path.join(self.settings["save_dir"] or self.out, "images")
        return os.path.join(tempfile.gettempdir(), "lrit-monitor-images")

    def _make_demux(self) -> None:
        keys, self.key_file, self.key_error = xrit.load_station_keys(self.settings.get("key_dir", ""))
        if self.key_file is None and not self._fetching:
            self._fetching = True
            self.key_error = "no KMA key file yet: downloading KMA's sample key…"
            threading.Thread(target=self._fetch_key, daemon=True).start()
        self.demux = xrit.Demux(self.image_dir(), keys=keys, on_image=self._on_image, on_file=self._on_file)

    def _fetch_key(self) -> None:
        try:
            xrit.fetch_sample_key()
            keys, self.key_file, self.key_error = xrit.load_station_keys(self.settings.get("key_dir", ""))
            self.demux.keys.update(keys)
        except Exception as e:  # offline, archive down, ...
            self.key_error = (f"KMA key download failed ({e}). Put EncryptionKeyMessage_<MAC>.bin "
                              f"in {xrit.KEY_DIRS[0]} or {xrit.USER_KEY_DIR}")
        finally:
            self._fetching = False

    def _on_image(self, path: str, meta: dict) -> None:
        old = (self.latest_image or {}).get("path")
        if not self.settings.get("save_images", True) and old and old != path:
            try:  # not saving images: keep only the newest one
                os.remove(old)
            except OSError:
                pass
        self.latest_image = {"path": path, **meta, "time": time.time()}
        if self.rx:
            self.rx.event("image", f"{meta['channel']} {meta['mode']} {meta['segments']}/{meta['of']} segments "
                                   f"-> {os.path.basename(path)}")

    def _on_file(self, path: str) -> None:
        if self.rx:
            self.rx.event("file", os.path.basename(path))

    def _attach(self, rx: Receiver) -> None:
        if self.demux.out_dir != self.image_dir():
            self.demux.flush()
            self._make_demux()
        rx.vcdu_sinks = [x for x in (self.demux.push, self.udp, self.tcp) if x is not None]

    def settings_view(self) -> dict:
        return {**self.settings, "outputs": {
            "udp_sent": self.udp.sent if self.udp else None,
            "tcp_clients": self.tcp.n_clients if self.tcp else None,
            "note": self.output_note}}

    # -------------------------------------------------------------- devices
    def scan(self) -> dict:
        busy = self.running
        d = devices.detect() if not busy else {**self._scan}
        if busy:
            d["note"] = "rescan is disabled while receiving (the SDR is in use)"
        d["scanned_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self._scan = d
        return d

    @property
    def scan_result(self) -> dict:
        return self._scan

    # -------------------------------------------------------------- lifecycle
    @property
    def running(self) -> bool:
        return bool(self.rx and self.rx.running)

    def start(self, params: dict) -> None:
        with self.lock:
            if self.running:
                raise RuntimeError("already receiving; stop first")
            params = {**params, "out": self.out, "save": self.settings["save_data"]}
            rx = build_receiver(params)
            self._attach(rx)
            self.rx, self.params, self.last_error = rx, params, None
            self.save_last({k: v for k, v in params.items() if k != "save"})
            self._thread = threading.Thread(target=self._run, args=(rx, float(params.get("duration") or 0)),
                                            daemon=True)
            self._thread.start()
            # surface immediate failures (tool missing, device busy)
            for _ in range(30):
                time.sleep(0.1)
                if rx.error or rx.finished or rx.samples > 0:
                    break
            if rx.error:
                self.last_error = rx.error
                tail = getattr(rx.source, "stderr_tail", [])
                raise RuntimeError(rx.error + ("\n" + "\n".join(tail[-4:]) if tail else ""))

    def save_last(self, params: dict) -> None:
        keep = {k: v for k, v in params.items() if k not in ("out", "save", "duration")}
        self.settings = settings.save({"last_start": keep})

    def load_last(self) -> dict:
        return dict(self.settings.get("last_start") or {})

    def _run(self, rx: Receiver, duration: float) -> None:
        if duration:
            def watch():
                while rx.running or not rx.finished:
                    if rx.t_stream >= duration:
                        rx.stop()
                        return
                    time.sleep(0.5)
            threading.Thread(target=watch, daemon=True).start()
        try:
            rx.run()
        except Exception as e:  # error already recorded on rx
            self.last_error = str(e)

    def stop(self) -> None:
        if self.rx:
            self.rx.stop()
            if self._thread:
                self._thread.join(timeout=5)
        # write out partially received images
        threading.Thread(target=self.demux.flush, daemon=True).start()

    def status(self) -> dict:
        if self.rx is None:
            return {"idle": True, "running": False, "finished": False, "error": self.last_error,
                    "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        s = self.rx.status()
        s["idle"] = False
        s["decoder"] = {**asdict(self.demux.stats), "latest_image": self.latest_image, "key_error": self.key_error, "key_file": self.key_file,
                             "key_dirs": ([self.settings["key_dir"]] if self.settings.get("key_dir") else []) + xrit.KEY_DIRS,
                        "image_dir": self.image_dir()}
        if self.last_error and not s.get("error"):
            s["error"] = self.last_error
        return s
