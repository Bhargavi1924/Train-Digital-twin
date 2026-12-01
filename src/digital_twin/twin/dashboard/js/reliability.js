// How far to trust the judgements: drift from training, and movement of the sensor.

import { $ } from "./common.js";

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

export function applyReliability(drift, ml) {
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

const disturbances = {};

export function applyDisturbance(disturbance) {
  disturbances[disturbance.id] = disturbance;
  const list = Object.values(disturbances)
    .map((d) => `${d.from}–${d.to} (section ${d.seg})`)
    .join(", ");
  $("disturbances").textContent = `Sensor moved ${list}: not judged.`;
}
