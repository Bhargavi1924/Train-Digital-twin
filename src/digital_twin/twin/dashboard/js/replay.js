// Start, stop, restart and speed of the replay, and its progress.

import { $ } from "./common.js";

const SPEED_PRESETS = [1, 2, 5, 10, 15, 20];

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

export function applyReplay(state) {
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
