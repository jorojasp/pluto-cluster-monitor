// Pluto Cluster Monitor - local web frontend
// No external dependencies (no CDN, no build step) so this keeps working
// in a lab with no internet access. Charts are hand-drawn on <canvas>.

const MAX_HISTORY_POINTS = 120;

const els = {
  statusDot: document.getElementById("status-dot"),
  statusText: document.getElementById("status-text"),
  errorBanner: document.getElementById("error-banner"),
  connectedRadios: document.getElementById("connected-radios"),
  overallBanner: document.getElementById("overall-banner"),
  groupsGrid: document.getElementById("groups-grid"),
  btnStart: document.getElementById("btn-start"),
  btnStop: document.getElementById("btn-stop"),
  mode: document.getElementById("mode"),
  toneField: document.getElementById("tone-field"),
  digitalFields: document.getElementById("digital-fields"),
  chartPower: document.getElementById("chart-power"),
  chartNoise: document.getElementById("chart-noise"),
  legendPower: document.getElementById("legend-power"),
  legendNoise: document.getElementById("legend-noise"),
  usersPanel: document.getElementById("users-panel"),
  superframe: document.getElementById("superframe"),
  userKpis: document.getElementById("user-kpis"),
  usersGrid: document.getElementById("users-grid"),
  chartUsers: document.getElementById("chart-users"),
  legendUsers: document.getElementById("legend-users"),
  constellationPanel: document.getElementById("constellation-panel"),
  constellationGrid: document.getElementById("constellation-grid"),
};

// Mode name -> control group ("tone", "digital" or "ofdm"), from /api/config.
const modeControls = new Map([["SineWave", "tone"], ["BPSK", "digital"], ["QPSK", "digital"], ["16QAM", "digital"]]);

const configFieldIds = [
  "center_frequency_hz",
  "sample_rate_hz",
  "rx_gain_db",
  "tx_gain_db",
  "tone_frequency_hz",
  "sps",
  "data_bits",
  "gap_us",
  "update_period_s",
];

// group_name -> array of {t, value}
const powerHistory = {};
const noiseHistory = {};
let historyStart = null;
let historySession = null;
const lastSampleByGroup = new Map();
const chartRanges = new Map();

// Multiple-access modes: the last USER_WINDOW frames of each radio that
// reports a user number, and the throughput history per user (kb/s).
const USER_WINDOW = 50;
const userWindows = new Map();
const userHistory = {};

// Equalized symbols of the last CONSTELLATION_FRAMES frames of each radio.
const CONSTELLATION_FRAMES = 3;
const constellationFrames = new Map();

// Keep each group the same color in both charts and their legends.
const GROUP_PALETTE = ["#56B4E9", "#E69F00", "#009E73", "#CC79A7", "#F0E442", "#D55E00"];
const groupColors = new Map([["A", GROUP_PALETTE[0]], ["B", GROUP_PALETTE[1]]]);

function colorForGroup(name) {
  if (!groupColors.has(name)) {
    groupColors.set(name, GROUP_PALETTE[groupColors.size % GROUP_PALETTE.length]);
  }
  return groupColors.get(name);
}

// User k keeps the color of group k (A = 1, B = 2) in every chart.
function colorForUser(name) {
  if (name === "Sum rate") return "#e6ebf5";
  if (name === "Minimum user") return "#8b96ad";
  const user = Number(String(name).replace(/^User /, ""));
  return Number.isFinite(user) && user >= 1 ? GROUP_PALETTE[(user - 1) % GROUP_PALETTE.length] : "#8b96ad";
}

function updateModeFieldVisibility() {
  const controls = modeControls.get(els.mode.value) ?? "tone";
  els.toneField.style.display = controls === "tone" ? "flex" : "none";
  els.digitalFields.style.display = controls === "tone" ? "none" : "grid";
  // OFDM has no samples-per-symbol setting.
  document.getElementById("sps").parentElement.style.display = controls === "ofdm" ? "none" : "";
  document.getElementById("gap-field").style.display = controls === "ofdm" ? "" : "none";
}

// Start stays disabled until the form holds the server configuration.
let configLoaded = false;
// Error of the last Start/Stop request; status updates must not erase it.
let requestError = null;

function setStatus(state) {
  els.statusDot.className = `dot ${state}`;
  els.statusText.textContent = state;
  const running = state === "running" || state === "starting" || state === "stopping";
  els.btnStart.disabled = running || !configLoaded;
  els.btnStop.disabled = !running;
  for (const id of [...configFieldIds, "mode", "transmit_enabled"]) {
    document.getElementById(id).disabled = running;
  }
}

function showError(message) {
  if (!message) {
    els.errorBanner.classList.remove("visible");
    els.errorBanner.textContent = "";
    return;
  }
  els.errorBanner.textContent = message;
  els.errorBanner.classList.add("visible");
}

async function loadConfigDefaults() {
  try {
    const res = await fetch("/api/config");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const config = await res.json();
    const rf = config.rf || {};
    const appCfg = config.app || {};

    document.getElementById("center_frequency_hz").value = rf.center_frequency_hz ?? "";
    document.getElementById("sample_rate_hz").value = rf.sample_rate_hz ?? "";
    document.getElementById("rx_gain_db").value = rf.rx_gain_db ?? "";
    document.getElementById("tx_gain_db").value = rf.tx_gain_db ?? "";
    document.getElementById("tone_frequency_hz").value = rf.tone_frequency_hz ?? "";
    document.getElementById("sps").value = rf.sps ?? "";
    document.getElementById("data_bits").value = rf.data_bits ?? "";
    document.getElementById("gap_us").value = rf.gap_us ?? 0;
    document.getElementById("update_period_s").value = appCfg.update_period_s ?? "";
    if (Array.isArray(config.modes) && config.modes.length) {
      modeControls.clear();
      els.mode.replaceChildren(...config.modes.map((mode) => {
        modeControls.set(mode.name, mode.controls);
        return new Option(mode.name, mode.name);
      }));
    }
    els.mode.value = appCfg.mode || "SineWave";
    document.getElementById("transmit_enabled").checked = appCfg.transmit_enabled ?? true;
    updateModeFieldVisibility();
    configLoaded = true;
    requestError = null;
    els.btnStart.disabled = false;
  } catch (err) {
    requestError = `Could not load the configuration (${err.message}). Retrying...`;
    showError(requestError);
    setTimeout(loadConfigDefaults, 2000);
  }
}

function sessionInfo(status) {
  if (!status.session_id) return "No measurement session yet.";
  let text = "Session: " + status.session_id + " · TX " + (status.tx?.state === "running" ? "on" : "off") + " · Metrics saved on server";
  if (Number.isFinite(status.ends_at)) {
    const left = Math.max(0, Math.ceil(status.ends_at - Date.now() / 1000));
    text += " · stops by itself in " + left + " s";
  }
  if (status.notes) text += " · Notes: " + status.notes;
  return text;
}

function collectOverrides() {
  const overrides = { mode: els.mode.value, transmit_enabled: document.getElementById("transmit_enabled").checked };
  for (const id of configFieldIds) {
    const el = document.getElementById(id);
    if (el.value !== "") {
      overrides[id] = Number(el.value);
    }
  }
  const duration = document.getElementById("duration_s").value;
  if (duration !== "") overrides.duration_s = Number(duration);
  const notes = document.getElementById("notes").value.trim();
  if (notes) overrides.notes = notes;
  return overrides;
}

async function startAcquisition() {
  requestError = null;
  showError(null);
  els.btnStart.disabled = true;
  try {
    const res = await fetch("/api/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(collectOverrides()),
    });
    const data = await res.json();
    if (!res.ok) {
      requestError = typeof data.detail === "string" ? data.detail : "Could not start acquisition.";
      showError(requestError);
      els.btnStart.disabled = false;
      return;
    }
    setStatus(data.state);
    renderConnectedRadios(data);
    resetHistory();
  } catch (err) {
    requestError = String(err);
    showError(requestError);
    els.btnStart.disabled = false;
  }
}

async function stopAcquisition() {
  requestError = null;
  els.btnStop.disabled = true;
  try {
    const res = await fetch("/api/stop", { method: "POST" });
    const data = await res.json();
    if (!res.ok) {
      requestError = typeof data.detail === "string" ? data.detail : "Could not stop acquisition.";
      showError(requestError);
      els.btnStop.disabled = false;
      return;
    }
    setStatus(data.state);
  } catch (err) {
    requestError = String(err);
    showError(requestError);
    els.btnStop.disabled = false;
  }
}

function resetHistory() {
  historyStart = null;
  historySession = null;
  lastSampleByGroup.clear();
  chartRanges.clear();
  for (const key of Object.keys(powerHistory)) delete powerHistory[key];
  for (const key of Object.keys(noiseHistory)) delete noiseHistory[key];
  for (const key of Object.keys(userHistory)) delete userHistory[key];
  userWindows.clear();
  constellationFrames.clear();
}

function renderConnectedRadios(status) {
  els.connectedRadios.replaceChildren();
  if (!status.nodes) {
    const radios = status.connected_radios || [];
    els.connectedRadios.textContent = radios.length ? radios.join(", ") : "No radios detected.";
    return;
  }
  const groups = new Map();
  for (const node of Object.values(status.nodes)) {
    const group = node.group || "?";
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group).push(node);
  }
  for (const [group, nodes] of groups) {
    const section = document.createElement("div");
    section.className = "radio-inventory-group";
    const title = document.createElement("strong");
    title.textContent = "Group " + group;
    title.style.color = colorForGroup(group);
    section.append(title);
    for (const node of nodes) {
      const offline = node.state === "offline" || node.age_s === null || node.age_s > 10;
      const radios = node.radios || [];
      if (!radios.length) {
        const row = document.createElement("div");
        row.textContent = offline ? "Node offline" : "Waiting for radio discovery...";
        section.append(row);
      }
      for (const radio of radios) {
        const row = document.createElement("div");
        row.className = "radio-inventory-item";
        const label = document.createElement("span");
        label.textContent = radio.label || "Radio";
        const serial = document.createElement("code");
        serial.textContent = radio.serial || radio.uri || "Serial unavailable";
        row.append(label, serial);
        const detail = offline ? "Node offline" : radio.connected === false
          ? "Not detected" : radio.connected == null ? "Detection unavailable" : "";
        if (detail) {
          const note = document.createElement("span");
          note.textContent = detail;
          row.append(note);
        }
        section.append(row);
      }
    }
    els.connectedRadios.append(section);
  }
  if (!groups.size) els.connectedRadios.textContent = "No receiver groups available.";
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
}

function renderGroups(metrics) {
  if (!metrics || Object.keys(metrics.groups).length === 0) {
    els.groupsGrid.innerHTML = '<div class="empty-state">No data yet.</div>';
    els.overallBanner.textContent = "No data yet.";
    return;
  }

  els.overallBanner.innerHTML = `Strongest group right now: <strong>${escapeHtml(metrics.strongest_group)}</strong>`;

  const cards = [];
  for (const [groupName, group] of Object.entries(metrics.groups)) {
    const rows = group.radios
      .map((radio) => {
        const rowClass = radio.is_strongest ? "strongest" : radio.is_weakest ? "weakest" : "";
        const badge = radio.is_strongest
          ? '<span class="badge strong">strongest</span>'
          : radio.is_weakest
          ? '<span class="badge weak">weakest</span>'
          : "";
        const power = radio.power_db === null ? "—" : radio.power_db.toFixed(2);
        const snr = radio.snr_db === null ? "—" : radio.snr_db.toFixed(2);
        const peak = Math.round(radio.adc_peak);
        const adcPeak = !Number.isFinite(radio.adc_peak) ? "—"
          : peak < 8 ? `${peak} (too low: raise RX gain)`
          : peak > 1900 ? `${peak} (saturating: lower RX gain)` : peak;
        const ber = Number.isFinite(radio.ber) ? radio.ber.toExponential(1) : "—";
        const crc = radio.frame_ok === 1 ? "ok" : radio.frame_ok === 0 ? "fail" : "—";
        const user = Number.isFinite(radio.user) ? ` <span class="badge user" style="background:${colorForUser("User " + radio.user)}">user ${radio.user}</span>` : "";
        return `<tr class="${rowClass}"><td>${escapeHtml(radio.serial || radio.uri)}${badge}${user}</td><td>${power}</td><td>${snr}</td><td>${ber}</td><td>${crc}</td><td>${adcPeak}</td></tr>`;
      })
      .join("");

    const meanPower = group.mean_power_db === null ? "—" : group.mean_power_db.toFixed(2);
    const meanNoise = group.mean_noise_db === null ? "—" : group.mean_noise_db.toFixed(2);

    cards.push(`
      <div class="group-card">
        <h3>Group ${escapeHtml(groupName)}</h3>
        <div class="group-summary">mean power=${meanPower} dB · mean noise=${meanNoise} dB</div>
        <table>
          <thead><tr><th>Radio</th><th>Power (dB)</th><th>Est. SNR (dB)</th><th>BER</th><th>CRC</th><th>ADC peak / 2048</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    `);
  }
  els.groupsGrid.innerHTML = cards.join("");
}

function pushHistory(store, groupName, value, time) {
  if (!store[groupName]) store[groupName] = [];
  store[groupName].push({ t: time, value: Number.isFinite(value) ? value : null });
  if (store[groupName].length > MAX_HISTORY_POINTS) store[groupName].shift();
}

function updateHistories(metrics) {
  if (!metrics) return;
  if (historySession !== metrics.session_id) {
    resetHistory();
    historySession = metrics.session_id;
  }
  let latest = null;
  for (const [groupName, group] of Object.entries(metrics.groups)) {
    const timestamp = group.timestamp ?? metrics.timestamp;
    if (!Number.isFinite(timestamp)) continue;
    const key = String(group.sequence ?? "") + ":" + timestamp;
    if (lastSampleByGroup.get(groupName) === key) continue;
    lastSampleByGroup.set(groupName, key);
    if (historyStart === null) historyStart = timestamp;
    const time = timestamp - historyStart;
    pushHistory(powerHistory, groupName, group.mean_power_db, time);
    pushHistory(noiseHistory, groupName, group.mean_noise_db, time);
    if (pushUserFrames(groupName, group)) latest = Math.max(latest ?? time, time);
    pushConstellations(groupName, group);
  }
  if (latest !== null) {
    const summary = summarizeUsers();
    for (const user of summary.users) pushHistory(userHistory, "User " + user.user, user.throughput / 1e3, latest);
    pushHistory(userHistory, "Sum rate", summary.sumRate / 1e3, latest);
  }
}

// ---- constellation --------------------------------------------------------

function pushConstellations(groupName, group) {
  for (const radio of group.radios || []) {
    const key = groupName + "/" + (radio.serial || radio.uri);
    if (!constellationFrames.has(key)) constellationFrames.set(key, { frames: [] });
    const entry = constellationFrames.get(key);
    Object.assign(entry, {
      group: groupName, radio: radio.serial || radio.uri, user: radio.user,
      evm: radio.evm_pct, snr: radio.snr_db, ok: radio.frame_ok,
    });
    // An undetected frame leaves an empty diagram, not the previous points.
    entry.frames.push(Array.isArray(radio.constellation) ? radio.constellation : []);
    if (entry.frames.length > CONSTELLATION_FRAMES) entry.frames.shift();
  }
}

// Ideal points (unit average power) of the modulation in a mode name.
function idealConstellation(mode) {
  const name = String(mode || "");
  if (name.includes("16QAM")) {
    const levels = [-3, -1, 1, 3].map((v) => v / Math.sqrt(10));
    return levels.flatMap((i) => levels.map((q) => [i, q]));
  }
  if (name.includes("QPSK")) {
    const a = Math.SQRT1_2;
    return [[a, a], [a, -a], [-a, a], [-a, -a]];
  }
  if (name.includes("BPSK")) return [[1, 0], [-1, 0]];
  return [];
}

const CONSTELLATION_RANGE = 1.6;

function drawConstellation(canvas, frames, ideal, color) {
  const ctx = canvas.getContext("2d");
  const size = canvas.width;
  const scale = (size / 2 - 12) / CONSTELLATION_RANGE;
  const px = (v) => size / 2 + Math.max(-CONSTELLATION_RANGE, Math.min(CONSTELLATION_RANGE, v)) * scale;
  const py = (v) => size / 2 - Math.max(-CONSTELLATION_RANGE, Math.min(CONSTELLATION_RANGE, v)) * scale;
  ctx.clearRect(0, 0, size, size);
  ctx.strokeStyle = "rgba(255,255,255,0.12)";
  ctx.lineWidth = 1;
  for (const v of [-1, 0, 1]) {
    ctx.beginPath(); ctx.moveTo(px(v), 8); ctx.lineTo(px(v), size - 8); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(8, py(v)); ctx.lineTo(size - 8, py(v)); ctx.stroke();
  }
  ctx.fillStyle = "#8b96ad";
  ctx.font = "11px sans-serif";
  ctx.textAlign = "right";
  ctx.fillText("I", size - 8, py(0) - 5);
  ctx.textAlign = "left";
  ctx.fillText("Q", px(0) + 5, 16);
  // Older frames fainter, newest on top.
  frames.forEach((points, index) => {
    ctx.globalAlpha = (index + 1) / frames.length * 0.8;
    ctx.fillStyle = color;
    for (const [i, q] of points) {
      ctx.beginPath(); ctx.arc(px(i), py(q), 1.8, 0, 2 * Math.PI); ctx.fill();
    }
  });
  ctx.globalAlpha = 1;
  ctx.strokeStyle = "#e6ebf5";
  ctx.lineWidth = 1.5;
  for (const [i, q] of ideal) {
    ctx.beginPath(); ctx.arc(px(i), py(q), 5, 0, 2 * Math.PI); ctx.stroke();
  }
  if (!frames.some((points) => points.length)) {
    ctx.fillStyle = "#8b96ad";
    ctx.textAlign = "center";
    ctx.fillText("No frame detected", size / 2, size / 2 - 10);
  }
}

const constellationCards = new Map();

function renderConstellations(mode) {
  // Radios of an earlier session disappear; a radio keeps its card once shown.
  for (const [key, view] of constellationCards) {
    if (!constellationFrames.has(key)) { view.card.remove(); constellationCards.delete(key); }
  }
  const entries = [...constellationFrames.entries()].filter(
    ([key, e]) => constellationCards.has(key) || e.frames.some((f) => f.length));
  els.constellationPanel.hidden = entries.length === 0;
  const ideal = idealConstellation(mode);
  for (const [key, entry] of entries) {
    if (!constellationCards.has(key)) {
      const card = document.createElement("div");
      card.className = "constellation-card";
      const title = document.createElement("h3");
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 300;
      const caption = document.createElement("div");
      caption.className = "group-summary";
      card.append(title, canvas, caption);
      els.constellationGrid.append(card);
      constellationCards.set(key, { card, title, canvas, caption });
    }
    const view = constellationCards.get(key);
    const color = Number.isFinite(entry.user) ? colorForUser("User " + entry.user) : colorForGroup(entry.group);
    view.title.textContent = (Number.isFinite(entry.user) ? "User " + entry.user + " · " : "") + "Group " + entry.group;
    view.title.style.color = color;
    const evm = Number.isFinite(entry.evm) ? entry.evm.toFixed(1) + " %" : "—";
    const snr = Number.isFinite(entry.snr) ? entry.snr.toFixed(1) + " dB" : "—";
    const crc = entry.ok === 1 ? " · CRC ok" : entry.ok === 0 ? " · CRC failed" : "";
    view.caption.textContent = `…${String(entry.radio).slice(-8)} · EVM ${evm} · SNR ${snr}${crc}`;
    drawConstellation(view.canvas, entry.frames, ideal, color);
  }
}

// ---- multiple access ------------------------------------------------------

function mean(values) {
  return values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
}

function median(values) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

// Outcome of one frame: "ok", "crc" (decoded, CRC failed), "unidentified"
// (slot found, header not this user) or "missed" (no slot detected).
function frameState(frame) {
  if (frame.frame_ok === 1) return "ok";
  if (frame.header_ok === 0) return "unidentified";
  if (frame.frame_ok === 0) return "crc";
  return "missed";
}

// Store the new frame of every radio that reports a user. Returns true if any.
function pushUserFrames(groupName, group) {
  let added = false;
  for (const radio of group.radios || []) {
    if (!Number.isFinite(radio.user)) continue;
    const key = groupName + "/" + (radio.serial || radio.uri);
    if (!userWindows.has(key)) userWindows.set(key, []);
    const frames = userWindows.get(key);
    frames.push({
      user: radio.user, group: groupName, radio: radio.serial || radio.uri,
      frame_ok: radio.frame_ok, header_ok: radio.header_ok, throughput: radio.throughput_bps,
      snr: radio.snr_db, ber: radio.ber, ber_coded: radio.ber_coded,
    });
    if (frames.length > USER_WINDOW) frames.shift();
    added = true;
  }
  return added;
}

// Per-user statistics over the window. A missing frame counts as lost and
// carries no throughput. Radios of the same user are averaged.
function summarizeUsers() {
  const byUser = new Map();
  for (const frames of userWindows.values()) {
    if (!frames.length) continue;
    const last = frames[frames.length - 1];
    if (!byUser.has(last.user)) byUser.set(last.user, { user: last.user, radios: [], frames: [] });
    const entry = byUser.get(last.user);
    entry.radios.push({
      group: last.group, radio: last.radio, state: frameState(last),
      throughput: mean(frames.map((f) => (Number.isFinite(f.throughput) ? f.throughput : 0))),
    });
    entry.frames.push(...frames);
  }
  const finite = (frames, key) => frames.map((f) => f[key]).filter(Number.isFinite);
  const users = [...byUser.values()].sort((a, b) => a.user - b.user).map((entry) => ({
    user: entry.user,
    radios: entry.radios,
    frames: entry.frames.length,
    passRate: mean(entry.frames.map((f) => (f.frame_ok === 1 ? 1 : 0))),
    slotRate: mean(entry.frames.map((f) => (f.header_ok === 1 ? 1 : 0))),
    throughput: mean(entry.radios.map((r) => r.throughput)),
    snr: median(finite(entry.frames, "snr")),
    ber: mean(finite(entry.frames, "ber")),
    berCoded: mean(finite(entry.frames, "ber_coded")),
    // TDMA slots carry a header with the user number; OFDMA frames have none.
    hasHeader: entry.frames.some((f) => Number.isFinite(f.header_ok)),
  }));
  const rates = users.map((u) => u.throughput);
  return {
    users,
    sumRate: rates.reduce((a, b) => a + b, 0),
    minUser: rates.length ? Math.min(...rates) : null,
    minUserNumber: rates.length ? users[rates.indexOf(Math.min(...rates))].user : null,
  };
}

const STATE_LABELS = { ok: "CRC ok", crc: "CRC failed", unidentified: "slot not identified", missed: "not detected" };

function formatRate(bps) {
  if (!Number.isFinite(bps)) return "—";
  return bps >= 1e6 ? (bps / 1e6).toFixed(2) + " Mb/s" : (bps / 1e3).toFixed(1) + " kb/s";
}

function formatBer(value) {
  if (!Number.isFinite(value)) return "—";
  return value === 0 ? "0" : value.toExponential(1);
}

function renderUsers() {
  const summary = summarizeUsers();
  els.usersPanel.hidden = summary.users.length === 0;
  if (!summary.users.length) return;

  // One slot per user, in superframe order, with the last frame of each radio.
  els.superframe.innerHTML = summary.users.map((u) => {
    const color = colorForUser("User " + u.user);
    const chips = u.radios.map((r) => `<span class="state ${r.state}" title="${escapeHtml(r.group + " · " + r.radio)}">${STATE_LABELS[r.state]}</span>`).join("");
    const label = u.hasHeader ? `Slot ${u.user} · User ${u.user}` : `User ${u.user} · own subcarriers`;
    return `<div class="slot" style="border-color:${color};background:${color}22"><strong style="color:${color}">${label}</strong>${chips}</div>`;
  }).join("");

  els.userKpis.innerHTML = `
    <div class="kpi"><span>Sum rate</span><strong>${formatRate(summary.sumRate)}</strong></div>
    <div class="kpi"><span>Minimum-user throughput</span><strong>${formatRate(summary.minUser)}</strong><em>${summary.users.length > 1 && summary.users.every((u) => u.throughput === summary.minUser) ? "all users equal" : "user " + summary.minUserNumber}</em></div>
    <div class="kpi"><span>Users</span><strong>${summary.users.length}</strong></div>`;

  els.usersGrid.innerHTML = summary.users.map((u) => {
    const color = colorForUser("User " + u.user);
    const pass = Math.round(100 * u.passRate);
    const radios = u.radios.map((r) => "Group " + escapeHtml(r.group) + " · " + escapeHtml(String(r.radio).slice(-8))).join(", ");
    return `
      <div class="user-card" style="border-top-color:${color}">
        <h3 style="color:${color}">User ${u.user}</h3>
        <div class="group-summary">${radios} · last ${u.frames} frames</div>
        <div class="pass-bar"><div style="width:${pass}%;background:${color}"></div></div>
        <dl>
          <dt>CRC pass (1 − BLER)</dt><dd>${pass}%</dd>
          <dt>Throughput</dt><dd>${formatRate(u.throughput)}</dd>
          <dt>Median SNR</dt><dd>${Number.isFinite(u.snr) ? u.snr.toFixed(1) + " dB" : "—"}</dd>
          <dt>BER before FEC</dt><dd>${formatBer(u.ber)}</dd>
          <dt>BER after FEC</dt><dd>${formatBer(u.berCoded)}</dd>
          ${u.hasHeader ? `<dt>Slot identified</dt><dd>${Math.round(100 * u.slotRate)}%</dd>` : ""}
        </dl>
      </div>`;
  }).join("");
}

const DB_CHART = { yLabel: "dB (IQ units)", step: 10, minSpan: 20, zero: false, color: (name) => colorForGroup(name) };

function drawChart(canvas, store, options = DB_CHART) {
  const ctx = canvas.getContext("2d");
  const width = canvas.width, height = canvas.height;
  ctx.clearRect(0, 0, width, height);
  const points = Object.values(store).flat();
  const valid = points.filter(point => Number.isFinite(point.value));
  if (!valid.length) {
    ctx.fillStyle = "#8b96ad";
    ctx.font = "12px sans-serif";
    ctx.fillText("No valid measurements yet", 55, 30);
    return;
  }

  // Keep at least a 20 dB span and expand only during this session.
  // Small fluctuations must not fill the full chart height.
  const { step, minSpan } = options;
  const low = options.zero ? 0 : Math.floor(Math.min(...valid.map(p => p.value)) / step) * step;
  const high = Math.ceil(Math.max(...valid.map(p => p.value)) / step) * step;
  const previous = chartRanges.get(canvas.id);
  let minVal = previous ? Math.min(previous.min, low) : low;
  let maxVal = previous ? Math.max(previous.max, high) : Math.max(high, low + minSpan);
  if (maxVal - minVal < minSpan) maxVal = minVal + minSpan;
  chartRanges.set(canvas.id, { min: minVal, max: maxVal });
  const minT = Math.min(...points.map(p => p.t));
  const maxT = Math.max(minT + 1, ...points.map(p => p.t));
  const left = 55, right = 15, top = 15, bottom = 38;
  const xScale = t => left + (t - minT) / (maxT - minT) * (width - left - right);
  const yScale = v => height - bottom - (v - minVal) / (maxVal - minVal) * (height - top - bottom);
  ctx.font = "11px sans-serif";
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const value = minVal + i * (maxVal - minVal) / 4;
    const y = yScale(value);
    ctx.strokeStyle = "rgba(255,255,255,0.08)";
    ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(width - right, y); ctx.stroke();
    ctx.fillStyle = "#8b96ad";
    ctx.textAlign = "right";
    ctx.fillText(value.toFixed(step >= 100 ? 0 : 1), left - 7, y + 4);
    const time = minT + i * (maxT - minT) / 4;
    ctx.textAlign = "center";
    ctx.fillText(time.toFixed(1), xScale(time), height - bottom + 16);
  }
  ctx.textAlign = "left";
  ctx.fillText(options.yLabel, left, 11);
  ctx.textAlign = "center";
  ctx.fillText("Elapsed time (s)", (left + width - right) / 2, height - 5);
  for (const [name, values] of Object.entries(store)) {
    ctx.strokeStyle = options.color(name);
    ctx.fillStyle = options.color(name);
    ctx.lineWidth = 2;
    ctx.beginPath();
    let penDown = false;
    for (const point of values) {
      if (!Number.isFinite(point.value)) { penDown = false; continue; }
      const x = xScale(point.t), y = yScale(point.value);
      if (penDown) ctx.lineTo(x, y); else ctx.moveTo(x, y);
      penDown = true;
    }
    ctx.stroke();
    for (const point of values) {
      if (!Number.isFinite(point.value)) continue;
      ctx.beginPath(); ctx.arc(xScale(point.t), yScale(point.value), 2, 0, 2 * Math.PI); ctx.fill();
    }
  }
}

const USERS_CHART = { yLabel: "kb/s", step: 100, minSpan: 100, zero: true, color: (name) => colorForUser(name) };

function renderLegend(container, store, color = colorForGroup) {
  const names = Object.keys(store);
  container.innerHTML = names
    .map(
      (name) =>
        `<span class="legend-item"><span class="legend-swatch" style="background:${color(name)}"></span>${escapeHtml(name)}</span>`
    )
    .join("");
}

function connectWebSocket() {
  const protocol = window.location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${protocol}://${window.location.host}/ws/metrics`);

  ws.onmessage = (event) => {
    const payload = JSON.parse(event.data);
    const status = payload.status;
    const metrics = payload.metrics;

    setStatus(status.state);
    showError(requestError || status.error);
    renderConnectedRadios(status);
    renderGroups(metrics);
    document.getElementById("session-info").textContent = sessionInfo(status);

    if (status.state === "running") {
      updateHistories(metrics);
      drawChart(els.chartPower, powerHistory);
      drawChart(els.chartNoise, noiseHistory);
      renderLegend(els.legendPower, powerHistory);
      renderLegend(els.legendNoise, noiseHistory);
      renderUsers();
      renderConstellations(status.mode || els.mode.value);
      if (!els.usersPanel.hidden) {
        drawChart(els.chartUsers, userHistory, USERS_CHART);
        renderLegend(els.legendUsers, userHistory, colorForUser);
      }
    }
  };

  ws.onclose = () => {
    els.statusDot.className = "dot error";
    els.statusText.textContent = "server unreachable";
    els.btnStart.disabled = true;
    setTimeout(connectWebSocket, 1500);
  };

  ws.onerror = () => {
    ws.close();
  };
}

els.mode.addEventListener("change", updateModeFieldVisibility);
els.btnStart.addEventListener("click", startAcquisition);
els.btnStop.addEventListener("click", stopAcquisition);

loadConfigDefaults();
connectWebSocket();

// Keep the "connected" state consistent on first load in case the
// service was already running before this tab was opened.
fetch("/api/status")
  .then((res) => res.json())
  .then((status) => {
    setStatus(status.state);
    renderConnectedRadios(status);
    if (status.state === "running") {
      els.btnStart.disabled = true;
      els.btnStop.disabled = false;
    }
  })
  .catch(() => {});
