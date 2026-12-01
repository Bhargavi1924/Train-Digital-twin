// Entry point: receives the twin's state over a websocket and hands it to each part.

import { applyAlarm } from "./alarms.js";
import { pushWindow, redrawCharts, setThreshold } from "./charts.js";
import { $ } from "./common.js";
import { drawVibrationBands } from "./gauges.js";
import { applyEnvironment, applySensors, applyTrain } from "./panels.js";
import { applyDisturbance, applyReliability } from "./reliability.js";
import { applyReplay } from "./replay.js";
import { applyCurrentSection, applyRouteHealth, applySegment } from "./track.js";

function applyState(state) {
  $("clock").textContent = state.clock ? `${state.clock} UTC` : "-";
  $("clock").title = state.date ? `${state.date}, time in the recording` : "";
  setThreshold(state.ml.threshold);
  drawVibrationBands(state.ml);
  applyReliability(state.drift, state.ml);
  applyTrain(state.train);
  applyReplay(state);
  applyEnvironment(state.env);
  applySensors(state.sensors, state.limits.stale_s);
}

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
    redrawCharts();
  };
}
connect();
