"""Persistent app settings (~/.lritmon.json). Original."""
from __future__ import annotations

import json
import os
import threading

PATH = os.path.join(os.path.expanduser("~"), ".lritmon.json")

DEFAULTS = {
    "save_data": True,
    "save_dir": os.path.abspath("runs"),
    "save_images": True,             # keep decoded images on disk (independent of save_data)
    "images_dir": "",                # where decoded images go ("" = <save_dir>/images)
    "key_dir": "",                   # extra folder to look for EncryptionKeyMessage_<MAC>.bin
    "udp_out": False,                # send VCDUs to xrit-rx (input = udp)
    "udp_target": "127.0.0.1:5002",
    "osp_server": False,              # serve VCDUs on TCP (xrit-rx input = osp)
    "osp_port": 5001,
    "last_start": {},                # receiver settings of the last start (used by --auto)
}

_lock = threading.Lock()


def load() -> dict:
    try:
        with open(PATH) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    return {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS}}


def save(update: dict) -> dict:
    with _lock:
        cur = load()
        for k, v in update.items():
            if k not in DEFAULTS:
                continue
            if isinstance(DEFAULTS[k], dict):
                v = dict(v or {})
            elif isinstance(DEFAULTS[k], bool):
                v = bool(v)
            elif isinstance(DEFAULTS[k], int):
                v = int(v)
            else:
                v = str(v)
            cur[k] = v
        if cur["save_dir"]:
            cur["save_dir"] = os.path.abspath(os.path.expanduser(cur["save_dir"]))
        if cur["key_dir"]:
            cur["key_dir"] = os.path.abspath(os.path.expanduser(cur["key_dir"]))
        if cur["images_dir"]:
            cur["images_dir"] = os.path.abspath(os.path.expanduser(cur["images_dir"]))
        try:
            with open(PATH, "w") as f:
                json.dump(cur, f, indent=2)
        except OSError:
            pass
        return cur
