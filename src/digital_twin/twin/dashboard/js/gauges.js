// The speed and vibration dials.

import { $ } from "./common.js";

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

export const speedGauge = makeGauge("g-speed", 350, 50, "km/h");
// The dial is orange above 99 % of the training period and red above anything seen in it.
const VIBRATION_MAX = 200;
const VIBRATION_UNIT = "RMS, mg (last second)";
let vibrationGauge = makeGauge("g-vibration", VIBRATION_MAX, 40, VIBRATION_UNIT);
let bandsDrawn = false;
speedGauge(null);
vibrationGauge(null);

export function drawVibrationBands(ml) {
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

export function judgeVibration(flagged, disturbed) {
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

export function showVibration(rms) {
  vibrationGauge(rms);
}
