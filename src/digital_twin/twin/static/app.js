"use strict";

const MAX_POINTS = 300;
const HEALTH_LABELS = { pending: "not enough data", gps_unreliable: "GPS unreliable" };
const SPEED_PRESETS = [1, 2, 5, 10, 15, 20];
const ENV_ROWS = {
  "env/temperature": { label: "Temperature", unit: "°C", decimals: 1, scale: 1 },
  "env/humidity": { label: "Humidity", unit: "%", decimals: 0, scale: 1 },
  "env/pressure": { label: "Pressure", unit: "hPa", decimals: 0, scale: 0.01 },
};

const $ = (id) => document.getElementById(id);
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const hms = (t) => new Date(t * 1000).toISOString().slice(11, 19);
const escapeHtml = (text) =>
  String(text).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

// ---- map ------------------------------------------------------------------------------
const map = L.map("map").setView([40.9, -1.5], 7);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 18,
  attribution: "&copy; OpenStreetMap contributors",
}).addTo(map);
const segmentLayers = {};
const trainMarker = L.circleMarker([0, 0], {
  radius: 9, color: "#14213d", weight: 3, fillColor: "#ffd166", fillOpacity: 1,
});
let trainOnMap = false;

function applySegment(segment) {
  segments[segment.id] = segment;
  const unreliable = segment.state === "gps_unreliable";
  const style = {
    color: css(`--${segment.state}`),
    weight: 7,
    opacity: segment.location_uncertain && !unreliable ? 0.4 : 0.9,
    dashArray: unreliable ? "3 11" : null,
  };
  let layer = segmentLayers[segment.id];
  if (!layer) {
    layer = segmentLayers[segment.id] = L.polyline(segment.path, style).addTo(map);
  } else {
    layer.setLatLngs(segment.path);
    layer.setStyle(style);
  }
  let warning = "";
  if (unreliable) {
    warning = `<br><b>Positions imply ${segment.gps_speed_kmh} km/h: location not trustworthy</b>`;
  } else if (segment.location_uncertain) {
    warning = "<br><b>Next to unreliable GPS: location of the vibration uncertain</b>";
  }
  layer.bindTooltip(
    `Segment ${segment.id}: ${HEALTH_LABELS[segment.state] ?? segment.state}${warning}<br>` +
    `windows scored ${segment.n_scored} of ${segment.n}, anomalous ${segment.n_anom}<br>` +
    `RMS mean ${segment.rms_mean} / max ${segment.rms_max} mg<br>` +
    `average speed ${segment.speed_kmh} km/h`);
}

// ---- alert circles ------------------------------------------------------------------------
const segments = {};
const alertMarkers = {};

function describeAlert(alert) {
  const segment = segments[alert.seg];
  const uncertain = segment &&
    (segment.state === "gps_unreliable" || segment.location_uncertain);
  return `<b>${alert.severity === "serious" ? "Serious: sustained" : "Unusual"} vibration</b><br>` +
    `${alert.clock} UTC, segment ${alert.seg}<br>` +
    `RMS ${alert.rms} mg at ${alert.speed_kmh} km/h` +
    (uncertain ? "<br><b>GPS unreliable here: location uncertain</b>" : "");
}

function applyAlert(alert) {
  const color = css(alert.severity === "serious" ? "--anomalous" : "--elevated");
  let marker = alertMarkers[alert.id];
  if (!marker) {
    marker = alertMarkers[alert.id] = L.circleMarker([alert.lat, alert.lon], {
      radius: 14, weight: 3, fillOpacity: 0.12,
    }).addTo(map);
    marker.bindTooltip(() => describeAlert(alert));
  } else {
    marker.unbindTooltip().bindTooltip(() => describeAlert(alert));
  }
  marker.setStyle({ color, fillColor: color });
}

// ---- charts -----------------------------------------------------------------------------
function makeChart(id, label, color) {
  return new Chart($(id), {
    type: "line",
    data: {
      labels: [],
      datasets: [
        { label, data: [], borderColor: color, borderWidth: 1.5, pointRadius: [],
          pointBackgroundColor: [], tension: 0.2 },
        { label: "threshold", data: [], borderColor: css("--anomalous"), borderDash: [6, 4],
          borderWidth: 1, pointRadius: 0 },
      ],
    },
    options: {
      animation: false, responsive: true, maintainAspectRatio: false,
      plugins: { legend: { display: false } }, scales: { x: { ticks: { maxTicksLimit: 6 } } },
    },
  });
}
const rmsChart = makeChart("c-rms", "RMS", "#17766c");
const scoreChart = makeChart("c-score", "score", "#5b6678");
let threshold = null;

function pushWindow(w) {
  for (const [chart, value] of [[rmsChart, w.rms], [scoreChart, w.score]]) {
    if (value === null) continue;
    const [series, limit] = chart.data.datasets;
    chart.data.labels.push(hms(w.t));
    series.data.push(value);
    series.pointRadius.push(w.flag ? 5 : 0);
    series.pointBackgroundColor.push(css("--anomalous"));
    limit.data.push(chart === scoreChart ? threshold : null);
    if (chart.data.labels.length > MAX_POINTS) {
      chart.data.labels.shift();
      series.data.shift();
      series.pointRadius.shift();
      series.pointBackgroundColor.shift();
      limit.data.shift();
    }
  }
}

// ---- events -------------------------------------------------------------------------------
function pushEvent(event) {
  const item = document.createElement("li");
  item.className = event.type;
  item.textContent = `${event.clock}  ${event.msg}`;
  $("events").prepend(item);
  while ($("events").children.length > 100) $("events").lastChild.remove();
}

// ---- replay control -----------------------------------------------------------------------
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

// ---- state panels -------------------------------------------------------------------------
function formatValue(name, value) {
  if (typeof value !== "number") return escapeHtml(value);
  if (name === "gps/lat" || name === "gps/lon") return value.toFixed(5);
  return Number.isInteger(value) ? value : +value.toFixed(2);
}

function applyTrain(train) {
  $("k-speed").textContent = train.speed_kmh ?? "-";
  $("k-speed-label").textContent =
    train.speed_reliable ? "speed km/h" : "speed km/h (held, GPS implausible)";
  $("k-state").textContent = train.state ?? "-";
  $("k-seg").textContent = train.segment ?? "-";
  $("k-dist").textContent = train.distance_km ?? "-";
  if (train.lat === null) return;
  trainMarker.setLatLng([train.lat, train.lon]);
  if (!trainOnMap) {
    trainMarker.addTo(map);
    trainOnMap = true;
    map.setView([train.lat, train.lon], 9);
  }
  if ($("follow").checked) map.panTo([train.lat, train.lon], { animate: false });
}

function applyEnvironment(env) {
  $("env").innerHTML = Object.entries(ENV_ROWS).map(([name, row]) => {
    const reading = env[name];
    if (!reading) return `<tr><td>${row.label}</td><td class="num">-</td><td></td></tr>`;
    const value = typeof reading.v === "number"
      ? `${(reading.v * row.scale).toFixed(row.decimals)} ${row.unit}`
      : escapeHtml(reading.v);
    return `<tr><td>${row.label}</td><td class="num">${value}</td>` +
      `<td>${reading.ok ? "" : "failed check"}</td></tr>`;
  }).join("");
}

function applySensors(sensors, staleAfter) {
  const header = "<tr><th>Sensor</th><th>Value</th><th>Age (s)</th><th>Failed checks</th></tr>";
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
  $("clock").textContent = state.clock
    ? `${state.date} ${state.clock} UTC (data time)`
    : "waiting for replay ...";
  $("mlchip").textContent = state.ml.enabled ? "ML: anomaly model active" : "ML: no model loaded";
  threshold = state.ml.threshold;
  const drift = state.drift;
  $("drift").textContent = drift.shift === null
    ? "Drift: collecting ..."
    : `Drift: ${drift.active ? "DETECTED" : "none"} (${drift.shift > 0 ? "+" : ""}${drift.shift} sigma)`;
  $("drift").className = `chip${drift.active ? " bad" : ""}`;
  applyTrain(state.train);
  applyReplay(state);
  applyEnvironment(state.env);
  applySensors(state.sensors, state.limits.stale_s);
}

// ---- websocket ----------------------------------------------------------------------------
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
    message.alerts.forEach(applyAlert);
    message.windows.forEach(pushWindow);
    message.events.forEach(pushEvent);
    rmsChart.update("none");
    scoreChart.update("none");
  };
}
connect();
