"use strict";
const $ = id => document.getElementById(id);
const stateLabel = {SAFE: "Safe", AT_RISK: "At risk", LIKELY_MISS: "Likely to miss"};
const stateColor = {SAFE: "var(--green)", AT_RISK: "var(--amber)", LIKELY_MISS: "var(--red)"};
let riskThresholds = {amber: 0.55, red: 0.60, hyst: 0.10};
let apiBase = "", activeTripId = null, rows = [], index = 0, timer = null;

const toMinutes = value => {
  const [hours, minutes] = value.split(":").map(Number);
  return hours * 60 + minutes;
};
const clock = value => `${String(Math.floor(value / 60) % 24).padStart(2, "0")}:${String(value % 60).padStart(2, "0")}`;
function syncThresholds(thresholds) {
  if (!thresholds || typeof thresholds !== "object") return;
  const amber = Number(thresholds.amber), red = Number(thresholds.red), hyst = Number(thresholds.hyst ?? 0.10);
  if (Number.isFinite(amber) && Number.isFinite(red) && amber > 0 && red >= amber && red <= 1) {
    riskThresholds = {amber, red, hyst: Number.isFinite(hyst) ? hyst : 0.10};
    const guide = $("riskGuide");
    if (guide) {
      guide.textContent = `Risk guide: amber above ${Math.round(amber * 100)}% · red above ${Math.round(red * 100)}% (synthetic-only prototype thresholds; synced with backend).`;
    }
  }
}
function setMessage(id, message, kind = "muted") {
  const el = $(id); el.textContent = message; el.className = kind;
}
async function whileBusy(button, busyLabel, action, disabledAfter = false) {
  const originalLabel = button.textContent;
  button.disabled = true;
  button.textContent = busyLabel;
  try { return await action(); }
  finally {
    button.textContent = originalLabel;
    button.disabled = typeof disabledAfter === "function" ? disabledAfter() : disabledAfter;
  }
}
function setMode(connected) {
  $("apiDot").classList.toggle("online", connected);
  $("modeLabel").textContent = connected ? "Live" : "Demo";
  $("createTrip").disabled = !connected;
  setMessage("connectNote", connected
    ? "API URL configured for this browser session. Trip creation and manual observations are enabled."
    : "Without an API URL, the dashboard runs the bundled simulated replay. Enter the deployed API URL to create trips and submit observations.");
}
async function apiRequest(path, options = {}) {
  const response = await fetch(apiBase + path, {
    ...options,
    headers: {"Content-Type": "application/json", ...(options.headers || {})}
  });
  let payload;
  try { payload = await response.json(); }
  catch { throw new Error(`Server returned an unreadable response (${response.status}).`); }
  if (!response.ok) throw new Error(payload.error || `Request failed (${response.status}).`);
  return payload;
}

$("connect").addEventListener("click", async () => {
  await whileBusy($("connect"), "Checking API…", async () => {
    const raw = $("apiUrl").value.trim().replace(/\/+$/, "");
    if (!raw) { apiBase = ""; setMode(false); await loadReplay(); return; }
    try {
      const parsed = new URL(raw);
      const isLocal = parsed.hostname === "localhost" || parsed.hostname === "127.0.0.1";
      if (parsed.protocol !== "https:" && !isLocal) {
        throw new Error("Use an HTTPS API URL (or localhost / 127.0.0.1 for local testing).");
      }
      apiBase = raw;
      const loaded = await loadReplay();
      if (!loaded) throw new Error("The API URL did not return a valid Fog Mode replay. Check the URL, deployment and CORS settings.");
      setMode(true);
      setMessage("tripMessage", "API configured. Complete the form to create a trip.");
    } catch (error) {
      apiBase = ""; setMode(false); setMessage("connectNote", error.message, "error");
      await loadReplay();
    }
  });
});

$("tripForm").addEventListener("submit", async event => {
  event.preventDefault();
  if (!apiBase) { setMessage("tripMessage", "Connect your deployed AWS API first.", "error"); return; }
  const arr1 = toMinutes($("arr1").value), dep2 = toMinutes($("dep2").value);
  if (dep2 <= arr1) { setMessage("tripMessage", "This prototype currently supports connections within the same service day. Departure must be later than arrival.", "error"); return; }
  const payload = {
    origin: $("origin").value.trim(), transfer: $("transfer").value.trim(), dest: $("dest").value.trim(),
    arr1, dep2, arr_pf: Number($("arrPf").value), dep_pf: Number($("depPf").value), mobility: $("mobility").value
  };
  await whileBusy($("createTrip"), "Creating trip…", async () => {
    try {
      const result = await apiRequest("/trip", {method: "POST", body: JSON.stringify(payload)});
      activeTripId = result.trip_id;
      $("tripId").textContent = `Trip ID: ${activeTripId}`;
      $("observationPanel").classList.remove("hidden");
      $("liveResult").classList.add("hidden");
      setMessage("tripMessage", "Trip created. Submit a train observation below to calculate its connection risk.", "success");
      $("observationPanel").scrollIntoView({behavior: "smooth", block: "start"});
    } catch (error) { setMessage("tripMessage", error.message, "error"); }
  }, () => !apiBase);
});

function renderBackups(container, backups, note = null, state = null) {
  container.replaceChildren();
  if (note) { container.textContent = note; return; }
  if (state === "SAFE") {
    container.textContent = "No alternative needed while risk is Safe.";
    return;
  }
  if (!Array.isArray(backups) || backups.length === 0) {
    container.textContent = "No alternative services are available in the illustrative timetable.";
    return;
  }
  const list = document.createElement("ul"); list.className = "backup-list";
  for (const backup of backups) {
    const item = document.createElement("li");
    const title = document.createElement("strong"); title.textContent = String(backup.train ?? "Alternative train");
    const detail = document.createElement("div"); detail.className = "muted";
    detail.textContent = `Departs ${clock(Number(backup.dep))} · platform ${backup.pf} · arrives ${clock(Number(backup.arr))} · ${Math.round(Number(backup.p_make) * 100)}% estimated chance to make it`;
    item.append(title, detail); list.append(item);
  }
  container.append(list);
}
function formatExplanation(result) {
  const parts = [];
  if (Number.isFinite(Number(result.slack_p50))) {
    parts.push(`Median slack: ${Number(result.slack_p50).toFixed(1)} min`);
  }
  const c = result.components;
  if (c && typeof c === "object") {
    parts.push(`assumed drift +${Number(c.drift_min ?? 0).toFixed(1)} min`);
    parts.push(`delay SD ${Number(c.delay_sd_min ?? 0).toFixed(1)} min`);
    parts.push(`fog multiplier ${Number(c.fog_factor ?? 1).toFixed(2)}×`);
    parts.push(`effective transfer ${Number(c.tx_median_eff_min ?? 0).toFixed(1)} min`);
    if (Number.isFinite(Number(c.stall_prob)) && Number(c.stall_prob) > 0) {
      parts.push(`fog-stall shock ${Math.round(Number(c.stall_prob) * 100)}%`);
    }
    if (Number.isFinite(Number(c.corr_shock_sd_min))) {
      parts.push(`corridor shock SD ${Number(c.corr_shock_sd_min).toFixed(1)} min`);
    }
    if (c.d2_prior_source === "empirical_quantiles") {
      parts.push(`connecting-train departure prior: median ${Number(c.d2_prior_median_min).toFixed(1)} min, P90 ${Number(c.d2_prior_p90_min).toFixed(1)} min`);
    }
  }
  const sens = result.sensitivity_p_miss;
  if (Array.isArray(sens) && sens.length === 2 && sens.every(v => Number.isFinite(Number(v)))) {
    parts.push(`drift sensitivity (0.5×–1.5×): ${Math.round(sens[0] * 100)}–${Math.round(sens[1] * 100)}%`);
  }
  return parts.join(" · ");
}
function showLiveResult(result) {
  const probability = Number(result.p_miss);
  if (!Number.isFinite(probability) || probability < 0 || probability > 1) {
    throw new Error("The API returned an invalid miss probability.");
  }
  syncThresholds(result.thresholds);
  $("liveResult").classList.remove("hidden");
  const state = stateLabel[result.state] || "Unknown";
  $("liveState").textContent = state;
  $("liveProbability").textContent = `${Math.round(probability * 100)}%`;
  const ci = Array.isArray(result.p_miss_ci95) && result.p_miss_ci95.length === 2
    && result.p_miss_ci95.every(value => Number.isFinite(Number(value)))
    ? result.p_miss_ci95.map(Number) : null;
  $("liveCI").textContent = ci
    ? `95% sampling interval: ${Math.round(ci[0] * 100)}–${Math.round(ci[1] * 100)}%`
    : "Monte Carlo interval unavailable";
  $("liveStale").textContent = `${Number(result.stale_min ?? 0).toFixed(1)} min`;
  const health = Number(result.health);
  $("liveHealth").textContent = Number.isFinite(health)
    ? `${Math.round(Math.max(0, Math.min(1, health)) * 100)}%`
    : "Unavailable";
  $("liveState").style.color = stateColor[result.state] || "var(--text)";
  $("liveExplain").textContent = formatExplanation(result) || "Detailed model components unavailable.";
  renderBackups($("liveBackups"), result.backups, result.backup_note, result.state);
}
async function refreshTrip() {
  if (!apiBase || !activeTripId) return;
  await whileBusy($("refreshTrip"), "Refreshing…", async () => {
    try {
      const result = await apiRequest(`/trip/${encodeURIComponent(activeTripId)}`);
      showLiveResult(result);
      setMessage("pingMessage", "Risk refreshed from the latest stored observation.", "success");
    } catch (error) { setMessage("pingMessage", error.message, "error"); }
  });
}
$("refreshTrip").addEventListener("click", refreshTrip);
$("pingForm").addEventListener("submit", async event => {
  event.preventDefault();
  if (!apiBase || !activeTripId) return;
  const payload = {trip_id: activeTripId, delay: Number($("delay").value), source: "manual"};
  if ($("visibility").value !== "") payload.vis = Number($("visibility").value);
  if ($("currentPf").value !== "") payload.pf = Number($("currentPf").value);
  if ($("observedAt").value !== "") {
    const observedAtMs = new Date($("observedAt").value).getTime();
    if (!Number.isFinite(observedAtMs)) {
      setMessage("pingMessage", "Enter a valid observation date and time.", "error");
      return;
    }
    payload.observed_at_ms = observedAtMs;
  }
  await whileBusy($("submitObservation"), "Evaluating…", async () => {
    try {
      const result = await apiRequest("/ping", {method: "POST", body: JSON.stringify(payload)});
      showLiveResult(result);
      setMessage("pingMessage", "Observation saved and risk evaluated.", "success");
    } catch (error) { setMessage("pingMessage", error.message, "error"); }
  });
});

function pause() { clearInterval(timer); timer = null; $("play").textContent = "Play"; }
function lamp(color) { const node = document.createElement("span"); node.className = "lamp"; node.style.background = color; node.style.color = color; return node; }
function draw() {
  const row = rows[index]; if (!row) return;
  syncThresholds(row.thresholds);
  $("seek").value = index; $("clock").textContent = clock(Number(row.t));
  const missed = row.naive === "MISSED";
  $("naive").replaceChildren(lamp(missed ? stateColor.LIKELY_MISS : stateColor.SAFE), document.createTextNode(missed ? "Connection missed" : "Not yet flagged"));
  $("naiveNote").textContent = `Last reported delay: ${Math.round(Number(row.delay))} min`;
  const state = stateLabel[row.state] || "Unknown";
  $("fog").replaceChildren(lamp(stateColor[row.state] || "var(--muted)"), document.createTextNode(`${state} (${Math.round(Number(row.p_miss) * 100)}%)`));
  const ci = Array.isArray(row.p_miss_ci95) && row.p_miss_ci95.length === 2
    && row.p_miss_ci95.every(v => Number.isFinite(Number(v)))
    ? row.p_miss_ci95.map(Number) : null;
  const interval = ci
    ? `95% MC interval ${Math.round(ci[0] * 100)}–${Math.round(ci[1] * 100)}% (sampling error only). `
    : "";
  const sens = Array.isArray(row.sensitivity_p_miss) && row.sensitivity_p_miss.length === 2
    ? `Drift 0.5×–1.5×: ${Math.round(row.sensitivity_p_miss[0] * 100)}–${Math.round(row.sensitivity_p_miss[1] * 100)}%. `
    : "";
  $("fogNote").textContent = interval + sens + (row.state === "SAFE"
    ? "Estimated transfer slack remains adequate."
    : row.alert ? "The simulated risk state escalated." : "Risk remains elevated; monitor alternatives.");
  const mode = apiBase ? "AWS-backed simulated replay" : "Bundled simulated replay";
  $("sourceNote").textContent = row.health < 1
    ? `${mode}: feed health degraded; latest observation is ${row.stale} min old.`
    : row.stale >= 5 ? `${mode}: train silent for ${row.stale} min. Visibility ${row.vis ?? "unknown"} km.` : `${mode}: latest simulated observation received.`;
  renderBackups($("backups"), row.backups, null, row.state);
  const W = 600, H = 170, padL = 38, padR = 12, padT = 16, padB = 18;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const count = Math.max(1, rows.length - 1);
  const x = k => padL + (k / count) * plotW;
  const y = p => padT + plotH - Math.max(0, Math.min(1, Number(p))) * plotH;
  const lineCol = stateColor[row.state] || "#57d6a6";
  const fillCol = row.state === "LIKELY_MISS" ? "#ff6b6b" : row.state === "AT_RISK" ? "#f4c95d" : "#46d160";
  let svg = `<defs><linearGradient id="mcArea" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${fillCol}" stop-opacity="0.38"/><stop offset="100%" stop-color="${fillCol}" stop-opacity="0.03"/></linearGradient></defs>`;
  // Subtle pixel grid
  svg += [0, 0.25, 0.5, 0.75, 1].map(p => `<line x1="${padL}" x2="${W - padR}" y1="${y(p).toFixed(1)}" y2="${y(p).toFixed(1)}" stroke="#2c3a47" stroke-width="1"/>`).join("");
  // Shaded GPS blackout zone + label
  let blackoutStart = null;
  svg += rows.map((point, k) => {
    const isDark = Number(point.stale) >= 5;
    if (isDark && blackoutStart === null) blackoutStart = k;
    return isDark ? `<rect x="${x(k).toFixed(1)}" y="${padT}" width="${(plotW / count + 0.8).toFixed(1)}" height="${plotH}" fill="#8e5ea228"/>` : "";
  }).join("");
  if (blackoutStart !== null) {
    svg += `<text x="${Math.min(W - 68, x(blackoutStart) + 4).toFixed(1)}" y="${padT + 11}" fill="#d6b4e8" font-family="Monocraft, monospace" font-size="8" font-weight="700">NO GPS</text>`;
  }
  // Threshold rails
  svg += [[riskThresholds.amber, "#f4c95d", "AMBER"], [riskThresholds.red, "#ff6b6b", "RED"]].map(([p, color, lbl]) =>
    `<line x1="${padL}" x2="${W - padR}" y1="${y(p).toFixed(1)}" y2="${y(p).toFixed(1)}" stroke="${color}" stroke-width="1.5" stroke-dasharray="6 4" opacity="0.85"/>` +
    `<text x="${W - padR - 2}" y="${(y(p) - 3).toFixed(1)}" text-anchor="end" fill="${color}" font-family="Monocraft, monospace" font-size="8" opacity="0.9">${lbl} ${Math.round(p * 100)}%</text>`
  ).join("");
  // Stepped Minecraft-style line + gradient fill
  const pts = rows.slice(0, index + 1);
  let stepPath = "";
  pts.forEach((pt, k) => {
    const px = x(k).toFixed(1), py = y(pt.p_miss).toFixed(1);
    if (k === 0) stepPath = `M${px},${py}`;
    else { stepPath += ` L${px},${y(pts[k - 1].p_miss).toFixed(1)} L${px},${py}`; }
  });
  if (pts.length > 0) {
    const lastX = x(index).toFixed(1), baseY = y(0).toFixed(1), firstX = x(0).toFixed(1);
    svg += `<path d="${stepPath} L${lastX},${baseY} L${firstX},${baseY} Z" fill="url(#mcArea)"/>`;
    svg += `<path d="${stepPath}" fill="none" stroke="${lineCol}" stroke-width="2.5" shape-rendering="crispEdges"/>`;
  }
  // Axis labels
  svg += [0, 0.5, 1].map(p => `<text x="${padL - 5}" y="${(y(p) + 3).toFixed(1)}" text-anchor="end" fill="#9bb0c1" font-family="Monocraft, monospace" font-size="9">${Math.round(p * 100)}%</text>`).join("");
  svg += `<text x="${padL}" y="${H - 4}" fill="#7f95a8" font-family="Monocraft, monospace" font-size="8">${clock(Number(rows[0].t))}</text>`;
  svg += `<text x="${W - padR}" y="${H - 4}" text-anchor="end" fill="#7f95a8" font-family="Monocraft, monospace" font-size="8">${clock(Number(rows[rows.length - 1].t))}</text>`;
  // Glowing square pixel cursor marker + floating % pill
  const cx = x(index), cy = y(row.p_miss);
  const pillX = cx > W - 92 ? cx - 46 : cx + 8;
  const pillY = Math.max(padT + 2, cy - 11);
  svg += `<line x1="${cx.toFixed(1)}" x2="${cx.toFixed(1)}" y1="${padT}" y2="${y(0).toFixed(1)}" stroke="#ffffff33" stroke-width="1" stroke-dasharray="3 3"/>`;
  svg += `<rect x="${(cx - 5).toFixed(1)}" y="${(cy - 5).toFixed(1)}" width="10" height="10" fill="${lineCol}" stroke="#000" stroke-width="2"/>`;
  svg += `<rect x="${pillX.toFixed(1)}" y="${pillY.toFixed(1)}" width="38" height="15" fill="#10161d" stroke="${lineCol}" stroke-width="1.5"/>`;
  svg += `<text x="${(pillX + 19).toFixed(1)}" y="${(pillY + 11).toFixed(1)}" text-anchor="middle" fill="#fff" font-family="Monocraft, monospace" font-size="9" font-weight="700">${Math.round(Number(row.p_miss) * 100)}%</text>`;
  $("chart").innerHTML = svg;
}
async function loadReplay() {
  pause(); const chaos = $("chaos").checked;
  $("replayError").textContent = "";
  try {
    const response = apiBase
      ? await apiRequest("/replay", {method: "POST", body: JSON.stringify(chaos ? {chaos_from: 300} : {})})
      : await fetch(chaos ? "sample_replay_chaos.json" : "sample_replay.json");
    if (apiBase) {
      syncThresholds(response.thresholds);
      rows = response.rows;
    } else {
      if (!response.ok) throw new Error(`Replay file request failed (${response.status}).`);
      const data = await response.json();
      syncThresholds(data.thresholds);
      rows = data.rows;
    }
    if (!Array.isArray(rows) || rows.length === 0) throw new Error("The replay did not contain any rows.");
    index = 0; $("seek").max = rows.length - 1; draw();
    return true;
  } catch (error) {
    rows = []; $("seek").max = 0; $("clock").textContent = "--:--";
    $("naive").textContent = "Unavailable"; $("fog").textContent = "Unavailable";
    $("backups").textContent = "No recommendations available."; $("chart").replaceChildren();
    $("replayError").textContent = error.message;
    return false;
  }
}
$("play").addEventListener("click", () => {
  if (timer) { pause(); return; }
  if (!rows.length) return;
  if (index >= rows.length - 1) index = 0;
  $("play").textContent = "Pause";
  timer = setInterval(() => {
    if (index >= rows.length - 1) { pause(); return; }
    index++; draw();
  }, 180);
});
$("seek").addEventListener("input", event => { index = Number(event.target.value); draw(); });
$("chaos").addEventListener("change", loadReplay);
// Auto-connect to configured backend API (change DEFAULT_API_URL in app.js or set window.FOG_MODE_API_URL).
const DEFAULT_API_URL = String(
  (typeof window !== "undefined" && window.FOG_MODE_API_URL) ||
  "https://dx74w4yfsa.execute-api.ap-southeast-2.amazonaws.com"
).trim().replace(/\/+$/, "");

async function autoConnect() {
  const configured = ($("apiUrl") && $("apiUrl").value.trim().replace(/\/+$/, "")) || DEFAULT_API_URL;
  if (!configured) {
    setMode(false);
    await loadReplay();
    return;
  }
  apiBase = configured;
  const loaded = await loadReplay();
  if (loaded) {
    setMode(true);
    setMessage("tripMessage", "");
  } else {
    apiBase = "";
    setMode(false);
    await loadReplay();
  }
}
autoConnect();
