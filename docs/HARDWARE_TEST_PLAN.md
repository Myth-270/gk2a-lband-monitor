# Hardware test plan

This is what still has to be checked on the real station: the grid dish, the 1.4 GHz boom feed, the SAWbird+ GOES LNA, 15 m of LMR-400, and the RTL-SDR or HackRF One. The first live runs (RTL-SDR, 2026-12-04) confirmed decoding, RS and decryption on the real signal; see "Field results" in the README. Steps 1 to 4 still need doing with the HackRF and with version 0.5 or later. Steps 5 to 7 produce the data for the paper.

Send back the `runs/<run>/` folder after each step (zip it). `cadus.csv` and `session.json` are enough unless a step asks for IQ.

## 0. Install and self test (about 10 min)

```bash
cd gk2a-lband-monitor
./start.sh                     # sets up .venv, opens the app; Ctrl+C to quit
.venv/bin/lritmon selftest --full   # expect RESULT: PASS
rtl_test -t                    # RTL-SDR present (if using one)
hackrf_info                    # HackRF present (if using one)
```

## 1. First light with the HackRF (about 15 min)

This uses the same setup as your SatDump measurement.

```bash
lritmon rx --device hackrf --lna 32 --vga 30 --bias-tee --label hackrf_first --record-iq --duration 300
```

- Check the SAWbird+ GOES supply first. `--bias-tee` puts 3.3 V on the HackRF antenna port. If the LNA needs more, power it separately and leave `--bias-tee` off.
- In the UI, the red marker on the spectrum should sit on the hump at 1692.14 MHz. The status pill should go from SEARCH to SYNC to LOCK, and the constellation should split into two clouds.
- If it never locks: raise `--lna` in 8 dB steps and `--vga` in 2 dB steps until the hump stands well above the floor, without the floor rising everywhere. The acquisition covers ±60 kHz of LO error, which is enough for a HackRF without a TCXO (±20 ppm is about ±34 kHz). If `freq_offset_hz` keeps jumping around, send me the value.
- Keep this run's `baseband.cs8` (about 1.2 GB for 5 min). If anything doesn't lock, I can debug it from that file with no hardware.

**Pass:** `rs_ok` > 95 % of `cadus` and `first_lock_s` < 5 s.

## 1b. Live images (no extra software, about 15 min)

Keep the receiver running from step 1 for at least 10 minutes, so a full-disk product goes past (GK-2A LRIT sends IR105 full disks every 10 min).

**Pass:** In the Live tab, the **Latest image** card shows a GK2A_FD_IR105 image, **Files decoded** goes up, and **Unknown key** stays at 0. If Unknown key goes up, GK-2A is using a key index that is not in the KMA key table: send me `runs/<run>/frames.vcdu` and the event list.

## 2. Cross-check against SatDump (about 20 min)

In the same sky conditions, within the same hour:
1. Run SatDump's GK-2A LRIT pipeline for 5 min. Note its SNR and BER readout, or screenshot it.
2. Run `lritmon rx --device hackrf ... --duration 300 --label hackrf_vs_satdump`.
3. Load the new `frames.cadu` into SatDump at the CADU level (GK-2A LRIT, input level "cadu"). Check that an image or products come out. This confirms the Reed-Solomon and derandomiser on real data.

**Pass:** SatDump produces products from `frames.cadu`, and the Viterbi BER is close to SatDump's (your earlier SatDump BER was 0.0134).

## 3. RTL-SDR (about 15 min)

```bash
lritmon rx --device rtlsdr --gain 40 --bias-tee --label rtl --duration 600
```

Try gain values of 30, 40 and 49.6. Use the `--label` option to name each run. **Pass:** the same as step 1. This gives you the RTL-vs-HackRF comparison table for the paper (same antenna, same hour).

## 4. Replay check (5 min, no hardware)

```bash
lritmon rx --device file --file runs/<hackrf_first>/baseband.cs8 --format cs8 --rate 2e6 --label replay --no-ui
lritmon analyze runs/<replay>
```

The CADU count and Es/N0 statistics should match step 1. This shows the numbers in the paper can be reproduced from the archived IQ.

## 5. 24-hour availability run (unattended)

```bash
lritmon rx --device hackrf --lna 32 --vga 30 --bias-tee --label 24h --duration 86400 --host 0.0.0.0
lritmon analyze runs/<24h>
```

Don't use `--record-iq` here, because 24 h would be about 350 GB. Use the marker box in the UI for anything that happens, such as rain, someone touching the dish or a power cut. This run replaces the unmeasured "97.3 % uptime" claim with measured uptime, lock losses, outage lengths and frame loss. Use `figures/availability.pdf` and `figures/timeline.pdf` in the paper.

## 6. Feed experiment (optional, strengthens the paper)

The link budget suggests the 1.4 GHz feed costs about 4.4 to 6.7 dB. If you can get or build a feed tuned for 1.69 GHz:
- Record 30 min with the current feed and 30 min with the new one, at the same time of day and with the same gains.
- Add markers when you swap feeds.

The difference in `esn0_db` median gives you a measured feed penalty, with a confidence interval from the per-CADU data.

## 7. Pointing sensitivity (optional, about 15 min)

Leave the receiver running. Step the dish in small azimuth increments and add a marker at each position, for example "az +1°". The Es/N0 timeline then becomes a measured beam pattern.

## Things to report back if something is off

- the run folder: `session.json`, `events.csv`, `cadus.csv`
- the console output, including any `hackrf_transfer` or `rtl_sdr` error lines
- a screenshot of the UI
- for no-lock problems, a short IQ recording (`--record-iq --duration 60`)
