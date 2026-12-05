# GK2A L-Band Monitor

By **Asmit Rai** · MIT licence · Python package and command: `lritmon`

A small, open-source GK-2A LRIT receiver for **RTL-SDR** and **HackRF One** that measures the link itself, not just the pictures.

Existing tools like SatDump and xrit-rx decode GK-2A very well. They show live SNR and error counters, but they don't keep a per-frame record you can analyse afterwards. This app is built for that missing part. It logs **every CADU** with its Es/N0, Viterbi channel BER, Reed-Solomon corrections per codeword, VCID, virtual-channel counter gaps and timestamps. It also keeps long-run statistics: time to first lock, uptime, lock losses, outage durations, re-acquisition time and frame loss. Then it turns those logs into publication figures.

It has been used on a real station: an RTL-SDR at 49.6 dB gain on a grid dish received, decoded and decrypted GK-2A LRIT, with Reed-Solomon passing on about 96 % of frames and IR105 full-disk segments coming out of the built-in decoder (see [Field results](#field-results)).

It also decrypts and decodes the imagery itself, and writes standard CADU files so SatDump can be used as a cross-check.

![Live](docs/ui_live.png)
![Images](docs/ui_images.png)

## What it does

```
SDR ─► mixer (tuning offset) ─► decimating FIR ─► coarse FFT freq. acquisition (x²)
    ─► RRC matched filter ─► Gardner timing + Costas loop ─► soft symbols
    ─► K=7 r=1/2 Viterbi (auto-detects symbol pairing / polarity) ─► ASM 0x1ACFFC1D sync
    ─► CCSDS derandomiser ─► RS(255,223) I=4 dual-basis ─► VCDU header
    ─► cadus.csv · minutes.csv · events.csv · session.json · frames.cadu ─► HTTP API ─► web UI
```

| Parameter | Default (GK-2A LRIT) |
|---|---|
| Frequency | 1692.14 MHz |
| Modulation | BPSK, 128 ksym/s, RRC α = 0.5 |
| Coding | CCSDS conv. K=7 r=1/2 + RS(255,223), interleave 4 |
| CADU | 1024 bytes (ASM + 1020) |

## Quick start

Download the zip from the [latest release](https://github.com/Myth-270/gk2a-lband-monitor/releases/latest) (or clone the repo), unzip it, and then:

Double-click **`start.bat`** on Windows, or run **`./start.sh`** on Linux or macOS. The first run sets up a Python environment, which takes about a minute. After that the launcher:

- opens the app in your browser at http://127.0.0.1:8073
- starts receiving straight away if exactly one RTL-SDR or HackRF is plugged in, using the settings from your last run
- otherwise shows the **Receiver** panel, where you pick a detected SDR (or an IQ file), set the gains and press **Start**. **Rescan** looks for devices again.

To power the LNA when the launcher auto-starts, run `./start.sh --bias-tee`. The **Save data** switch asks which folder to save to. When it is off, the statistics still show live, but no logs are written to disk. The separate **Save images** switch does the same for decoded images (see below). Settings are kept in `~/.lritmon.json`.

## Install manually (Linux)

```bash
sudo apt install rtl-sdr hackrf          # provides rtl_sdr and hackrf_transfer
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[plots]"
lritmon selftest                         # decodes synthetic signals; must print RESULT: PASS
```

For the bias tee on an RTL-SDR Blog V3/V4, install the [rtl-sdr-blog drivers](https://github.com/rtlsdrblog/rtl-sdr-blog) (`rtl_sdr -T`). On stock librtlsdr, run `rtl_biast -b 1` first.

## Use

```bash
# RTL-SDR, LNA powered over coax
lritmon rx --device rtlsdr --gain 40 --bias-tee --label rtl

# HackRF One (2 MS/s, 3.3 V antenna-port power for the LNA)
lritmon rx --device hackrf --lna 32 --vga 30 --bias-tee --label hackrf

# replay a recording (logs and statistics are identical to the live run)
lritmon rx --device file --file runs/<run>/baseband.cs8 --format cs8 --rate 2e6 --throttle

# statistics + figures (PNG and PDF) for a run
lritmon analyze runs/20261203T010000Z_hackrf
```

Open the UI at **http://127.0.0.1:8073**. Use `--host 0.0.0.0` to see it from another device on your network. Press Ctrl+C to stop. The run summary is written on exit.

Useful options: `--duration 86400` (stop after 24 h), `--record-iq` (save raw IQ for reproducibility; this takes about 4 MB/s at 2 MS/s), `--offset` (tuning offset away from the DC spike, default 250 kHz), `--code-variant N` (pin the Viterbi variant once you know it), `--lock-timeout 2` (how long without a valid CADU counts as lock lost).

## Output files

Each run writes to `runs/<UTC start>_<label>/`:

| File | Content |
|---|---|
| `cadus.csv` | one row per CADU: `utc, t_stream_s, scid, vcid, vc_counter, vc_gap, esn0_db, ebn0_db, viterbi_ber, asm_errors, inverted, rs_ok, rs_cw0..3, rs_total, freq_offset_hz, carrier_lock, code_variant` |
| `minutes.csv` | per-minute aggregates (locked seconds, CADUs, RS failures, frames lost, Es/N0 mean/min/max, BER) |
| `events.csv` | start, first lock, unlock, re-acquire (with outage length), your markers, errors |
| `session.json` | source, configuration, demodulator settings and the long-run summary |
| `frames.cadu` | ASM + derandomised, RS-corrected 1024-byte CADUs, ready for SatDump |
| `analysis.json`, `figures/` | from `lritmon analyze`: timeline, Es/N0 histogram, BER vs Es/N0 against BPSK theory, availability |

### Definitions (so the numbers in a paper are unambiguous)

- **Es/N0**: per-CADU real-axis M2M4 estimate over the CADU's 16,384 soft symbols after carrier recovery. Eb/N0 = Es/N0 + 3.01 dB (the r = 1/2 code; RS overhead not included). This is not the same estimator SatDump uses for its "SNR", so compare trends between the two tools, not absolute values.
- **Viterbi BER**: the decoded bits are re-encoded and compared with the hard decisions of the received symbols. This gives the *channel* bit error rate, which for BPSK should follow Q(√(2Es/N0)). The `ber_vs_esn0` figure checks the two estimators against each other.
- **Lock** means a CADU passed RS within the last `lock_timeout_s` (2 s by default). **Uptime** is locked time divided by run time after first lock. **Frame loss** counts virtual-channel counter gaps on non-fill VCIDs.
- All durations are measured on the **stream clock** (samples / sample rate), so a replay gives the same numbers as the live run. Wall-clock UTC is logged alongside.

## Web UI and API

The UI in `lritmon/web/` is a plain client of a small JSON API (`/api/status`, `/api/history`, `/api/cadus`, `/api/events`, `/api/stream` (SSE), `POST /api/marker`). See [docs/API.md](docs/API.md). A different front end, such as one designed in Figma, can replace the folder without touching the receiver.

The look is minimal and monochrome. It uses system fonts and one accent colour, which only appears for warnings. No third-party fonts or brand assets are bundled.

## Images and processing

The app decodes GK-2A LRIT imagery itself. No xrit-rx or SatDump is needed. Each good VCDU goes through the data layer: M_PDU → CP_PDU (with CRC-16 check) → TP_File → DES decryption → xRIT file → image. The 10 JPEG segments of a full disk are joined into one PNG, saved as `<save folder>/images/<date>/<FD|...>/GK2A_<mode>_<channel>_<date>_<time>.png`. Additional data files (ADD/ANT) go to `<save folder>/images/<date>/ADD/`. Image saving has its own **Save images** switch in the Receiver panel, separate from **Save data** (the logs). Turning it on asks for a folder; the default is `<save folder>/images`. When it is off, images are still decoded and the newest one is shown in the Latest image card, but it is kept in a temporary folder and replaced by the next one.

In the Live tab, **Latest image** shows the newest decoded image with decoder counters: files decoded, image segments, packet CRC errors, incomplete files and files with an unknown key.

**Decryption key.** The KMA key is not included in this repository. It works the way SatDump does it: the first time the app runs, it downloads the public xRIT decryption sample program that KMA/NMSC published (an archived copy of `COMS_Decryption_Sample_Cpp.zip`), takes the key message `EncryptionKeyMessage_001F2904C905.bin` out of it, checks its SHA-256, and saves it to `~/.lritmon/keys/`. The key message is then decrypted as described in KMA/NMSC's "The Decryption Method of COMS xRIT Data" (2011): DES-ECB with the MAC address from the file name plus two zero bytes. If the computer is offline, put your key file (`EncryptionKeyMessage_<MAC>.bin`, from KMA or from that sample program) in the app's `keys/` folder or in `~/.lritmon/keys/`. The Latest image card shows when no key is loaded.

The repository also contains a made-up **demo key** (`lritmon/assets/demo_key/`, random keys) that only decrypts the simulator's test images, so `lritmon sim` and the tests work without the KMA key.

**Optional feed to other decoders.** If you still want SatDump or xrit-rx to run alongside, each run folder has `frames.cadu` and `frames.vcdu`, and a live UDP (`127.0.0.1:5002`) or TCP (port 5001) VCDU feed can be switched on in the settings API. Both are off by default.

The **Images** tab colours an IR full-disk image. Partial full disks (some segments missing) are placed by fitting a circle to the Earth's limb in the rows that arrived, and missing segments are shown dimmed. It works best with IR105. The image is laid over a NASA Blue Marble Earth reprojected to GK-2A's view from 128.2°E. You can choose a palette (natural clouds, cold cloud tops, thermal, greyscale), the cloud threshold and fade, gamma, and the underlay brightness. Results are saved to `<save folder>/processed/`. The compositing idea comes from [Sanchez](https://github.com/nullpainter/sanchez) by Matt Painter (MIT), but this is an independent implementation: no Sanchez code or gradients are used.

## Field results

First live runs (2026-12-04, RTL-SDR, gain 49.6, two runs of 17 and 18 min):

| | Run 1 | Run 2 |
|---|---|---|
| Es/N0 median (while locked) | 6.4 dB | 8.2 dB |
| Viterbi channel BER median | 0.0018 | 0.0020 |
| RS ok | 95.6 % | 96.4 % |
| Code variant found | symbol offset 1, no swap, no inversion | same |
| Packet CRC errors / unknown key | 0 / 0 | 0 / 0 |

This confirmed on real data the parts that were only simulated before: the code variant, the RS dual basis, the derandomiser, the packet layer and decryption with the KMA sample key.

The same runs showed long outages (5 to 58 s) while Es/N0 stayed around 8 dB. The cause was a one-symbol timing slip: after it, the decoder sat on the neighbouring code variant, which still decodes to a BER of about 0.13, so it never declared loss of sync. Version 0.5 re-probes the variant when the BER rises above 0.115 or six frames in a row fail RS, so a slip now costs about half a second. On a simulated signal with three slips this took frame loss from 53 frames (10 s outages) to 12 frames with no lock loss. Those first runs' uptime and frame-loss figures (56 % and 35 to 58 %) are therefore a software artefact, not the link: rerun them with 0.5 before using them in a paper.

![Partial full disks from the first live run, after the 0.5 alignment fix](docs/real_partial_fd.jpg)

## What is original and what is reused

| Part | Status |
|---|---|
| Demodulator (mixer, decimator, FFT acquisition, RRC, Gardner + Costas kernel), SNR estimators | original (numpy + numba); textbook algorithms, cited in `dsp.py` |
| Viterbi decoder, variant auto-detection, re-encode BER | original (numba) |
| Frame sync, derandomiser, VCDU parsing, CADU writer | original |
| Reed-Solomon arithmetic | **reused:** [`reedsolo`](https://github.com/tomerfiliba-org/reedsolomon) (MIT / Unlicense); the CCSDS dual-basis tables follow the published CCSDS 131.0-B constants (also used in libfec) |
| Per-CADU logging, link statistics, stream-clock lock tracking, analysis and figures | original |
| Web UI, HTTP API, device detection, launchers, folder picker | original, standard library only |
| LRIT data layer (M_PDU, CP_PDU, TP_File, xRIT headers), key-message and DES decryption, segment assembly | original (`xrit.py`); follows the KMA/NMSC decryption document and the CGMS LRIT/HRIT spec. [xrit-rx](https://github.com/sam210723/xrit-rx) by sam210723 (MIT) was used as a reference for the GK-2A packet layout; no code was copied |
| DES cipher, JPEG decoding | **reused:** [`pycryptodome`](https://github.com/Legrandin/pycryptodome) (BSD/public domain), Pillow (HPND) |
| KMA key message | **not included**; downloaded on first run from KMA's public sample program (same approach as SatDump) |
| Demo key `assets/demo_key/` | original, random keys for the simulator and tests |
| Live GK-2A image in `docs/real_partial_fd.jpg` | GK-2A IR105 data © KMA/NMSC, received by the author's station; colourised by this app |
| IR false-colour processing, geostationary reprojection | original (numpy + Pillow); the idea is credited to Sanchez (MIT); the projection follows CGMS LRIT/HRIT |
| Earth underlay `assets/underlay_bluemarble.jpg` | NASA Blue Marble, public domain |
| SDR access | the standard `rtl_sdr` / `hackrf_transfer` tools (GPL-2.0, run as separate programs); optional SoapySDR |
| numpy, scipy, numba, matplotlib | BSD-style licensed dependencies |

## Validation

`lritmon selftest --full` builds real CCSDS frames, adds LO error (up to ±30 kHz), clock error (±30 ppm) and AWGN, and decodes them end to end. Results from this release:

| Es/N0 set (dB) | Es/N0 measured | channel BER measured | BPSK theory |
|---|---|---|---|
| 0 | −0.10 | 0.0810 | 0.0787 |
| 2 | 1.94 | 0.0388 | 0.0375 |
| 4 | 3.96 | 0.0132 | 0.0125 |
| 6 | 5.97 | 0.0024 | 0.0024 |

Frames still decode at Es/N0 = −0.5 dB (Eb/N0 ≈ 2.5 dB), where RS is correcting many symbols. One 2 MS/s stream uses about a fifth of one CPU core.

`pytest` covers the PN sequence, the dual-basis tables, RS correction limits, all Viterbi variants and an end-to-end decode, the key message, and the packet-to-image round trip including a lost VCDU.

## Known limitations

- Live testing so far is two runs on one RTL-SDR station. The HackRF path and long (24 h) runs are still to be done: see [docs/HARDWARE_TEST_PLAN.md](docs/HARDWARE_TEST_PLAN.md).
- If GK-2A changes its key indexes beyond the KMA sample key table, the **Unknown key** counter goes up. On the first live runs it stayed at 0.
- Lossless-JPEG (COMS-style) segments need the optional `imagecodecs` package.
- The last one or two CADUs of a file replay stay in the decoder window and are not logged.

## License

MIT © 2026 Asmit Rai. See [LICENSE](LICENSE).
