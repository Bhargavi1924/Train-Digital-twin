// Alarm circles on the map and the alarm list.

import { $, css } from "./common.js";
import { showDetails } from "./details.js";
import { map } from "./map.js";
import { uncertainAt } from "./track.js";

const alarms = {};
const alarmMarkers = {};

function describeAlarm(alarm) {
  return `<b>${alarm.severity === "serious" ? "Serious: sustained" : "Unusual"} vibration</b><br>` +
    `${alarm.clock} UTC, section ${alarm.seg}<br>` +
    `RMS ${alarm.rms} mg at ${alarm.speed_kmh} km/h<br>` +
    `why: ${alarm.reason}, ${alarm.axis} axis` +
    (alarm.near.length ? `<br>on the map: ${alarm.near.join(", ")}` : "") +
    (alarm.drifting ? "<br>raised during drift: model less reliable" : "") +
    (uncertainAt(alarm.seg) ? "<br><b>GPS unreliable here: location uncertain</b>" : "");
}

export function applyAlarm(alarm) {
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
