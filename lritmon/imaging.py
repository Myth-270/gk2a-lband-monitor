"""Image listing and false-colour processing for GK-2A full-disk IR images (original).

The compositing idea (IR clouds coloured through a lookup table and laid over
an Earth underlay reprojected to the satellite view) is inspired by Sanchez
by Matt Painter (https://github.com/nullpainter/sanchez, MIT). This module is
an independent implementation: no Sanchez code or gradients are used.

The bundled underlay is NASA Blue Marble (NASA Earth Observatory, public domain).
Geostationary inverse projection follows CGMS 03 / the LRIT/HRIT Global
Specification (normalised geostationary projection).
"""
from __future__ import annotations

import math
import os
import re
import time
from functools import lru_cache

import numpy as np
from PIL import Image

ASSETS = os.path.join(os.path.dirname(__file__), "assets")
UNDERLAY = os.path.join(ASSETS, "underlay_bluemarble.jpg")
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp")
GK2A_LON = 128.2

# ------------------------------------------------------------------ listing


def list_images(root: str, limit: int = 60, max_depth: int = 5) -> list[dict]:
    """Newest images under root (SatDump / xrit-rx output folders)."""
    if not root or not os.path.isdir(root):
        return []
    found = []
    root = os.path.abspath(root)
    base_depth = root.rstrip(os.sep).count(os.sep)
    for dirpath, dirnames, filenames in os.walk(root):
        if dirpath.count(os.sep) - base_depth >= max_depth:
            dirnames[:] = []
        for fn in filenames:
            if fn.lower().endswith(IMAGE_EXT):
                p = os.path.join(dirpath, fn)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                found.append((st.st_mtime, p, st.st_size))
    found.sort(reverse=True)
    out = []
    for mtime, p, size in found[:limit]:
        name = os.path.basename(p)
        m = re.search(r"(IR\d{3}|SW\d{3}|WV\d{3}|VI\d{3})", name, re.I)
        out.append({"path": p, "name": name, "rel": os.path.relpath(p, root), "mtime": mtime, "size": size,
                    "channel": m.group(1).upper() if m else None})
    return out


# ------------------------------------------------------------------ projection


def _disk_geometry(a: np.ndarray) -> tuple[float, float, float]:
    """Centre (x, y) and equatorial diameter of the Earth disk.

    Fits a circle to the left and right limb of every received row, so a partial
    full disk (missing segments are black rows) is placed by its real geometry
    rather than by the bounding box of what arrived. A square image with too few
    rows to fit falls back to the standard full-disk framing."""
    h, w = a.shape
    m = a > 12
    rows = np.nonzero(m.sum(axis=1) > 8)[0]
    fallback = ((w - 1) / 2, (h - 1) / 2, min(w, h) * 0.99)
    if len(rows) < 10:
        return fallback
    left = np.argmax(m[rows], axis=1).astype(np.float64)
    right = (w - 1 - np.argmax(m[rows, ::-1], axis=1)).astype(np.float64)
    y = rows.astype(np.float64)
    keep = (left > 1) & (right < w - 2)          # limb inside the frame
    xs = np.concatenate([left[keep], right[keep]])
    ys = np.concatenate([y[keep], y[keep]])
    if len(xs) < 20 or np.ptp(ys) < 0.05 * h:
        return fallback
    cx = cy = r = 0.0
    sel = np.ones(len(xs), bool)
    for _ in range(3):                           # algebraic circle fit, drop outliers, refit
        A = np.c_[2 * xs[sel], 2 * ys[sel], np.ones(sel.sum())]
        c, *_ = np.linalg.lstsq(A, xs[sel] ** 2 + ys[sel] ** 2, rcond=None)
        cx, cy = c[0], c[1]
        r = math.sqrt(max(c[2] + cx * cx + cy * cy, 1.0))
        res = np.abs(np.hypot(xs - cx, ys - cy) - r)
        sel = res < max(3.0, 3 * np.median(res[sel]))
        if sel.sum() < 20:
            break
    # a fit that is far off on a square full-disk frame is less trustworthy than the framing
    if h == w and (abs(cx - (w - 1) / 2) > 0.03 * w or abs(cy - (h - 1) / 2) > 0.03 * h):
        return fallback
    return float(cx), float(cy), float(2 * r)


@lru_cache(maxsize=4)
def _latlon(h: int, w: int, cx: float, cy: float, diam: float, sub_lon: float):
    H = 42164.0
    req = 6378.137
    half = math.asin(req / H)            # angular radius of the equator seen from GEO
    step = half / (diam / 2)
    x = (np.arange(w, dtype=np.float64) - cx) * step   # east positive
    y = (np.arange(h, dtype=np.float64) - cy) * step   # south positive
    X, Y = np.meshgrid(x, y)
    cosx, cosy, sinx, siny = np.cos(X), np.cos(Y), np.sin(X), np.sin(Y)
    k = cosy * cosy + 1.006739501 * siny * siny
    sd2 = (H * cosx * cosy) ** 2 - k * 1737122264.0
    valid = sd2 >= 0
    sd = np.sqrt(np.where(valid, sd2, 0))
    sn = (H * cosx * cosy - sd) / k
    s1 = H - sn * cosx * cosy
    s2 = sn * sinx * cosy
    s3 = -sn * siny
    sxy = np.sqrt(s1 * s1 + s2 * s2)
    lon = np.degrees(np.arctan2(s2, s1)) + sub_lon
    lat = np.degrees(np.arctan(1.006739501 * s3 / sxy))
    lon = (lon + 180) % 360 - 180
    return lat.astype(np.float32), lon.astype(np.float32), valid


@lru_cache(maxsize=2)
def _underlay(path: str) -> np.ndarray:
    return np.asarray(Image.open(path).convert("RGB"), dtype=np.float32) / 255.0


def _sample(under: np.ndarray, lat, lon) -> np.ndarray:
    uh, uw, _ = under.shape
    fx = (lon + 180) / 360 * uw - 0.5
    fy = (90 - lat) / 180 * uh - 0.5
    x0 = np.floor(fx).astype(np.int32)
    y0 = np.floor(fy).astype(np.int32)
    ax = (fx - x0)[..., None]
    ay = (fy - y0)[..., None]
    x0m, x1m = x0 % uw, (x0 + 1) % uw
    y0c, y1c = np.clip(y0, 0, uh - 1), np.clip(y0 + 1, 0, uh - 1)
    top = under[y0c, x0m] * (1 - ax) + under[y0c, x1m] * ax
    bot = under[y1c, x0m] * (1 - ax) + under[y1c, x1m] * ax
    return top * (1 - ay) + bot * ay


# ------------------------------------------------------------------ palettes
# (position 0..1 of the cloud intensity, RGB 0..1). Original colour ramps.
PALETTES = {
    "natural": [(0.0, (0.62, 0.66, 0.72)), (0.6, (0.88, 0.90, 0.93)), (1.0, (1.0, 1.0, 1.0))],
    "storm": [(0.0, (0.70, 0.72, 0.76)), (0.62, (0.95, 0.95, 0.96)), (0.76, (0.60, 0.82, 0.96)),
              (0.85, (0.20, 0.45, 0.90)), (0.91, (0.95, 0.85, 0.25)), (0.95, (0.95, 0.40, 0.15)),
              (1.0, (0.80, 0.10, 0.10))],
    "thermal": [(0.0, (0.10, 0.05, 0.25)), (0.35, (0.45, 0.10, 0.45)), (0.6, (0.85, 0.30, 0.25)),
                (0.8, (0.98, 0.65, 0.20)), (1.0, (1.0, 0.98, 0.85))],
    "mono": [(0.0, (0.0, 0.0, 0.0)), (1.0, (1.0, 1.0, 1.0))],
}


def _lut(name: str) -> np.ndarray:
    stops = PALETTES.get(name, PALETTES["natural"])
    pos = np.array([s[0] for s in stops])
    col = np.array([s[1] for s in stops])
    t = np.linspace(0, 1, 256)
    return np.stack([np.interp(t, pos, col[:, c]) for c in range(3)], axis=1).astype(np.float32)


def process(src: str, out: str, palette: str = "natural", underlay: bool = True, threshold: int = 118,
            softness: int = 70, gamma: float = 1.0, invert: bool = False, sub_lon: float = GK2A_LON,
            underlay_path: str | None = None, brightness: float = 1.0, size: int | None = None) -> dict:
    """Colourise a full-disk IR image.

    threshold/softness: IR value (0-255, white = cold) where clouds start to
    cover the underlay, and the width of the fade. gamma shapes the IR before
    the colour lookup.
    """
    t0 = time.time()
    img = Image.open(src).convert("L")
    if size and max(img.size) > size:
        img = img.resize((size, size), Image.LANCZOS)
    a = np.asarray(img, dtype=np.float32)
    if invert:
        a = 255 - a
    h, w = a.shape
    v = np.clip(a / 255.0, 0, 1) ** max(gamma, 0.05)
    col = _lut(palette)[np.clip((v * 255).astype(np.int32), 0, 255)]
    cx, cy, diam = _disk_geometry(np.asarray(img, dtype=np.uint8) if not invert else 255 - a.astype(np.uint8))
    if underlay and palette != "mono":
        lat, lon, valid = _latlon(h, w, round(cx, 1), round(cy, 1), round(diam, 1), float(sub_lon))
        base = _sample(_underlay(underlay_path or UNDERLAY), lat, lon) * brightness
        lo = threshold / 255.0
        hi = min(1.0, (threshold + max(softness, 1)) / 255.0)
        alpha = np.clip((a / 255.0 - lo) / (hi - lo), 0, 1)[..., None]
        rgb = base * (1 - alpha) + col * alpha
        # rows that never arrived (missing segments) are all black: show them dimmed,
        # so the underlay is not mistaken for clear sky
        missing = ~(a > 12).any(axis=1)
        rgb[missing] *= 0.3
        rgb[~valid] = 0
    else:
        rgb = col
        rgb[a <= 3] = 0
    out_img = Image.fromarray((np.clip(rgb, 0, 1) * 255).astype(np.uint8), "RGB")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    out_img.save(out)
    return {"out": os.path.abspath(out), "size": [w, h], "disk": {"cx": round(cx, 1), "cy": round(cy, 1), "diameter": round(diam, 1)},
            "seconds": round(time.time() - t0, 2)}


# ------------------------------------------------------------------ folder browser


def browse(path: str | None) -> dict:
    """Directory listing for the folder picker (folders only)."""
    if not path:
        path = os.path.expanduser("~")
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isdir(path):
        parent = os.path.dirname(path)
        if os.path.isdir(parent):
            # a new folder inside an existing one: allowed, created when first used
            return {"path": path, "parent": parent, "dirs": [], "roots": [], "home": os.path.expanduser("~"),
                    "exists": False}
        path = os.path.expanduser("~")
    try:
        names = sorted(n for n in os.listdir(path) if not n.startswith(".") and os.path.isdir(os.path.join(path, n)))
    except OSError:
        names = []
    roots = []
    if os.name == "nt":
        import string
        roots = [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
    parent = os.path.dirname(path.rstrip("\\/")) or path
    return {"path": path, "parent": parent if parent != path else None, "dirs": names[:500], "roots": roots,
            "home": os.path.expanduser("~"), "exists": True}
