"""Local HTTP API + static web UI (original, stdlib only).

The UI is a plain client of this API, so any front end (for example one
designed in Figma) can replace `web/` without touching the receiver.
See docs/API.md.
"""
from __future__ import annotations

import json
import mimetypes
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import imaging

WEB = os.path.join(os.path.dirname(__file__), "web")


def processed_dir(ctl) -> str:
    base = ctl.settings.get("save_dir") or os.path.abspath("runs")
    return os.path.join(base, "processed")


def _inside(path: str, roots) -> bool:
    """True if path is inside one of the allowed folders (no serving arbitrary files)."""
    if not path:
        return False
    rp = os.path.realpath(path)
    for r in roots:
        if r:
            rr = os.path.realpath(r)
            if rp == rr or rp.startswith(rr.rstrip(os.sep) + os.sep):
                return True
    return False


def make_handler(ctl, web_dir: str = WEB):
    class H(BaseHTTPRequestHandler):
        server_version = "lrit-monitor"

        def log_message(self, *a):  # keep the console quiet
            pass

        def _json(self, obj, code=200):
            b = json.dumps(obj, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(b)

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            p = u.path
            rx = ctl.rx
            if p == "/api/status":
                return self._json(ctl.status())
            if p == "/api/devices":
                return self._json(ctl.scan() if q.get("rescan") else (ctl.scan_result if ctl.scan_result["scanned_utc"] else ctl.scan()))
            if p == "/api/settings":
                return self._json(ctl.settings_view())
            if p == "/api/fs":
                return self._json(imaging.browse(q.get("path", [None])[0]))
            if p == "/api/images":
                d = ctl.image_dir()
                return self._json({"dir": d, "images": imaging.list_images(d),
                                   "processed": imaging.list_images(processed_dir(ctl), limit=20),
                                   "latest": ctl.latest_image})
            if p == "/api/image":
                return self._file(q.get("path", [""])[0], [ctl.image_dir(), processed_dir(ctl)])
            if p == "/api/session":
                return self._json({"params": ctl.params, "running": ctl.running})
            if p == "/api/history":
                since = float(q.get("since", ["-1"])[0])
                if not rx:
                    return self._json([])
                with rx.lock:
                    return self._json([r for r in rx.history if r["t"] > since])
            if p == "/api/cadus":
                n = int(q.get("limit", ["50"])[0])
                if not rx:
                    return self._json([])
                with rx.lock:
                    return self._json(list(rx.recent)[-n:])
            if p == "/api/events":
                if not rx:
                    return self._json([])
                with rx.lock:
                    return self._json(list(rx.events))
            if p == "/api/summary":
                return self._json(rx.write_summary() if rx else {})
            if p == "/api/stream":
                return self._sse()
            return self._static(p)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad json"}, 400)
            p = urlparse(self.path).path
            if p == "/api/marker":
                if not ctl.rx:
                    return self._json({"error": "not receiving"}, 409)
                text = str(body.get("text", "")).replace("\n", " ")[:200]
                ctl.rx.event("marker", text)
                return self._json({"ok": True})
            if p == "/api/settings":
                return self._json(ctl.update_settings(body))
            if p == "/api/process":
                src = str(body.get("path", ""))
                if not _inside(src, [ctl.image_dir(), processed_dir(ctl)]):
                    return self._json({"ok": False, "error": "image must be inside the image folder"}, 400)
                opts = {k: body[k] for k in ("palette", "underlay", "threshold", "softness", "gamma", "invert",
                                             "brightness", "sub_lon") if k in body}
                stem = os.path.splitext(os.path.basename(src))[0]
                out = os.path.join(processed_dir(ctl), f"{stem}_{opts.get('palette', 'natural')}.png")
                try:
                    r = imaging.process(src, out, **opts)
                except Exception as e:
                    return self._json({"ok": False, "error": str(e)}, 400)
                return self._json({"ok": True, **r})
            if p == "/api/start":
                try:
                    ctl.start(body)
                except Exception as e:
                    return self._json({"ok": False, "error": str(e)}, 400)
                return self._json({"ok": True, "run_dir": ctl.rx.run_dir})
            if p == "/api/stop":
                ctl.stop()
                return self._json({"ok": True})
            return self._json({"error": "not found"}, 404)

        def _sse(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            try:
                while True:
                    s = ctl.status()
                    self.wfile.write(b"event: status\ndata: " + json.dumps(s, default=str).encode() + b"\n\n")
                    self.wfile.flush()
                    time.sleep(0.5)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _file(self, path, roots):
            if not _inside(path, roots) or not os.path.isfile(path):
                self.send_response(404)
                self.end_headers()
                return
            with open(path, "rb") as f:
                b = f.read()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(path)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b)

        def _static(self, p):
            if p == "/":
                p = "/index.html"
            path = os.path.normpath(os.path.join(web_dir, p.lstrip("/")))
            if not path.startswith(os.path.abspath(web_dir)) or not os.path.isfile(path):
                self.send_response(404)
                self.end_headers()
                return
            with open(path, "rb") as f:
                b = f.read()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(path)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    return H


def serve(ctl, host: str = "127.0.0.1", port: int = 8073, web_dir: str = WEB) -> ThreadingHTTPServer:
    """ctl: a control.Controller (or a Receiver, which gets wrapped)."""
    from .control import Controller
    if not isinstance(ctl, Controller):
        ctl = Controller(rx=ctl)
    httpd = ThreadingHTTPServer((host, port), make_handler(ctl, os.path.abspath(web_dir)))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd
