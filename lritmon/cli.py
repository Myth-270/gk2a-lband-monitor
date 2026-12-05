"""Command line entry point: `lritmon rx | sim | analyze | selftest`."""
from __future__ import annotations

import argparse
import signal
import sys
import time

GK2A_LRIT_HZ = 1692.14e6


def _rx(a) -> int:
    from . import sources
    from .receiver import Receiver, RxConfig
    from .server import serve

    tuned = a.freq + a.offset
    if a.device == "rtlsdr":
        src = sources.rtlsdr(tuned, fs=a.rate or 1.024e6, gain=a.gain, ppm=a.ppm, bias_tee=a.bias_tee,
                             device=a.serial)
    elif a.device == "hackrf":
        src = sources.hackrf(tuned, fs=a.rate or 2.0e6, lna=a.lna, vga=a.vga, amp=a.amp, bias_tee=a.bias_tee,
                             serial=a.serial)
    elif a.device == "soapy":
        src = sources.SoapySource(tuned, fs=a.rate or 2.0e6, args=a.soapy_args, gain=a.gain, bias_tee=a.bias_tee)
    else:
        if not a.file or not a.rate:
            print("--file and --rate are required with --device file", file=sys.stderr)
            return 2
        src = sources.FileSource(a.file, fs=a.rate, fmt=a.format, center=tuned, throttle=a.throttle)
    cfg = RxConfig(symbol_rate=a.symbol_rate, rrc_alpha=a.rrc_alpha, if_offset=-a.offset,
                   code_variant=a.code_variant, out_dir=a.out, record_iq=a.record_iq,
                   write_cadu=not a.no_cadu, label=a.label, lock_timeout_s=a.lock_timeout)
    rx = Receiver(src, cfg)
    httpd = None
    if not a.no_ui:
        httpd = serve(rx, a.host, a.port)
        print(f"UI:   http://{a.host}:{a.port}/")
    print(f"logs: {rx.run_dir}")

    def on_sig(*_):
        print("\nstopping...")
        rx.stop()
    signal.signal(signal.SIGINT, on_sig)
    signal.signal(signal.SIGTERM, on_sig)

    import threading
    t = threading.Thread(target=rx.run, daemon=True)
    t.start()
    last = 0.0
    while t.is_alive():
        t.join(0.5)
        if a.duration and rx.t_stream >= a.duration:
            rx.stop()
        if not a.quiet and time.monotonic() - last > 2:
            last = time.monotonic()
            s = rx.status()
            st = s["stats"]
            print(f"\r t={s['t_stream_s']:8.1f}s  {'LOCK' if s['frame_lock'] else 'SRCH'}  "
                  f"Es/N0={s['esn0_db'] if s['esn0_db'] is not None else '--':>6} dB  "
                  f"BER={s['viterbi_ber'] if s['viterbi_ber'] is not None else '--':>7}  "
                  f"df={s['freq_offset_hz']:8.0f} Hz  CADU {st['rs_ok']}/{st['cadus']}  "
                  f"up {st['uptime_pct_after_first_lock']:.1f}%   ", end="", flush=True)
    print()
    if rx.error:
        print("error:", rx.error, file=sys.stderr)
        tail = getattr(src, "stderr_tail", [])
        if tail:
            print("\n".join(tail[-8:]), file=sys.stderr)
    s = rx.write_summary()["stats"]
    print(f"run {s['run_s']:.1f}s  first lock {s['first_lock_s']}s  uptime {s['uptime_pct_after_first_lock']}%  "
          f"CADUs {s['rs_ok']}/{s['cadus']}  lost {s['frames_lost_vc_counter']}")
    if httpd and a.linger:
        print("receiver stopped; UI still up, Ctrl+C to exit")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    return 1 if rx.error else 0


def _app(a) -> int:
    """Web app mode: the UI picks the device. With --auto, start a single detected SDR right away."""
    import threading
    import webbrowser

    from .control import Controller
    from .server import serve

    ctl = Controller(out=a.out)
    try:
        serve(ctl, a.host, a.port)
    except OSError as e:
        # most likely already running: just open the page
        print(f"port {a.port} busy ({e}); opening the existing page")
        if a.open:
            webbrowser.open(f"http://127.0.0.1:{a.port}/")
        return 0
    url = f"http://{'127.0.0.1' if a.host in ('0.0.0.0', '') else a.host}:{a.port}/"
    print(f"lrit-monitor UI: {url}")
    scan = ctl.scan()
    devs = [d for d in scan["devices"] if d["tools"]]
    if devs:
        print("found: " + ", ".join(d["name"] for d in devs))
    else:
        print("no SDR found; choose a device or an IQ file in the UI")
    if a.auto and len(devs) == 1:
        d = devs[0]
        try:
            last = ctl.load_last()
            # reuse the gains etc. from the last run on the same kind of SDR
            p = {**last} if last.get("device") == d["kind"] else {"label": d["kind"]}
            p.update(device=d["kind"], serial=d["serial"], duration=0)
            if a.bias_tee:
                p["bias_tee"] = True
            ctl.start(p)
            print(f"started {d['name']}, logging to {ctl.rx.run_dir}")
        except Exception as e:
            print(f"could not start {d['name']}: {e}")
    if a.open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
    except (AttributeError, ValueError):
        pass
    while not stop.wait(0.5):
        pass
    print("\nstopping...")
    ctl.stop()
    return 0


def _sim(a) -> int:
    from . import simulate
    if a.payload == "image":
        cadus = simulate.cadus_from_vcdus(simulate.make_image_vcdus())
        n = len(cadus) // 1024
    else:
        n = int(a.seconds * 128e3 / 16384) + 1
        cadus, _ = simulate.make_cadus(n, seed=a.seed)
    x = simulate.modulate(cadus, a.rate, esn0_db=a.esn0, freq_offset=a.freq_offset - a.offset,
                          clock_ppm=a.clock_ppm, variant=a.code_variant, seed=a.seed + 1)
    if a.format == "cs8":
        data = simulate.to_cs8(x)
    else:
        data = x.astype("complex64").tobytes()
    with open(a.out, "wb") as f:
        f.write(data)
    print(f"wrote {a.out}: {len(x)/a.rate:.1f} s at {a.rate:.0f} S/s ({a.format}), {n} CADUs, "
          f"Es/N0 {a.esn0} dB, carrier at {a.freq_offset - a.offset:+.0f} Hz")
    return 0


def _analyze(a) -> int:
    from .analyze import analyze
    analyze(a.run, plots=not a.no_plots, lock_timeout_s=a.lock_timeout)
    return 0


def _selftest(a) -> int:
    from .selftest import run
    return run(quick=not a.full)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="lritmon", description="GK-2A LRIT receiver with per-CADU link logging")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("rx", help="receive (live SDR or IQ file) with web UI and logging")
    r.add_argument("--device", choices=["rtlsdr", "hackrf", "soapy", "file"], default="rtlsdr")
    r.add_argument("--freq", type=float, default=GK2A_LRIT_HZ, help="downlink frequency, Hz")
    r.add_argument("--offset", type=float, default=250e3,
                   help="tune this far above the signal to keep it off the DC spike (Hz, default 250k)")
    r.add_argument("--rate", type=float, help="sample rate (default 1.024M rtlsdr, 2M hackrf)")
    r.add_argument("--gain", type=float, default=40.0, help="rtlsdr / soapy gain, dB")
    r.add_argument("--lna", type=int, default=32, help="hackrf LNA (IF) gain 0-40 dB, 8 dB steps")
    r.add_argument("--vga", type=int, default=30, help="hackrf VGA (baseband) gain 0-62 dB, 2 dB steps")
    r.add_argument("--amp", action="store_true", help="hackrf: enable the 14 dB RF amp")
    r.add_argument("--bias-tee", action="store_true", help="power the LNA through the coax")
    r.add_argument("--ppm", type=int, default=0, help="rtlsdr frequency correction")
    r.add_argument("--serial", help="device index/serial")
    r.add_argument("--soapy-args", default="", help="SoapySDR device args, e.g. driver=airspy")
    r.add_argument("--file", help="IQ file for --device file")
    r.add_argument("--format", choices=["cu8", "cs8", "cs16", "cf32"], default="cs8")
    r.add_argument("--throttle", action="store_true", help="replay file at real time")
    r.add_argument("--symbol-rate", type=float, default=128e3)
    r.add_argument("--rrc-alpha", type=float, default=0.5)
    r.add_argument("--code-variant", type=int, choices=range(8), help="force Viterbi variant (default auto)")
    r.add_argument("--lock-timeout", type=float, default=2.0, help="seconds without a valid CADU = lock lost")
    r.add_argument("--out", default="runs", help="directory for run logs")
    r.add_argument("--label", default="", help="suffix for the run folder name")
    r.add_argument("--record-iq", action="store_true", help="also save raw IQ (large!)")
    r.add_argument("--no-cadu", action="store_true", help="do not write frames.cadu")
    r.add_argument("--duration", type=float, default=0, help="stop after N stream seconds")
    r.add_argument("--host", default="127.0.0.1")
    r.add_argument("--port", type=int, default=8073)
    r.add_argument("--no-ui", action="store_true")
    r.add_argument("--linger", action="store_true", help="keep the UI up after the receiver stops")
    r.add_argument("--quiet", action="store_true")
    r.set_defaults(fn=_rx)

    ap = sub.add_parser("app", help="start the web app; choose the device in the browser")
    ap.add_argument("--auto", action="store_true", help="start receiving if exactly one SDR is found")
    ap.add_argument("--open", action="store_true", help="open the browser")
    ap.add_argument("--bias-tee", action="store_true", help="with --auto: power the LNA through the coax")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8073)
    ap.add_argument("--out", default=None, help="save folder (default: the one chosen in the UI)")
    ap.set_defaults(fn=_app)

    s = sub.add_parser("sim", help="write a synthetic GK-2A LRIT IQ file for testing")
    s.add_argument("--out", default="sim_lrit.cs8")
    s.add_argument("--rate", type=float, default=2.0e6)
    s.add_argument("--seconds", type=float, default=30)
    s.add_argument("--esn0", type=float, default=4.0, help="Es/N0 in dB (Eb/N0 = Es/N0 + 3.01)")
    s.add_argument("--freq-offset", type=float, default=12e3, help="LO error to simulate, Hz")
    s.add_argument("--offset", type=float, default=250e3, help="tuning offset, as in rx")
    s.add_argument("--clock-ppm", type=float, default=20)
    s.add_argument("--code-variant", type=int, default=0, choices=range(8))
    s.add_argument("--format", choices=["cs8", "cf32"], default="cs8")
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--payload", choices=["image", "random"], default="image",
                   help="image: an encrypted synthetic IR105 full disk (length set by the image); random: --seconds of random frames")
    s.set_defaults(fn=_sim)

    an = sub.add_parser("analyze", help="statistics and figures from a run folder")
    an.add_argument("run")
    an.add_argument("--no-plots", action="store_true")
    an.add_argument("--lock-timeout", type=float, default=2.0)
    an.set_defaults(fn=_analyze)

    t = sub.add_parser("selftest", help="decode synthetic signals to verify the install")
    t.add_argument("--full", action="store_true", help="also sweep Es/N0 for a BER curve")
    t.set_defaults(fn=_selftest)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
