// The 2 km track sections on the map, the section panel and the route health counts.

import { $, HEALTH_LABELS, bendText, css } from "./common.js";
import { showDetails } from "./details.js";
import { map } from "./map.js";

const segments = {};
const segmentLayers = {};

export function applySegment(segment) {
  segments[segment.id] = segment;
  const unreliable = segment.state === "gps_unreliable";
  const style = {
    color: css(`--${segment.state}`),
    weight: 7,
    opacity: 0.95,
    dashArray: unreliable ? "3 11" : null,
  };
  let layer = segmentLayers[segment.id];
  if (!layer) {
    layer = segmentLayers[segment.id] = L.polyline(segment.path, style).addTo(map);
    layer.bindTooltip(() => describeSegment(segments[segment.id]));
    layer.on("click", () => showDetails("section", segment.id));
  } else {
    layer.setLatLngs(segment.path);
    layer.setStyle(style);
  }
}

function describeSegment(segment) {
  let warning = "";
  if (segment.state === "gps_unreliable") {
    warning = `<br><b>GPS ${segment.gps_problem}: location not trustworthy</b>`;
  } else if (segment.location_uncertain) {
    warning = "<br><b>Next to unreliable GPS: location of the vibration uncertain</b>";
  }
  return `Section ${segment.id}: ${HEALTH_LABELS[segment.state]}${warning}<br>` +
    `track bend: ${bendText(segment)}<br>` +
    `windows scored ${segment.n_scored} of ${segment.n}, unusual ${segment.n_anom}<br>` +
    (segment.n_disturbed ? `sensor disturbed: ${segment.n_disturbed} s not judged<br>` : "") +
    `RMS mean ${segment.rms_mean} / max ${segment.rms_max} mg<br>` +
    `average speed ${segment.speed_kmh} km/h<br><i>click for details</i>`;
}

export function uncertainAt(segmentId) {
  const segment = segments[segmentId];
  return Boolean(segment &&
    (segment.state === "gps_unreliable" || segment.location_uncertain));
}

export function applyCurrentSection(id) {
  const segment = segments[id];
  $("s-id").textContent = id ?? "-";
  $("s-rms").textContent = segment && segment.n ? `${segment.rms_mean} mg` : "-";
  $("s-health").textContent = segment ? HEALTH_LABELS[segment.state] : "-";
  $("s-health").style.color = segment ? css(`--${segment.state}`) : "";
}

export function applyRouteHealth() {
  const counts = { normal: 0, elevated: 0, anomalous: 0 };
  for (const segment of Object.values(segments)) {
    if (segment.state in counts) counts[segment.state] += 1;
  }
  for (const [state, count] of Object.entries(counts)) $(`n-${state}`).textContent = count;
}
