// The panel that explains an alarm or a section and shows the vibration around it.

import { makeChart } from "./charts.js";
import { $, HEALTH_LABELS, bendText, css, escapeHtml, hms } from "./common.js";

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
    [alert.adjusted ? "GPS position (adj.)" : "GPS position",
      `${alert.lat.toFixed(5)}, ${alert.lon.toFixed(5)}`],
    ["Speed", `${alert.speed_kmh} km/h`],
    ["Motion", alert.motion ?? "-"],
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

export function showDetails(kind, id) {
  shown = { kind, id };
  refreshDetails();
}

$("details-close").addEventListener("click", () => {
  shown = null;
  $("details").hidden = true;
});
setInterval(refreshDetails, REFRESH_DETAILS_MS);
