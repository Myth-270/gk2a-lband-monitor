"""Offline analysis of a run folder (original).

Recomputes link statistics from cadus.csv (so the numbers in a paper can be
regenerated from the raw log) and draws publication figures.
"""
from __future__ import annotations

import csv
import json
import math
import os
from collections import Counter

import numpy as np


def _load(run: str):
    with open(os.path.join(run, "cadus.csv")) as f:
        rows = list(csv.DictReader(f))
    sess = {}
    p = os.path.join(run, "session.json")
    if os.path.exists(p):
        with open(p) as f:
            sess = json.load(f)
    return rows, sess


def qfunc(x):
    return 0.5 * math.erfc(x / math.sqrt(2))


def link_stats(rows, run_s: float | None, lock_timeout_s: float = 2.0) -> dict:
    good = [r for r in rows if r["rs_ok"] == "1"]
    t = np.array([float(r["t_stream_s"]) for r in good])
    if run_s is None:
        run_s = float(rows[-1]["t_stream_s"]) if rows else 0.0
    out = {"run_s": run_s, "cadus": len(rows), "rs_ok": len(good), "rs_fail": len(rows) - len(good)}
    if len(t) == 0:
        out.update(first_lock_s=None, locked_s=0.0, uptime_pct_after_first_lock=0.0, lock_losses=0)
        return out
    d = np.diff(t)
    locked = float(d[d <= lock_timeout_s].sum())
    outages = d[d > lock_timeout_s]
    tail = run_s - t[-1]
    losses = len(outages) + (1 if tail > lock_timeout_s else 0)
    span = run_s - t[0]
    esn0 = np.array([float(r["esn0_db"]) for r in good if r["esn0_db"] not in ("", "nan")])
    ber = np.array([float(r["viterbi_ber"]) for r in good])
    rs = np.array([int(r["rs_total"]) for r in good])
    n_data = sum(1 for r in good if r["vcid"] != "63")
    lost = sum(int(r["vc_gap"]) for r in good if r["vc_gap"] not in ("",))
    out.update(
        first_lock_s=round(float(t[0]), 3),
        locked_s=round(locked, 3),
        uptime_pct_of_run=round(100 * locked / run_s, 3) if run_s else 0.0,
        uptime_pct_after_first_lock=round(100 * locked / span, 3) if span > 0 else 0.0,
        lock_losses=losses,
        outage_s={"count": int(len(outages)), "mean": float(outages.mean()) if len(outages) else 0.0,
                  "max": float(max(outages.max() if len(outages) else 0.0, tail if tail > lock_timeout_s else 0))},
        frames_lost_vc_counter=lost,
        frame_loss_pct=round(100 * lost / (lost + n_data), 4) if (lost + n_data) else 0.0,
        esn0_db={"mean": float(esn0.mean()), "std": float(esn0.std()), "p5": float(np.percentile(esn0, 5)),
                 "median": float(np.median(esn0)), "p95": float(np.percentile(esn0, 95))} if len(esn0) else None,
        ebn0_db_mean=float(esn0.mean() + 3.0103) if len(esn0) else None,
        viterbi_ber={"mean": float(ber.mean()), "median": float(np.median(ber)), "p95": float(np.percentile(ber, 95))},
        rs_corrections={"total": int(rs.sum()), "mean_per_cadu": float(rs.mean()),
                        "cadus_needing_correction_pct": float(100 * np.mean(rs > 0)),
                        "max_in_one_codeword": int(max(max(int(r[f"rs_cw{i}"]) for i in range(4)) for r in good))},
        vcid_counts=dict(sorted(Counter(r["vcid"] for r in good).items(), key=lambda kv: int(kv[0]))),
    )
    return out


def analyze(run: str, plots: bool = True, lock_timeout_s: float = 2.0) -> dict:
    rows, sess = _load(run)
    run_s = sess.get("stats", {}).get("run_s")
    s = link_stats(rows, run_s, lock_timeout_s)
    s["lock_timeout_s"] = lock_timeout_s
    s["source"] = sess.get("source")
    s["start_utc"] = sess.get("start_utc")
    with open(os.path.join(run, "analysis.json"), "w") as f:
        json.dump(s, f, indent=2)
    print(json.dumps(s, indent=2))
    if plots and rows:
        try:
            _plots(run, rows, s)
        except ImportError:
            print("matplotlib not installed: skipping figures (pip install matplotlib)")
    return s


def _plots(run, rows, s):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({"font.family": "DejaVu Sans Mono", "font.size": 9, "axes.spines.top": False,
                         "axes.spines.right": False, "axes.grid": True, "grid.linestyle": ":",
                         "grid.color": "#999", "figure.dpi": 150})
    good = [r for r in rows if r["rs_ok"] == "1"]
    bad = [r for r in rows if r["rs_ok"] != "1"]
    tg = np.array([float(r["t_stream_s"]) for r in good]) / 60
    tb = np.array([float(r["t_stream_s"]) for r in bad]) / 60
    esn0 = np.array([float(r["esn0_db"]) for r in good])
    ber = np.array([float(r["viterbi_ber"]) for r in good])
    figdir = os.path.join(run, "figures")
    os.makedirs(figdir, exist_ok=True)

    def save(fig, name):
        fig.tight_layout()
        for ext in ("png", "pdf"):
            fig.savefig(os.path.join(figdir, f"{name}.{ext}"))
        plt.close(fig)

    # 1. timeline
    fig, ax = plt.subplots(3, 1, figsize=(7, 5.5), sharex=True)
    ax[0].plot(tg, esn0, ".", ms=1.5, color="k")
    ax[0].set_ylabel("Es/N0 [dB]")
    ax[1].semilogy(tg, np.maximum(ber, 1e-5), ".", ms=1.5, color="k")
    ax[1].set_ylabel("Viterbi BER")
    rs = np.array([int(r["rs_total"]) for r in good])
    ax[2].plot(tg, rs, ".", ms=1.5, color="k", label="RS corrections (ok)")
    if len(tb):
        ax[2].plot(tb, np.full(len(tb), -1), "|", color="#d22", ms=8, label="RS failed")
    ax[2].set_ylabel("RS symbols\ncorrected")
    ax[2].set_xlabel("time since start [min]")
    ax[2].legend(loc="upper right", frameon=False)
    save(fig, "timeline")

    # 2. Es/N0 histogram
    fig, ax = plt.subplots(figsize=(4, 3))
    ax.hist(esn0, bins=50, color="k")
    ax.set_xlabel("Es/N0 per CADU [dB]")
    ax.set_ylabel("CADUs")
    save(fig, "esn0_hist")

    # 3. channel BER vs Es/N0 against theory (validates both estimators)
    fig, ax = plt.subplots(figsize=(4.5, 3.4))
    ax.semilogy(esn0, np.maximum(ber, 1e-6), ".", ms=1.5, color="#888", label="measured (per CADU)")
    if len(esn0) > 20:
        bins = np.arange(np.floor(esn0.min()), np.ceil(esn0.max()) + 0.25, 0.25)
        idx = np.digitize(esn0, bins)
        xm = [esn0[idx == i].mean() for i in np.unique(idx) if np.sum(idx == i) >= 5]
        ym = [ber[idx == i].mean() for i in np.unique(idx) if np.sum(idx == i) >= 5]
        ax.semilogy(xm, ym, "o", ms=3, color="k", label="binned mean")
    x = np.linspace(min(-2, esn0.min() if len(esn0) else 0), max(10, esn0.max() if len(esn0) else 10), 200)
    ax.semilogy(x, [qfunc(math.sqrt(2 * 10 ** (v / 10))) for v in x], "-", color="#d22", lw=1,
                label="theory, BPSK Q(sqrt(2Es/N0))")
    ax.set_xlabel("Es/N0 [dB]")
    ax.set_ylabel("channel bit error rate")
    ax.legend(frameon=False, fontsize=7)
    save(fig, "ber_vs_esn0")

    # 4. uptime per 10 minutes
    if len(tg):
        edges = np.arange(0, max(tg.max(), 10) + 10, 10)
        cad_per_bin = np.histogram(tg, edges)[0]
        expected = 10 * 60 * 128e3 / 2 / (1024 * 8)  # CADUs in 10 min at 64 kbit/s
        fig, ax = plt.subplots(figsize=(6, 2.6))
        ax.bar(edges[:-1], 100 * cad_per_bin / expected, width=9, align="edge", color="k")
        ax.set_ylim(0, 105)
        ax.set_xlabel("time since start [min]")
        ax.set_ylabel("CADUs received [%]")
        save(fig, "availability")
    print(f"figures written to {figdir}")
