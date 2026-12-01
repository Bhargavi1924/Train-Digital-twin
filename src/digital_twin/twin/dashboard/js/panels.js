// The train box, the environmental variables and the table of raw sensor readings.

import { $, bendText, escapeHtml } from "./common.js";
import { speedGauge } from "./gauges.js";
import { moveTrain } from "./map.js";

const ENVIRONMENT = {
  "env/temperature": { id: "e-temperature", unit: "°C", decimals: 1, scale: 1 },
  "env/humidity": { id: "e-humidity", unit: "%", decimals: 0, scale: 1 },
  "env/pressure": { id: "e-pressure", unit: "hPa", decimals: 0, scale: 0.01 },
};

export function applyTrain(train) {
  speedGauge(train.lat === null ? null : train.speed_kmh);
  $("k-speed").textContent = train.lat === null ? "-" : `${train.speed_kmh} km/h`;
  $("k-speed-label").textContent = train.speed_reliable ? "Speed" : "Speed (held)";
  $("k-state").textContent = train.state ?? "-";
  $("s-shape").textContent = bendText(train);
  $("k-alt").textContent = train.altitude === null ? "-" : `${train.altitude.toFixed(0)} m`;
  $("k-dist").textContent = `${train.distance_km} km`;
  if (train.lat === null) return;
  $("k-pos-label").textContent = train.adjusted ? "Position (adj.)" : "Position";
  $("k-pos").textContent = `${train.lat.toFixed(4)}, ${train.lon.toFixed(4)}`;
  moveTrain(train.lat, train.lon);
}

export function applyEnvironment(env) {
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

export function applySensors(sensors, staleAfter) {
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
