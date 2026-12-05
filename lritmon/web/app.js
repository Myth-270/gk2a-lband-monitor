// lrit-monitor web UI. A plain client of the HTTP API in docs/API.md.
const API = window.LRITMON_API || "";   // e.g. "http://host:8073" to serve the UI elsewhere
const $ = (id) => document.getElementById(id);
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const store = {
  get(k, d) { try { const v = localStorage.getItem("lritmon-" + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem("lritmon-" + k, JSON.stringify(v)); } catch {} },
};

// ---------------------------------------------------------------- theme
const savedTheme = store.get("theme", null);
if (savedTheme) document.documentElement.dataset.theme = savedTheme;
$("theme").onclick = () => {
  const cur = document.documentElement.dataset.theme === "light" ? "dark" : "light";
  document.documentElement.dataset.theme = cur;
  store.set("theme", cur);
  redrawAll();
};

// ---------------------------------------------------------------- helpers
function prep(canvas) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  return [ctx, w, h];
}
function text(ctx, t, x, y, align = "left") {
  ctx.fillStyle = css("--dim");
  ctx.font = `10px ${css("--mono")}`;
  ctx.textAlign = align;
  ctx.fillText(t, x, y);
}
function hline(ctx, x0, x1, y) {
  ctx.strokeStyle = css("--line");
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(x0, Math.round(y) + 0.5);
  ctx.lineTo(x1, Math.round(y) + 0.5);
  ctx.stroke();
}
const fmt = (v, d = 2) => (v === null || v === undefined || Number.isNaN(v) ? "--" : Number(v).toFixed(d));
const hms = (s) => {
  if (s === null || s === undefined) return "--";
  s = Math.floor(s);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
  return h ? `${h}h ${String(m).padStart(2, "0")}m` : m ? `${m}m ${String(x).padStart(2, "0")}s` : `${x}s`;
};
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function getJSON(p) {
  const r = await fetch(API + p, { cache: "no-store" });
  if (!r.ok) throw new Error(r.status);
  return r.json();
}
async function postJSON(p, body) {
  const r = await fetch(API + p, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  return r.json();
}

// ---------------------------------------------------------------- state
let status = null;
let history = [];
let lastT = -1;
let lastRunDir = null;

// ---------------------------------------------------------------- receiver setup
const MANUAL = [
  { id: "manual:rtlsdr", kind: "rtlsdr", serial: null, name: "RTL-SDR", manual: true },
  { id: "manual:hackrf", kind: "hackrf", serial: null, name: "HackRF One", manual: true },
  { id: "file", kind: "file", serial: null, name: "IQ file", manual: true },
];
let devs = [];
let selected = store.get("device", null);
let settings = store.get("settings", {
  freq: 1692.14, bias_tee: false, label: "", record_iq: false, duration_h: 0,
  gain: 40, ppm: 0, rtl_rate: 1.024, lna: 32, vga: 30, amp: false, hackrf_rate: 2.0,
  file: "", file_rate: 2.0, format: "cs8", throttle: true,
});

async function scan(rescan = false) {
  $("scan-info").textContent = "Scanning…";
  $("rescan").disabled = true;
  try {
    const r = await getJSON("/api/devices" + (rescan ? "?rescan=1" : ""));
    devs = r.devices || [];
    const n = devs.filter((d) => d.tools).length;
    $("scan-info").textContent = r.note ? r.note : n ? `${n} SDR found` : "No SDR found";
    const missing = [];
    if (r.tools && !r.tools.rtl_sdr) missing.push("rtl_sdr");
    if (r.tools && !r.tools.hackrf_transfer) missing.push("hackrf_transfer");
    if (missing.length && !n) $("scan-info").textContent += ` · not installed: ${missing.join(", ")}`;
    if (!selected || ![...devs, ...MANUAL].some((d) => d.id === selected)) {
      const first = devs.find((d) => d.tools);
      selected = first ? first.id : "file";
    }
  } catch {
    $("scan-info").textContent = "Scan failed";
  }
  $("rescan").disabled = false;
  renderDevices();
}

function renderDevices() {
  const detectedKinds = new Set(devs.filter((d) => d.tools).map((d) => d.kind));
  const manual = MANUAL.filter((m) => m.kind === "file" || !detectedKinds.has(m.kind));
  const all = [...devs, ...manual];
  $("dev-list").innerHTML = all
    .map((d) => {
      const desc = d.kind === "file" ? "Replay a recording" : d.manual ? "Not detected, try anyway" : d.tools ? "Connected" : "Seen on USB, tools missing";
      return `<button class="dev${d.id === selected ? " sel" : ""}${d.manual && d.kind !== "file" ? " off" : ""}" data-id="${esc(d.id)}">
        <div class="t">${esc(d.name)}</div><div class="d">${desc}</div></button>`;
    })
    .join("");
  $("dev-list").querySelectorAll(".dev").forEach((b) => {
    b.onclick = () => { selected = b.dataset.id; store.set("device", selected); renderDevices(); };
  });
  renderForm(all.find((d) => d.id === selected) || all[0]);
}

function field(key, label, type = "number", extra = "") {
  const v = settings[key];
  if (type === "checkbox")
    return `<label class="check"><input type="checkbox" data-k="${key}" ${v ? "checked" : ""}> ${label}</label>`;
  return `<div class="field ${extra}"><label>${label}</label><input type="${type}" data-k="${key}" value="${esc(v)}" ${type === "number" ? 'step="any"' : ""}></div>`;
}

function renderForm(d) {
  if (!d) return;
  let f = "";
  if (d.kind === "rtlsdr") f += field("gain", "Gain (dB)") + field("ppm", "PPM correction") + field("rtl_rate", "Sample rate (MS/s)");
  if (d.kind === "hackrf") f += field("lna", "LNA gain (0–40, step 8)") + field("vga", "VGA gain (0–62, step 2)") + field("hackrf_rate", "Sample rate (MS/s)") + field("amp", "RF amp (+14 dB)", "checkbox");
  if (d.kind === "file") {
    f += field("file", "File path", "text", "wide") + field("file_rate", "Sample rate (MS/s)");
    f += `<div class="field"><label>Format</label><select data-k="format">${["cs8", "cu8", "cs16", "cf32"].map((x) => `<option${settings.format === x ? " selected" : ""}>${x}</option>`).join("")}</select></div>`;
    f += field("throttle", "Real-time replay", "checkbox");
  }
  f += field("freq", "Frequency (MHz)") + field("duration_h", "Stop after (h, 0 = never)") + field("label", "Run label", "text");
  if (d.kind !== "file") f += field("bias_tee", "Bias tee (power LNA)", "checkbox") + field("record_iq", "Record raw IQ", "checkbox");
  $("dev-form").innerHTML = f;
  $("dev-form").querySelectorAll("[data-k]").forEach((el) => {
    el.onchange = () => {
      const k = el.dataset.k;
      settings[k] = el.type === "checkbox" ? el.checked : el.type === "number" ? Number(el.value) : el.value;
      store.set("settings", settings);
    };
  });
}

function startParams() {
  const all = [...devs, ...MANUAL];
  const d = all.find((x) => x.id === selected);
  if (!d) return null;
  const s = settings;
  const p = { device: d.kind, serial: d.serial, freq: s.freq * 1e6, label: s.label || d.kind, duration: (s.duration_h || 0) * 3600 };
  if (d.kind === "rtlsdr") Object.assign(p, { gain: s.gain, ppm: s.ppm, rate: s.rtl_rate * 1e6 });
  if (d.kind === "hackrf") Object.assign(p, { lna: s.lna, vga: s.vga, amp: s.amp, rate: s.hackrf_rate * 1e6 });
  if (d.kind === "file") Object.assign(p, { file: s.file, rate: s.file_rate * 1e6, format: s.format, throttle: s.throttle });
  else Object.assign(p, { bias_tee: s.bias_tee, record_iq: s.record_iq });
  return p;
}

$("rescan").onclick = () => scan(true);
$("startstop").onclick = async () => {
  const btn = $("startstop");
  const msg = $("setup-msg");
  msg.className = "small";
  btn.disabled = true;
  if (status && status.running) {
    msg.textContent = "Stopping…";
    await postJSON("/api/stop");
    msg.textContent = "Stopped. Logs are saved.";
  } else {
    const p = startParams();
    msg.textContent = "Starting…";
    const r = await postJSON("/api/start", p).catch((e) => ({ ok: false, error: String(e) }));
    if (r.ok) {
      msg.textContent = r.run_dir ? `Logging to ${r.run_dir}` : "Receiving (not saving)";
      history = []; lastT = -1;
    } else {
      msg.className = "small err";
      msg.textContent = r.error || "Could not start";
    }
  }
  btn.disabled = false;
};

function renderSetupState() {
  const running = !!(status && status.running);
  $("setup").classList.toggle("collapsed", running);
  $("rescan").disabled = running;
  const btn = $("startstop");
  btn.textContent = running ? "Stop" : "Start";
  btn.classList.toggle("stop", running);
  if (running && status.source) {
    const s = status.source;
    $("setup-msg").className = "small";
    $("setup-msg").textContent = `Receiving · ${s.kind} · ${(s.fs / 1e6).toFixed(3)} MS/s · ${status.run_dir ? "logs in " + status.run_dir : "not saving"}`;
  }
}

// ---------------------------------------------------------------- hero
function renderHero() {
  const s = status;
  const big = $("big");
  const live = s && !s.idle;
  big.textContent = live && s.ebn0_db !== null ? s.ebn0_db.toFixed(1) : "--.-";
  big.parentElement.classList.toggle("dimmed", !(live && s.frame_lock));
  const pill = $("state");
  let label = "Idle", cls = "";
  if (s && s.error) { label = "Error"; cls = "warn"; }
  else if (live && s.running) {
    label = s.frame_lock ? "Locked" : s.viterbi_sync ? "Syncing" : "Searching";
    cls = s.frame_lock ? "lock" : "";
  } else if (live && s.finished) label = "Stopped";
  pill.className = "pill " + cls;
  pill.querySelector("b").textContent = label;
  if (!live) {
    $("src").textContent = "Not receiving. Choose a device above and press Start.";
    $("kv").innerHTML = "";
    return;
  }
  const st = s.stats;
  const kv = [
    ["Es/N0", fmt(s.esn0_db, 2), "dB"],
    ["Viterbi BER", s.viterbi_ber === null ? "--" : s.viterbi_ber.toExponential(1), ""],
    ["Freq. offset", fmt(s.freq_offset_hz / 1000, 2), "kHz"],
    ["Carrier lock", fmt(s.carrier_lock, 2), ""],
    ["CADUs ok", `${st.rs_ok}`, `/ ${st.cadus}`],
    ["RS corrected", `${st.rs_corrections}`, "sym"],
    ["Frames lost", `${st.frames_lost_vc_counter}`, `${fmt(st.frame_loss_pct, 2)}%`, st.frames_lost_vc_counter > 0],
    ["Uptime", fmt(st.uptime_pct_after_first_lock, 1), "%"],
    ["First lock", st.first_lock_s === null ? "--" : fmt(st.first_lock_s, 1), "s"],
    ["Lock losses", `${st.lock_losses}`, "", st.lock_losses > 0],
    ["Longest outage", fmt(st.outage_longest_s, 1), "s"],
    ["Run time", hms(st.run_s), ""],
  ];
  $("kv").innerHTML = kv
    .map(([k, v, u, a]) => `<div class="kv${a ? " alert" : ""}"><div class="k">${k}</div><div class="v">${v}<small>${u}</small></div></div>`)
    .join("");
  const src = s.source;
  $("src").textContent = `${src.kind} · tuned ${(src.center / 1e6).toFixed(3)} MHz · ${(src.fs / 1e6).toFixed(3)} MS/s`;
  $("run-dir").textContent = s.run_dir || "not saving";
  $("code-var").textContent = s.viterbi_sync ? `code variant ${s.code_variant}` : "";
  if (s.error) { $("setup-msg").className = "small err"; $("setup-msg").textContent = s.error; }
}

// ---------------------------------------------------------------- charts
function renderSeries(canvas, key, opts) {
  const [ctx, w, h] = prep(canvas);
  const pad = { l: 36, r: 6, t: 8, b: 16 };
  const win = 600;
  const tEnd = history.length ? history[history.length - 1].t : 0;
  const tStart = tEnd - win;
  const pts = history.filter((r) => r.t > tStart);
  const tr = (v) => (opts.log ? Math.log10(Math.max(v, 1e-5)) : v);
  const vals = pts.map((r) => r[key]).filter((v) => v !== null).map(tr);
  let lo = opts.min ?? (vals.length ? Math.floor(Math.min(...vals) - 1) : 0);
  let hi = opts.max ?? (vals.length ? Math.ceil(Math.max(...vals) + 1) : 10);
  if (hi - lo < 1e-6) hi = lo + 1;
  const X = (t) => pad.l + ((t - tStart) / win) * (w - pad.l - pad.r);
  const Y = (v) => pad.t + (1 - (v - lo) / (hi - lo)) * (h - pad.t - pad.b);
  const ticks = opts.log ? [-5, -4, -3, -2, -1].filter((v) => v >= lo && v <= hi) : [lo, (lo + hi) / 2, hi];
  ticks.forEach((v) => { hline(ctx, pad.l, w - pad.r, Y(v)); text(ctx, opts.log ? `1e${v}` : v.toFixed(0), pad.l - 6, Y(v) + 3, "right"); });
  text(ctx, "−10 min", pad.l, h - 2);
  text(ctx, "now", w - pad.r, h - 2, "right");
  // unlocked seconds as a thin accent band at the bottom
  if (opts.lockMarks) {
    ctx.fillStyle = css("--accent");
    pts.forEach((r) => { if (!r.locked) ctx.fillRect(X(r.t) - 1, h - pad.b - 3, 2, 3); });
  }
  ctx.strokeStyle = css("--fg");
  ctx.lineWidth = 1.4;
  ctx.lineJoin = "round";
  ctx.beginPath();
  let pen = false, prevT = null;
  pts.forEach((r) => {
    const v = r[key];
    if (v === null || (prevT !== null && r.t - prevT > 2)) pen = false;
    if (v !== null) {
      const x = X(r.t), y = Y(Math.min(hi, Math.max(lo, tr(v))));
      pen ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
      pen = true;
      prevT = r.t;
    }
  });
  ctx.stroke();
}

function renderConst() {
  const [ctx, w, h] = prep($("c-const"));
  const s = Math.min(w, h) - 10;
  const cx = w / 2, cy = h / 2, sc = s / 2 / 2.0;
  ctx.strokeStyle = css("--line");
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(cx - s / 2, cy + 0.5); ctx.lineTo(cx + s / 2, cy + 0.5);
  ctx.moveTo(cx + 0.5, cy - s / 2); ctx.lineTo(cx + 0.5, cy + s / 2);
  ctx.stroke();
  ctx.strokeRect(cx - s / 2 + 0.5, cy - s / 2 + 0.5, s, s);
  if (!status || status.idle || !status.constellation) return;
  ctx.fillStyle = css("--fg");
  ctx.globalAlpha = 0.55;
  status.constellation.forEach(([i, q]) => ctx.fillRect(cx + i * sc - 1, cy - q * sc - 1, 2, 2));
  ctx.globalAlpha = 1;
  text(ctx, "I", cx + s / 2 - 4, cy - 5, "right");
  text(ctx, "Q", cx + 5, cy - s / 2 + 11);
}

function renderSpectrum() {
  const [ctx, w, h] = prep($("c-spec"));
  if (!status || status.idle || !status.spectrum) { text(ctx, "no data", 0, 14); return; }
  const sp = status.spectrum;
  const d = sp.db;
  const n = d.length;
  const lo = Math.min(...d) - 1, hi = Math.max(...d) + 1;
  const ph = h - 16;
  const X = (i) => (i / (n - 1)) * w;
  const Y = (v) => ph - ((v - lo) / (hi - lo)) * (ph - 4);
  for (let k = 0; k <= 4; k++) hline(ctx, 0, w, (ph / 4) * k);
  ctx.beginPath();
  d.forEach((v, i) => (i ? ctx.lineTo(X(i), Y(v)) : ctx.moveTo(X(i), Y(v))));
  ctx.strokeStyle = css("--fg");
  ctx.lineWidth = 1.2;
  ctx.stroke();
  ctx.lineTo(w, ph); ctx.lineTo(0, ph); ctx.closePath();
  ctx.globalAlpha = 0.08; ctx.fillStyle = css("--fg"); ctx.fill(); ctx.globalAlpha = 1;
  const sigHz = status.signal_hz + status.freq_offset_hz - sp.center_hz;
  const xs = (sigHz / sp.fs + 0.5) * w;
  if (xs > 0 && xs < w) {
    ctx.setLineDash([3, 3]);
    ctx.strokeStyle = css("--accent");
    ctx.beginPath(); ctx.moveTo(xs + 0.5, 0); ctx.lineTo(xs + 0.5, ph); ctx.stroke();
    ctx.setLineDash([]);
  }
  text(ctx, `${((sp.center_hz - sp.fs / 2) / 1e6).toFixed(3)}`, 0, h - 2);
  text(ctx, `${(sp.center_hz / 1e6).toFixed(3)} MHz`, w / 2, h - 2, "center");
  text(ctx, `${((sp.center_hz + sp.fs / 2) / 1e6).toFixed(3)}`, w, h - 2, "right");
  $("spec-info").textContent = `${(hi - lo - 2).toFixed(0)} dB range · dashed = LRIT carrier`;
}

function renderLockStrip() {
  const [ctx, w, h] = prep($("c-lock"));
  const bw = 3, gap = 1, cols = Math.floor(w / (bw + gap));
  const pts = history.slice(-cols);
  const fg = css("--fg"), faint = css("--faint"), acc = css("--accent");
  for (let k = 0; k < cols; k++) {
    const r = pts[k];
    const x = k * (bw + gap);
    if (!r) { ctx.fillStyle = faint; ctx.fillRect(x, h - 4, bw, 4); continue; }
    ctx.fillStyle = r.locked ? fg : acc;
    const bh = r.locked ? h : h * 0.35;
    ctx.fillRect(x, h - bh, bw, bh);
  }
}

function renderVcid() {
  const [ctx, w, h] = prep($("c-vcid"));
  if (!status || status.idle) { text(ctx, "no frames yet", 0, 14); return; }
  const counts = status.stats.vcid_counts;
  const keys = Object.keys(counts);
  if (!keys.length) { text(ctx, "no frames yet", 0, 14); return; }
  const max = Math.max(...Object.values(counts));
  const rowH = Math.min(24, (h - 4) / keys.length);
  keys.forEach((k, i) => {
    const y = 4 + i * rowH + rowH / 2;
    text(ctx, `VC${k.padStart(2, "0")}${k === "63" ? " fill" : ""}`, 0, y + 3);
    const x0 = 70, x1 = w - 50;
    ctx.fillStyle = css("--faint");
    ctx.fillRect(x0, y - 2, x1 - x0, 4);
    ctx.fillStyle = css("--fg");
    ctx.fillRect(x0, y - 2, ((x1 - x0) * counts[k]) / max, 4);
    text(ctx, String(counts[k]), w, y + 3, "right");
  });
}

function renderEvents(list) {
  $("events").innerHTML = list.slice(-40).reverse()
    .map((e) => `<li><span class="t">${e.utc.slice(11, 19)}</span><span class="e-${e.event}">${e.event}</span><span>${esc(e.detail)}</span></li>`)
    .join("");
}

function renderCadus(rows) {
  $("cadus").querySelector("tbody").innerHTML = rows.slice(-16).reverse()
    .map((r) => {
      const bad = String(r.rs_ok) !== "1";
      return `<tr><td>${r.idx}</td><td>${r.utc.slice(11, 23)}</td><td>${r.vcid}</td><td>${r.vc_counter}${r.vc_gap ? ` <span class="dim">+${r.vc_gap}</span>` : ""}</td><td>${Number(r.esn0_db).toFixed(2)}</td><td>${Number(r.viterbi_ber).toExponential(1)}</td><td class="${bad ? "bad" : ""}">${bad ? "fail" : r.rs_total}</td><td>${r.asm_errors}</td><td>${Math.round(r.freq_offset_hz)}</td></tr>`;
    })
    .join("");
}

function redrawAll() {
  renderHero();
  renderSetupState();
  renderSeries($("c-snr"), "esn0", { lockMarks: true });
  renderSeries($("c-ber"), "ber", { log: true, min: -5, max: -0.5 });
  renderConst();
  renderSpectrum();
  renderLockStrip();
  renderVcid();
}

// ---------------------------------------------------------------- data
async function pollSlow() {
  try {
    if (status && !status.idle) {
      if (status.run_dir !== lastRunDir) { history = []; lastT = -1; lastRunDir = status.run_dir; }
      const h = await getJSON(`/api/history?since=${lastT}`);
      if (h.length) {
        history = history.concat(h).slice(-3600);
        lastT = history[history.length - 1].t;
      }
      renderCadus(await getJSON("/api/cadus?limit=16"));
      renderEvents(await getJSON("/api/events"));
    }
  } catch {}
  redrawAll();
}

function onStatus(s) {
  const wasRunning = status && status.running;
  status = s;
  renderDecoder();
  renderHero();
  renderSetupState();
  renderConst();
  renderSpectrum();
  if (wasRunning && !s.running) scan(false);
}

function connect() {
  if (window.EventSource) {
    const es = new EventSource(API + "/api/stream");
    es.addEventListener("status", (e) => onStatus(JSON.parse(e.data)));
    es.onerror = () => { es.close(); setTimeout(connect, 2000); };
  } else {
    setInterval(async () => { try { onStatus(await getJSON("/api/status")); } catch {} }, 500);
  }
}

$("marker").onsubmit = async (e) => {
  e.preventDefault();
  const t = $("marker-text").value.trim();
  if (!t) return;
  await postJSON("/api/marker", { text: t });
  $("marker-text").value = "";
  pollSlow();
};

setInterval(() => { $("clock").textContent = new Date().toISOString().slice(11, 19) + " UTC"; }, 500);
window.addEventListener("resize", redrawAll);
redrawAll();
scan(false);
connect();
pollSlow();
setInterval(pollSlow, 1000);

// ================================================================ tabs
document.querySelectorAll(".tab").forEach((t) => {
  t.onclick = () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("sel", x === t));
    $("tab-live").hidden = t.dataset.tab !== "live";
    $("tab-proc").hidden = t.dataset.tab !== "proc";
    store.set("tab", t.dataset.tab);
    if (t.dataset.tab === "proc") loadImages();
    else redrawAll();
  };
});
if (store.get("tab", "live") === "proc") document.querySelector('.tab[data-tab="proc"]').click();

// ================================================================ settings + folder picker
let appSettings = {};
async function loadSettings() {
  try { appSettings = await getJSON("/api/settings"); } catch { return; }
  renderSettings();
}
async function saveSettings(upd) {
  appSettings = await postJSON("/api/settings", upd);
  renderSettings();
}
function renderSettings() {
  const s = appSettings;
  $("save-toggle").checked = !!s.save_data;
  $("save-path").textContent = s.save_data ? s.save_dir : "Not saving: statistics are shown live but nothing is written to disk";
  $("save-change").hidden = !s.save_data;
  const imgDir = s.images_dir || ((s.save_dir || "runs").replace(/[\\/]$/, "") + "/images");
  $("saveimg-toggle").checked = !!s.save_images;
  $("saveimg-path").textContent = s.save_images ? imgDir : "Not saving images: the newest one is still shown, older ones are deleted";
  $("saveimg-change").hidden = !s.save_images;
}

function renderDecoder() {
  const d = status && status.decoder;
  if (!d) { $("dec").innerHTML = ""; return; }
  $("img-dir").textContent = d.image_dir || "";
  const kv = [
    ["Files decoded", d.files_ok, ""],
    ["Images", d.images, "segments"],
    ["Packet CRC errors", d.crc_errors, "", d.crc_errors > 0],
    ["Incomplete files", d.files_bad, "", d.files_bad > 0],
    ["Unknown key", d.decrypt_fail, "", d.decrypt_fail > 0],
    ["Last file", d.last_file ? d.last_file.replace(/\.lrit$/, "") : "--", ""],
  ];
  $("dec").innerHTML = kv.map(([k, v, u, a]) => `<div class="kv${a ? " alert" : ""}"><div class="k">${k}</div><div class="v" title="${esc(v)}">${esc(v)}<small>${u}</small></div></div>`).join("");
  if (d.key_error && !d.latest_image) $("latest-name").textContent = "Decryption key: " + d.key_error;
}

let pickerCb = null;
async function openPicker(title, start, cb) {
  pickerCb = cb;
  $("picker-title").textContent = title;
  $("picker").hidden = false;
  await browse(start);
}
async function browse(path) {
  const r = await getJSON("/api/fs" + (path ? `?path=${encodeURIComponent(path)}` : ""));
  $("picker").dataset.path = r.path;
  $("picker").dataset.parent = r.parent || "";
  $("picker").dataset.home = r.home;
  $("picker-path").textContent = r.path;
  $("picker-input").value = "";
  $("picker-list").innerHTML = r.dirs.length
    ? r.dirs.map((d) => `<li data-d="${esc(d)}">${esc(d)}</li>`).join("")
    : `<li class="dim">${r.exists === false ? "New folder: it will be created when it is first used" : "No sub-folders"}</li>`;
  $("picker-list").querySelectorAll("li[data-d]").forEach((li) => {
    li.onclick = () => browse(r.path.replace(/[\\/]$/, "") + (r.path.includes("\\") ? "\\" : "/") + li.dataset.d);
  });
  $("picker-roots").innerHTML = (r.roots || []).map((x) => `<button class="btn small-btn" data-r="${esc(x)}">${esc(x)}</button>`).join("");
  $("picker-roots").querySelectorAll("button").forEach((b) => (b.onclick = () => browse(b.dataset.r)));
}
$("picker-up").onclick = () => { const p = $("picker").dataset.parent; if (p) browse(p); };
$("picker-home").onclick = () => browse($("picker").dataset.home);
$("picker-go").onclick = () => browse($("picker-input").value.trim());
$("picker-close").onclick = () => closePicker(true);
$("picker-ok").onclick = () => { const p = $("picker").dataset.path; const cb = pickerCb; closePicker(); cb && cb(p); };
function closePicker(cancel = false) {
  $("picker").hidden = true;
  if (cancel && pickerCb && pickerCb.onCancel) pickerCb.onCancel();
  pickerCb = null;
}

$("save-toggle").onchange = () => {
  if ($("save-toggle").checked) {
    // ask where to save every time saving is switched on
    const cb = (p) => saveSettings({ save_data: true, save_dir: p });
    cb.onCancel = () => { $("save-toggle").checked = false; };
    openPicker("Save data to…", appSettings.save_dir, cb);
  } else {
    saveSettings({ save_data: false });
  }
};
$("save-change").onclick = () => openPicker("Save data to…", appSettings.save_dir, (p) => saveSettings({ save_dir: p }));
const imgStart = () => appSettings.images_dir || (appSettings.save_dir || "").replace(/[\\/]$/, "") + "/images";
$("saveimg-toggle").onchange = () => {
  if ($("saveimg-toggle").checked) {
    const cb = (p) => saveSettings({ save_images: true, images_dir: p });
    cb.onCancel = () => { $("saveimg-toggle").checked = false; };
    openPicker("Save images to…", imgStart(), cb);
  } else {
    saveSettings({ save_images: false });
  }
};
$("saveimg-change").onclick = () => openPicker("Save images to…", imgStart(), (p) => saveSettings({ images_dir: p }));

// ================================================================ images
let images = [];
let selImg = null;
const imgURL = (p) => `${API}/api/image?path=${encodeURIComponent(p)}&t=${Date.now()}`;
const ago = (t) => { const s = Date.now() / 1000 - t; return s < 90 ? `${Math.round(s)} s ago` : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 172800 ? `${Math.round(s / 3600)} h ago` : new Date(t * 1000).toISOString().slice(0, 10); };
let latestShown = null;

async function loadImages() {
  let r;
  try { r = await getJSON("/api/images"); } catch { return; }
  images = r.images || [];
  $("img-dir2").textContent = `Decoded images: ${r.dir}`;
  // latest card
  const l = images[0];
  if (l && l.path !== latestShown) {
    latestShown = l.path;
    $("latest-img").src = imgURL(l.path);
    $("latest-link").href = imgURL(l.path);
  }
  if (l) {
    $("latest-name").innerHTML = `<span class="num">${esc(l.rel)}</span><br>${ago(l.mtime)}${l.channel ? ` · ${l.channel}` : ""}`;
    $("latest-process").hidden = false;
  } else {
    $("latest-name").textContent = "No image decoded yet. A GK-2A LRIT full disk takes about 10 minutes to arrive.";
    $("latest-process").hidden = true;
  }
  // processing list
  $("img-list").innerHTML = images.length
    ? images.map((im, i) => `<li data-i="${i}" class="${selImg && selImg.path === im.path ? "sel" : ""}"><span class="n">${esc(im.rel)}</span><span class="t">${ago(im.mtime)}</span></li>`).join("")
    : `<li class="dim">No images found</li>`;
  $("img-list").querySelectorAll("li[data-i]").forEach((li) => (li.onclick = () => selectImage(images[+li.dataset.i])));
}
function selectImage(im) {
  selImg = im;
  $("pp-src").src = imgURL(im.path);
  $("pp-run").disabled = false;
  $("pp-msg").textContent = im.name;
  $("img-list").querySelectorAll("li[data-i]").forEach((li) => li.classList.toggle("sel", images[+li.dataset.i] === im));
}
$("img-refresh").onclick = loadImages;
$("latest-process").onclick = () => {
  document.querySelector('.tab[data-tab="proc"]').click();
  if (images[0]) selectImage(images[0]);
};

const PP = ["threshold", "softness", "gamma", "brightness"];
const ppSaved = store.get("proc", {});
PP.forEach((k) => {
  const el = $("pp-" + k);
  if (ppSaved[k] !== undefined) el.value = ppSaved[k];
  const show = () => ($(`pp-${k}-v`).textContent = el.value);
  el.oninput = show;
  show();
});
if (ppSaved.palette) $("pp-palette").value = ppSaved.palette;
if (ppSaved.underlay !== undefined) $("pp-underlay").checked = ppSaved.underlay;
if (ppSaved.invert !== undefined) $("pp-invert").checked = ppSaved.invert;

$("pp-run").onclick = async () => {
  if (!selImg) return;
  const opts = {
    path: selImg.path, palette: $("pp-palette").value, underlay: $("pp-underlay").checked, invert: $("pp-invert").checked,
    threshold: +$("pp-threshold").value, softness: +$("pp-softness").value, gamma: +$("pp-gamma").value, brightness: +$("pp-brightness").value,
  };
  store.set("proc", opts);
  $("pp-run").disabled = true;
  $("pp-msg").textContent = "Processing…";
  const r = await postJSON("/api/process", opts).catch((e) => ({ ok: false, error: String(e) }));
  $("pp-run").disabled = false;
  if (!r.ok) { $("pp-msg").textContent = r.error || "Failed"; return; }
  $("pp-msg").textContent = `Saved ${r.out} (${r.seconds} s)`;
  $("pp-result").src = imgURL(r.out);
  $("pp-open").href = imgURL(r.out);
  $("pp-open").hidden = false;
};

loadSettings();
loadImages();
setInterval(() => { loadImages(); loadSettings(); }, 5000);
