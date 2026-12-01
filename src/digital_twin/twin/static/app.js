"use strict";

const MAX_POINTS = 300;
const SPEED_PRESETS = [1, 2, 5, 10, 15, 20];
const HEALTH_LABELS = {
  pending: "not enough data",
  normal: "normal",
  elevated: "warning",
  anomalous: "serious",
  gps_unreliable: "GPS unreliable",
};
const ENVIRONMENT = {
  "env/temperature": { id: "e-temperature", unit: "°C", decimals: 1, scale: 1 },
  "env/humidity": { id: "e-humidity", unit: "%", decimals: 0, scale: 1 },
  "env/pressure": { id: "e-pressure", unit: "hPa", decimals: 0, scale: 0.01 },
};

const $ = (id) => document.getElementById(id);

// "Straight", "Gentle curve, R 6.2 km"; the dash means not known
function bendText(segment) {
  if (!segment?.bend) return "-";
  const name = segment.bend[0].toUpperCase() + segment.bend.slice(1);
  if (segment.radius_m === null) return name;
  const radius = segment.radius_m < 1000
    ? `${segment.radius_m} m`
    : `${(segment.radius_m / 1000).toFixed(1)} km`;
  return `${name}, R ${radius}`;
}
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const hms = (t) => new Date(t * 1000).toISOString().slice(11, 19);
const escapeHtml = (text) =>
  String(text).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

// ---- map ----------------------------------------------------------------------------------
const map = L.map("map").setView([40.9, -1.5], 7);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 18,
  attribution: "&copy; OpenStreetMap contributors",
}).addTo(map);

// bridges and tunnels are drawn as a wide band underneath the health colour of the track
map.createPane("structures").style.zIndex = 390;

// they are fixed, so all of them are drawn at once; thinner when zoomed out
const structureWidth = () => Math.min(17, Math.max(5, (map.getZoom() - 7) * 3));
const structureLines = [];
// hundreds of lines: drawn on one canvas, which stays smooth while zooming
const structureRenderer = L.canvas({ pane: "structures", padding: 0.5 });

async function drawStructures() {
  const response = await fetch("/api/structures").catch(() => null);
  if (!response?.ok) return;
  for (const structure of await response.json()) {
    const line = L.polyline(structure.path, {
      renderer: structureRenderer, color: css(`--${structure.kind}`), weight: structureWidth(),
    }).bindTooltip(structure.kind === "tunnel" ? "Tunnel" : "Bridge").addTo(map);
    structureLines.push(line);
  }
}
map.on("zoomend", () => {
  for (const line of structureLines) line.setStyle({ weight: structureWidth() });
});
drawStructures();

const segments = {};
const segmentLayers = {};
const alarms = {};
const alarmMarkers = {};
const trainMarker = L.circleMarker([0, 0], {
  radius: 9, color: "#14213d", weight: 3, fillColor: "#ffd166", fillOpacity: 1,
});
let trainOnMap = false;
let zooming = false;
let trainPosition = null;

// Moves the dot, and the map with it when following. Not during a zoom: Leaflet is then still
// scaling the old picture, so anything moved now would jump.
function placeTrain() {
  if (zooming || !trainPosition) return;
  trainMarker.setLatLng(trainPosition);
  if ($("follow").checked) map.panTo(trainPosition, { animate: false });
}

// while following, zoom around the train (the centre), not around the mouse pointer
function applyZoomAnchor() {
  const anchor = $("follow").checked ? "center" : true;
  Object.assign(map.options, {
    scrollWheelZoom: anchor, doubleClickZoom: anchor, touchZoom: anchor,
  });
}

map.on("zoomstart", () => { zooming = true; });
map.on("zoomend", () => {
  zooming = false;
  placeTrain();
});

function applySegment(segment) {
  segments[segment.id] = segment;
  const unreliable = segment.state === "gps_unreliable";
  const style = {
    color: css(`--${segment.state}`),
    weight: 7,
    opacity: 0.95,
    dashArray: unreliable ? "3 11" : null,
  };
  let layer = segmentLayers[segment.id];
  if (!layer) {
    layer = segmentLayers[segment.id] = L.polyline(segment.path, style).addTo(map);
    layer.bindTooltip(() => describeSegment(segments[segment.id]));
    layer.on("click", () => showDetails("section", segment.id));
  } else {
    layer.setLatLngs(segment.path);
    layer.setStyle(style);
  }
}

function describeSegment(segment) {
  let warning = "";
  if (segment.state === "gps_unreliable") {
    warning = `<br><b>Positions imply ${segment.gps_speed_kmh} km/h: location not trustworthy</b>`;
  } else if (segment.location_uncertain) {
    warning = "<br><b>Next to unreliable GPS: location of the vibration uncertain</b>";
  }
  return `Section ${segment.id}: ${HEALTH_LABELS[segment.state]}${warning}<br>` +
    `track bend: ${bendText(segment)}<br>` +
    `windows scored ${segment.n_scored} of ${segment.n}, unusual ${segment.n_anom}<br>` +
    (segment.n_disturbed ? `sensor disturbed: ${segment.n_disturbed} s not judged<br>` : "") +
    `RMS mean ${segment.rms_mean} / max ${segment.rms_max} mg<br>` +
    `average speed ${segment.speed_kmh} km/h<br><i>click for details</i>`;
}

function uncertainAt(segmentId) {
  const segment = segments[segmentId];
  return Boolean(segment &&
    (segment.state === "gps_unreliable" || segment.location_uncertain));
}

// ---- alarms ---------------------------------------------------------------------------------
function describeAlarm(alarm) {
  return `<b>${alarm.severity === "serious" ? "Serious: sustained" : "Unusual"} vibration</b><br>` +
    `${alarm.clock} UTC, section ${alarm.seg}<br>` +
    `RMS ${alarm.rms} mg at ${alarm.speed_kmh} km/h<br>` +
    `why: ${alarm.reason}, ${alarm.axis} axis` +
    (alarm.near.length ? `<br>on the map: ${alarm.near.join(", ")}` : "") +
    (alarm.drifting ? "<br>raised during drift: model less reliable" : "") +
    (uncertainAt(alarm.seg) ? "<br><b>GPS unreliable here: location uncertain</b>" : "");
}

function applyAlarm(alarm) {
  alarms[alarm.id] = alarm;
  const color = css(alarm.severity === "serious" ? "--anomalous" : "--elevated");
  let marker = alarmMarkers[alarm.id];
  if (!marker) {
    marker = alarmMarkers[alarm.id] = L.circleMarker([alarm.lat, alarm.lon], {
      radius: 14, weight: 3, fillOpacity: 0.12,
    }).addTo(map);
    marker.bindTooltip(() => describeAlarm(alarms[alarm.id]));
    marker.on("click", () => showDetails("alert", alarm.id));
  }
  marker.setStyle({ color, fillColor: color });
  renderAlarms();
}

function renderAlarms() {
  const newestFirst = Object.values(alarms).sort((a, b) => b.id - a.id);
  $("alarm-count").textContent = newestFirst.length;
  $("alarm-count").classList.toggle("active", newestFirst.length > 0);
  $("no-alarms").hidden = newestFirst.length > 0;
  $("alarms").replaceChildren(...newestFirst.map((alarm) => {
    const item = document.createElement("li");
    item.className = alarm.severity;
    item.innerHTML =
      `<div><b>${alarm.severity === "serious" ? "Serious vibration" : "Unusual vibration"}` +
      ` · section ${alarm.seg}</b>` +
      `<span>${alarm.reason}, ${alarm.axis} axis</span>` +
      `<span>${alarm.clock} UTC · RMS ${alarm.rms} mg · ${alarm.speed_kmh} km/h` +
      `${uncertainAt(alarm.seg) ? " · location uncertain" : ""}</span>` +
      `${alarm.drifting ? "<em>model less reliable</em>" : ""}</div>`;
    item.addEventListener("click", () => {
      $("follow").checked = false;
      map.setView([alarm.lat, alarm.lon], 14);
      showDetails("alert", alarm.id);
    });
    return item;
  }));
}

// ---- sensor disturbed ----------------------------------------------------------------------
const disturbances = {};

function applyDisturbance(disturbance) {
  disturbances[disturbance.id] = disturbance;
  const list = Object.values(disturbances)
    .map((d) => `${d.from}–${d.to} (section ${d.seg})`)
    .join(", ");
  $("disturbances").textContent = `Sensor moved ${list}: not judged.`;
}

// ---- gauges -------------------------------------------------------------------------------------
const SVG = "http://www.w3.org/2000/svg";

function makeGauge(id, max, step, unit, bands = []) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 200 170");
  const add = (tag, attributes, text) => {
    const node = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
    if (text !== undefined) node.textContent = text;
    svg.append(node);
    return node;
  };
  // 270 degree dial: from bottom left (-135) clockwise to bottom right (+135)
  const angle = (value) => -135 + 270 * Math.min(Math.max(value / max, 0), 1);
  const at = (degrees, radius) => {
    const radians = (degrees * Math.PI) / 180;
    return [100 + radius * Math.sin(radians), 88 - radius * Math.cos(radians)];
  };
  const arc = (from, to, className) => {
    const [x0, y0] = at(from, 62);
    const [x1, y1] = at(to, 62);
    const large = to - from > 180 ? 1 : 0;
    add("path", { class: className, d: `M ${x0} ${y0} A 62 62 0 ${large} 1 ${x1} ${y1}` });
  };
  arc(-135, 135, "arc");
  for (const band of bands) arc(angle(band.from), angle(band.to), `band ${band.level}`);
  for (let value = 0; value <= max; value += step) {
    const [x, y] = at(angle(value), 76);
    add("text", { class: "tick", x, y }, value);
  }
  const needle = add("line", { class: "needle", x1: 100, y1: 88, x2: 100, y2: 36 });
  needle.style.transformOrigin = "100px 88px";
  add("circle", { class: "hub", cx: 100, cy: 88, r: 3 });
  add("rect", { class: "value-box", x: 68, y: 128, width: 64, height: 24, rx: 3 });
  const label = add("text", { class: "value", x: 100, y: 146 }, "-");
  add("text", { class: "unit", x: 100, y: 164 }, unit);
  $(id).append(svg);
  return (value) => {
    needle.style.transform = `rotate(${angle(value ?? 0)}deg)`;
    label.textContent = value === null ? "-" : value.toFixed(0);
  };
}

const speedGauge = makeGauge("g-speed", 350, 50, "km/h");
// The dial is orange above 99 % of the training period and red above anything seen in it.
const VIBRATION_MAX = 200;
const VIBRATION_UNIT = "RMS, mg (last second)";
let vibrationGauge = makeGauge("g-vibration", VIBRATION_MAX, 40, VIBRATION_UNIT);
let bandsDrawn = false;
speedGauge(null);
vibrationGauge(null);

function drawVibrationBands(ml) {
  if (bandsDrawn || !ml.rms_p99) return;
  bandsDrawn = true;
  $("g-vibration").replaceChildren();
  vibrationGauge = makeGauge("g-vibration", VIBRATION_MAX, 40, VIBRATION_UNIT, [
    { from: ml.rms_p99, to: ml.rms_max, level: "warning" },
    { from: ml.rms_max, to: VIBRATION_MAX, level: "serious" },
  ]);
  vibrationGauge(null);
}

// The needle and value turn orange for an unusual second and red when 3 in a row are unusual
// (the same rule as a serious alarm). The colour stays a moment so it can be seen at high speeds.
const GAUGE_HOLD_MS = 2000;
const GAUGE_NOTES = {
  "": "", warning: " · unusual", serious: " · serious", disturbed: " · sensor disturbed",
};
const recentFlags = [];
let gaugeLevel = "";
let gaugeTimer = null;

function showVibrationLevel(level) {
  gaugeLevel = level;
  const gauge = $("g-vibration");
  gauge.classList.toggle("warning", level === "warning");
  gauge.classList.toggle("serious", level === "serious");
  gauge.classList.toggle("disturbed", level === "disturbed");
  gauge.querySelector(".unit").textContent = `${VIBRATION_UNIT}${GAUGE_NOTES[level]}`;
}

function judgeVibration(flagged, disturbed) {
  recentFlags.push(flagged);
  if (recentFlags.length > 3) recentFlags.shift();
  if (!flagged && !disturbed) return;
  const sustained = recentFlags.length === 3 && recentFlags.every(Boolean);
  if (disturbed) {
    showVibrationLevel("disturbed");
  } else if (sustained || gaugeLevel !== "serious") {
    showVibrationLevel(sustained ? "serious" : "warning");
  }
  clearTimeout(gaugeTimer);
  gaugeTimer = setTimeout(() => showVibrationLevel(""), GAUGE_HOLD_MS);
}

// ---- charts -------------------------------------------------------------------------------------
Chart.defaults.color = css("--mute");
Chart.defaults.borderColor = css("--line");
Chart.defaults.font.size = 10;

function makeChart(id, color, withLimit = false) {
  const datasets = [{
    data: [], borderColor: color, borderWidth: 1.2, pointRadius: [],
    pointBackgroundColor: [], tension: 0.2,
  }];
  if (withLimit) {
    datasets.push({
      data: [], borderColor: css("--anomalous"), borderDash: [6, 4], borderWidth: 1,
      pointRadius: 0,
    });
  }
  return new Chart($(id), {
    type: "line",
    data: { labels: [], datasets },
    options: {
      animation: false, responsive: true, maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: { x: { ticks: { maxTicksLimit: 6 } }, y: { ticks: { maxTicksLimit: 4 } } },
    },
  });
}

const rmsChart = makeChart("c-rms", "#2f9fd8");
const scoreChart = makeChart("c-score", "#7cc6e8", true);
const speedChart = makeChart("c-speed", "#a8d8ea");
let threshold = null;

function pushPoint(chart, label, value, flagged) {
  if (value === null) return;
  const [series, limit] = chart.data.datasets;
  chart.data.labels.push(label);
  series.data.push(value);
  series.pointRadius.push(flagged ? 4 : 0);
  series.pointBackgroundColor.push(css("--anomalous"));
  if (limit) limit.data.push(threshold);
  if (chart.data.labels.length > MAX_POINTS) {
    chart.data.labels.shift();
    for (const list of [series.data, series.pointRadius, series.pointBackgroundColor]) {
      list.shift();
    }
    if (limit) limit.data.shift();
  }
}

function pushWindow(w) {
  const label = hms(w.t);
  pushPoint(rmsChart, label, w.rms, w.flag);
  pushPoint(scoreChart, label, w.score, w.flag);
  pushPoint(speedChart, label, w.speed_kmh, false);
  vibrationGauge(w.rms);
  judgeVibration(w.flag, w.disturbed);
}

// ---- evidence ----------------------------------------------------------------------------------
const REFRESH_DETAILS_MS = 2000;
const evidenceRms = makeChart("c-ev-rms", "#2f9fd8");
const evidenceScore = makeChart("c-ev-score", "#7cc6e8", true);
let shown = null; // {kind: "alert" | "section", id}

function explain(reason, axis) {
  return reason === "too strong"
    ? `Vibration stronger than in almost all of the training period, mostly on the ${axis} axis.`
    : "The mix of vibration over the three axes differs from the training period, " +
      `mostly on the ${axis} axis.`;
}

function fillChart(chart, windows, field, limit) {
  const [series, line] = chart.data.datasets;
  chart.data.labels = windows.map((w) => hms(w.t));
  series.data = windows.map((w) => w[field]);
  series.pointRadius = windows.map((w) => (w.flag || w.disturbed ? 3 : 0));
  series.pointBackgroundColor = windows.map((w) =>
    css(w.disturbed ? "--doubt" : "--anomalous"));
  if (line) line.data = windows.map(() => limit);
  chart.update("none");
}

function facts(rows) {
  $("details-facts").innerHTML = rows
    .map(([name, value]) => `<dt>${name}</dt><dd>${escapeHtml(value)}</dd>`)
    .join("");
}

function renderAlert(data) {
  const { alert, section } = data;
  $("details-title").textContent = `Alarm ${alert.id} · section ${alert.seg}`;
  $("details-text").textContent = explain(alert.reason, alert.axis);
  facts([
    ["Time", `${alert.clock} UTC`],
    ["Score (limit)", `${alert.score.toFixed(3)} (${data.threshold.toFixed(3)})`],
    ["Vibration RMS", `${alert.rms} mg`],
    ["Speed", `${alert.speed_kmh} km/h`],
    ["Track bend", bendText(section)],
    ["On the map", alert.near.join(", ") || "no bridge, tunnel or points nearby"],
  ]);
}

function renderSection(data) {
  const { section, alerts } = data;
  $("details-title").textContent = `Section ${section.id} · ${HEALTH_LABELS[section.state]}`;
  const causes = Object.entries(section.reasons)
    .sort((a, b) => b[1] - a[1])
    .map(([cause, count]) => `${cause}: ${count} s`);
  $("details-text").textContent = causes.length
    ? `Why seconds were flagged: ${causes.join("; ")}.`
    : "No second was flagged here.";
  facts([
    ["Judged seconds", `${section.n_scored} of ${section.n}`],
    ["Unusual", `${section.n_anom} s`],
    ["Alarms", alerts.map((a) => a.clock).join(", ") || "none"],
    ["RMS mean / max", `${section.rms_mean} / ${section.rms_max} mg`],
    ["Average speed", `${section.speed_kmh} km/h`],
    ["Track bend", bendText(section)],
  ]);
}

async function refreshDetails() {
  if (!shown) return;
  const { kind, id } = shown;
  const response = await fetch(`/api/evidence?${kind}=${id}`).catch(() => null);
  if (!response?.ok || shown?.id !== id || shown?.kind !== kind) return;
  const data = await response.json();
  $("details").hidden = false;
  (kind === "alert" ? renderAlert : renderSection)(data);
  fillChart(evidenceRms, data.windows, "rms");
  fillChart(evidenceScore, data.windows, "score", data.threshold);
  $("details-notes").innerHTML = (data.notes.length
    ? data.notes
    : ["Checks passed: no GPS jumps across this section, sensor not moved."])
    .map((note) => `<li>${escapeHtml(note)}</li>`)
    .join("");
}

function showDetails(kind, id) {
  shown = { kind, id };
  refreshDetails();
}

$("details-close").addEventListener("click", () => {
  shown = null;
  $("details").hidden = true;
});
setInterval(refreshDetails, REFRESH_DETAILS_MS);

// ---- model reliability ------------------------------------------------------------------------
let wasDrifting = null;

function describeReliability(drift, ml) {
  if (!ml.enabled) return ["", "No model loaded", "Vibration is not judged."];
  if (!drift.features.length) {
    return ["", "Collecting data", "Not enough judged seconds to compare with training yet."];
  }
  if (!drift.active) {
    return ["similar", "Similar to training",
      `Vibration looks like the training period (until ${ml.train_end} UTC).`];
  }
  const how = drift.direction === "different"
    ? "differs from that"
    : `is ${drift.direction} than`;
  return ["drifting", "Use alarms with care",
    `Drift: vibration ${how} in training, since ${drift.since} UTC. ` +
    "This is not a track fault."];
}

function applyReliability(drift, ml) {
  const panel = $("reliability");
  const [level, status, text] = describeReliability(drift, ml);
  panel.classList.toggle("similar", level === "similar");
  panel.classList.toggle("drifting", level === "drifting");
  // draw the eye when drift starts, not when the page is opened during it
  if (wasDrifting === false && drift.active) panel.classList.add("changed");
  if (!drift.active) panel.classList.remove("changed");
  if (drift.features.length) wasDrifting = drift.active;
  $("rel-status").textContent = status;
  $("rel-text").textContent = text;
  const header = "<tr><th>Feature</th><th>Shift</th><th>Limit</th></tr>";
  $("drift-table").innerHTML = header + drift.features.map((f) =>
    `<tr class="${f.beyond ? "beyond" : ""}"><td>${f.name.replaceAll("_", " ")}</td>` +
    `<td class="num">${f.shift > 0 ? "+" : ""}${f.shift}</td>` +
    `<td class="num">±${f.limit}</td></tr>`).join("");
}

// ---- replay control -----------------------------------------------------------------------------
// which replay states each button makes sense in
const ENABLED_IN = {
  start: ["waiting", "stopped", "finished"],
  stop: ["waiting", "running"],
  restart: ["waiting", "running", "stopped", "finished"],
};
let controlError = "";

async function post(path, body) {
  controlError = "";
  try {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      const reply = await response.json().catch(() => ({}));
      controlError = `command failed: ${reply.detail ?? response.status}`;
    }
  } catch {
    controlError = "command failed: the twin is not reachable";
  }
}

for (const button of $("controls").querySelectorAll("button")) {
  button.disabled = true;
  button.addEventListener("click", () =>
    post("/api/replay/control", { action: button.dataset.action }));
}

function buildSpeedButtons(limits) {
  if ($("speed").querySelector("button")) return;
  for (const speed of SPEED_PRESETS) {
    if (speed < limits.speed_min || speed > limits.speed_max) continue;
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = `${speed}x`;
    button.dataset.speed = speed;
    button.addEventListener("click", () => post("/api/replay/speed", { speed }));
    $("speed").append(button);
  }
}

function applyReplay(state) {
  const replay = state.replay || {};
  buildSpeedButtons(state.limits);
  for (const button of $("controls").querySelectorAll("button")) {
    button.disabled = !ENABLED_IN[button.dataset.action].includes(replay.state);
  }
  for (const button of $("speed").querySelectorAll("button")) {
    button.disabled = !ENABLED_IN.restart.includes(replay.state);
    button.classList.toggle("active", Number(button.dataset.speed) === replay.speed);
  }
  $("prog").style.width = `${(replay.progress || 0) * 100}%`;
  const parts = [];
  if (replay.state) {
    parts.push(`${replay.state}, ${replay.speed}x`);
    parts.push(`sent ${replay.sent_total ?? "-"} / received ${state.received}`);
    if (replay.lag_ms) parts.push(`timing error mean ${replay.lag_ms.mean} ms`);
    if (replay.data_t && state.data_t) {
      parts.push(`twin behind by ${Math.max(0, replay.data_t - state.data_t).toFixed(1)} s of data`);
    }
    parts.push(`queue ${state.queue_length}`);
  }
  if (controlError) parts.push(controlError);
  $("replay").textContent = parts.join(", ") || "no replay running";
}

// ---- panels -------------------------------------------------------------------------------------
function applyTrain(train) {
  speedGauge(train.lat === null ? null : train.speed_kmh);
  $("k-speed").textContent = train.lat === null ? "-" : `${train.speed_kmh} km/h`;
  $("k-speed-label").textContent = train.speed_reliable ? "Speed" : "Speed (held)";
  $("k-state").textContent = train.state ?? "-";
  $("s-shape").textContent = bendText(train);
  $("k-alt").textContent = train.altitude === null ? "-" : `${train.altitude.toFixed(0)} m`;
  $("k-dist").textContent = `${train.distance_km} km`;
  if (train.lat === null) return;
  $("k-pos").textContent = `${train.lat.toFixed(4)}, ${train.lon.toFixed(4)}`;
  trainPosition = [train.lat, train.lon];
  if (!trainOnMap) {
    trainMarker.setLatLng(trainPosition).addTo(map);
    trainOnMap = true;
    map.setView([train.lat, train.lon], 10, { animate: false });
  }
  placeTrain();
}

function applyCurrentSection(id) {
  const segment = segments[id];
  $("s-id").textContent = id ?? "-";
  $("s-rms").textContent = segment && segment.n ? `${segment.rms_mean} mg` : "-";
    $("s-health").textContent = segment ? HEALTH_LABELS[segment.state] : "-";
  $("s-health").style.color = segment ? css(`--${segment.state}`) : "";
}

function applyRouteHealth() {
  const counts = { normal: 0, elevated: 0, anomalous: 0 };
  for (const segment of Object.values(segments)) {
    if (segment.state in counts) counts[segment.state] += 1;
  }
  for (const [state, count] of Object.entries(counts)) $(`n-${state}`).textContent = count;
}

function applyEnvironment(env) {
  for (const [name, row] of Object.entries(ENVIRONMENT)) {
    const reading = env[name];
    if (!reading) continue;
    const value = typeof reading.v === "number"
      ? `${(reading.v * row.scale).toFixed(row.decimals)} ${row.unit}`
      : String(reading.v);
    $(row.id).textContent = reading.ok ? value : `${value} (failed check)`;
  }
}

function formatValue(name, value) {
  if (typeof value !== "number") return escapeHtml(value);
  if (name === "gps/lat" || name === "gps/lon") return value.toFixed(5);
  return Number.isInteger(value) ? value : +value.toFixed(2);
}

function applySensors(sensors, staleAfter) {
  const header = "<tr><th>Sensor</th><th>Raw value</th><th>Age (s)</th><th>Failed checks</th></tr>";
  $("sensors").innerHTML = header + Object.entries(sensors).map(([name, s]) => {
    const issues = Object.entries(s.issues)
      .map(([issue, count]) => `${issue.replaceAll("_", " ")}: ${count}`)
      .join(", ");
    const stale = s.mode === "every_row" && s.age > staleAfter;
    return `<tr class="${stale ? "stale" : ""}"><td>${escapeHtml(name)}</td>` +
      `<td class="num">${formatValue(name, s.v)} ${s.unit}</td>` +
      `<td class="num">${s.age ?? "-"}</td><td>${escapeHtml(issues)}</td></tr>`;
  }).join("");
}

function applyState(state) {
  $("clock").textContent = state.clock ? `${state.clock} UTC` : "-";
  $("clock").title = state.date ? `${state.date}, time in the recording` : "";
  threshold = state.ml.threshold;
  drawVibrationBands(state.ml);
  applyReliability(state.drift, state.ml);
  applyTrain(state.train);
  applyReplay(state);
  applyEnvironment(state.env);
  applySensors(state.sensors, state.limits.stale_s);
}

$("follow").addEventListener("change", () => {
  applyZoomAnchor();
  placeTrain();
});
applyZoomAnchor();

// ---- websocket ----------------------------------------------------------------------------------
function connect() {
  const scheme = location.protocol === "https:" ? "wss://" : "ws://";
  const socket = new WebSocket(`${scheme}${location.host}/ws`);
  socket.onopen = () => { $("conn").textContent = "live"; };
  socket.onclose = () => {
    $("conn").textContent = "reconnecting";
    setTimeout(connect, 2000);
  };
  socket.onmessage = (event) => {
    const message = JSON.parse(event.data);
    if (message.type === "reset") {
      location.reload();
      return;
    }
    applyState(message.state);
    message.segments.forEach(applySegment);
    message.alerts.forEach(applyAlarm);
    message.disturbances.forEach(applyDisturbance);
    message.windows.forEach(pushWindow);
    applyCurrentSection(message.state.train.segment);
    if (message.segments.length) applyRouteHealth();
    for (const chart of [rmsChart, scoreChart, speedChart]) chart.update("none");
  };
}
connect();
