# HTTP API

The receiver serves this API on `http://127.0.0.1:8073` (change it with `--host` and `--port`). Every response is JSON, and CORS is open, so a front end can be served from anywhere. To point the bundled UI at another host, set `window.LRITMON_API = "http://host:8073"` before `app.js` loads.

## GET /api/status

This is a live snapshot. `/api/stream` pushes the same object every 0.5 s.

```jsonc
{
  "utc": "2026-12-02T21:24:04.120Z",
  "start_utc": "2026-12-02T21:22:55.746Z",
  "running": true, "finished": false, "error": null,
  "run_dir": "runs/20261202T212255Z_hackrf",
  "source": {"kind": "hackrf", "fs": 2000000.0, "center": 1692390000.0, "fmt": "cs8", "detail": "hackrf_transfer ..."},
  "t_stream_s": 68.2,
  "signal_hz": 1692140000.0,          // expected carrier (center + if offset)
  "frame_lock": true,                 // valid CADU within lock_timeout_s
  "viterbi_sync": true,
  "carrier_lock": 0.66,               // Costas lock metric, about 1 at high SNR, 0 unlocked
  "freq_offset_hz": 11997.3,          // measured carrier offset from signal_hz
  "esn0_db": 3.88, "ebn0_db": 6.89,
  "viterbi_ber": 0.0136,
  "code_variant": 4,
  "stats": { /* same keys as session.json "stats" */ },
  "constellation": [[i, q], ...],     // last 256 symbols
  "spectrum": {"center_hz": 1692390000.0, "fs": 2000000.0, "db": [/* 256 bins, fftshifted */]}
}
```

## GET /api/history?since=<t>

These are one-second bins with `t` greater than `since` (stream seconds), for the last hour at most.

```json
[{"t": 67, "utc": "...", "cadus": 8, "rs_fail": 0, "esn0": 3.95, "esn0_demod": 3.9, "ber": 0.0131, "locked": 1, "freq": 11998.2}]
```

`esn0` and `ber` are means over the CADUs that passed RS in that second. They are `null` when no CADU passed.

## GET /api/cadus?limit=N

This returns the last N rows of `cadus.csv` as objects (200 at most).

## GET /api/events

This returns the last 200 events: `{utc, t_stream_s, event, detail}`. The event types are `start`, `lock`, `unlock`, `marker`, `error` and `stop`.

## GET /api/summary

This writes `session.json` and returns it.

## GET /api/stream

This is a Server-Sent Events stream. Each `status` event carries the `/api/status` object.

## POST /api/marker

The body is `{"text": "dish moved 2 deg east"}`. The text is logged to `events.csv` with the stream time, so changes to the setup can be lined up with the SNR record.

## POST /api/stop

This stops the receiver cleanly. The summary is written and the files are closed.

## Receiver control (app mode, `lritmon app`)

| Endpoint | Purpose |
|---|---|
| `GET /api/devices` (`?rescan=1`) | Detected SDRs: `{devices: [{id, kind, serial, name, tools}], tools: {...}}` |
| `POST /api/start` | Start receiving. Body: `{device: "rtlsdr"\|"hackrf"\|"file", serial, freq, gain, ppm, rate, lna, vga, amp, bias_tee, record_iq, label, duration, file, format, throttle}` |
| `POST /api/stop` | Stop receiving |
| `GET /api/status` | Returns `{"idle": true, ...}` while nothing is running |

## Image decoder

While receiving, `/api/status` has a `decoder` object: `vcdus`, `vcdu_gaps`, `packets`, `crc_errors`, `files_ok`, `files_bad` (incomplete files), `decrypt_fail` (key index not in the loaded key table), `images` (segments decoded), `other_files`, `last_file`, `latest_image` (`{path, mode, channel, segments, of, time}`), `key_error`, `key_file`, `key_dirs` and `image_dir`. The event stream also gets `image` and `file` events.

## Settings, images, processing

| Endpoint | Purpose |
|---|---|
| `GET/POST /api/settings` | `{save_data, save_dir, save_images, images_dir, key_dir, udp_out, udp_target, osp_server, osp_port}` plus live `outputs` counters |
| `GET /api/fs?path=` | Folder listing for the folder picker (folders only) |
| `GET /api/images` | Newest decoded images (in `<save_dir>/images`) and processed images (in `<save_dir>/processed`), plus `latest` |
| `GET /api/image?path=` | Serves an image, only from those two folders |
| `POST /api/process` | `{path, palette: natural\|storm\|thermal\|mono, underlay, threshold, softness, gamma, brightness, invert}` returns `{out, seconds, disk}` |

The folder listing exposes folder names on this computer. Keep `--host 127.0.0.1` (the default) unless you trust your network.
