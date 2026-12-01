// The line charts of the real-time view, also used by the details panel.

import { $, css, hms } from "./common.js";
import { judgeVibration, showVibration } from "./gauges.js";

const MAX_POINTS = 300;

Chart.defaults.color = css("--mute");
Chart.defaults.borderColor = css("--line");
Chart.defaults.font.size = 10;

export function makeChart(id, color, withLimit = false) {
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

export function setThreshold(value) {
  threshold = value;
}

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

export function pushWindow(w) {
  const label = hms(w.t);
  pushPoint(rmsChart, label, w.rms, w.flag);
  pushPoint(scoreChart, label, w.score, w.flag);
  pushPoint(speedChart, label, w.speed_kmh, false);
  showVibration(w.rms);
  judgeVibration(w.flag, w.disturbed);
}

export function redrawCharts() {
  for (const chart of [rmsChart, scoreChart, speedChart]) chart.update("none");
}
