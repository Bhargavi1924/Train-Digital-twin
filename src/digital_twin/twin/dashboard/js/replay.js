// Start, stop, restart, speed and period of the replay, and its progress.

import { $ } from "./common.js";

const SPEED_PRESETS = [1, 2, 5, 10, 15, 20];

// which replay states each button makes sense in
const ENABLED_IN = {
  start: ["waiting", "stopped", "finished"],
  stop: ["waiting", "running"],
  restart: ["waiting", "running", "stopped", "finished"],
};
let controlError = "";
let journeyDate = null; // the date of the recording, for times typed as 07:40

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

// "07:40" or "7:40:30" means that time on the day of the recording; anything else is sent as typed
// (auto, begin, end, a full ISO time) and the replay decides whether it is valid.
function periodTime(text, fallback) {
  const value = text.trim();
  if (!value) return fallback;
  const clock = value.match(/^(\d{1,2}):(\d{2})(?::(\d{2}))?$/);
  if (!clock || !journeyDate) return value;
  const [, h, m, sec = "00"] = clock;
  return `${journeyDate}T${h.padStart(2, "0")}:${m}:${sec}Z`;
}

$("period").addEventListener("submit", (event) => {
  event.preventDefault();
  post("/api/replay/period", {
    start: periodTime($("p-start").value, "auto"),
    end: periodTime($("p-end").value, "end"),
  });
});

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
  journeyDate = state.date || journeyDate;
  if (state.ml && state.ml.train_end) $("p-start").placeholder = `${state.ml.train_end} (auto)`;
  $("period").querySelector("button").disabled = !ENABLED_IN.restart.includes(replay.state);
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
  $("p-msg").textContent = replay.error ? `refused: ${replay.error}` : "";
  if (controlError) parts.push(controlError);
  $("replay").textContent = parts.join(", ") || "no replay running";
}
