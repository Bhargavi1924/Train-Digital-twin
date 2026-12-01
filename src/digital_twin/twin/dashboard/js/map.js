// The base map, the mapped bridges and tunnels, and the dot of the train.

import { $, css } from "./common.js";

// no zoom animation: it stretches the track and the train dot, then snaps them back
export const map = L.map("map", { zoomAnimation: false, fadeAnimation: false })
  .setView([40.9, -1.5], 7);
const TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
// Without the animation the sharp tiles leave a blank while they load. A coarse copy underneath,
// already in the browser's cache, fills it.
map.createPane("underlay").style.zIndex = 100;
L.tileLayer(TILES, { pane: "underlay", maxNativeZoom: 8, maxZoom: 18, keepBuffer: 4 }).addTo(map);
L.tileLayer(TILES, {
  maxZoom: 18, keepBuffer: 4, attribution: "&copy; OpenStreetMap contributors",
}).addTo(map);

// bridges and tunnels are drawn as a wide band underneath the health colour of the track
map.createPane("structures").style.zIndex = 390;

// they are fixed, so all of them are drawn at once; thinner when zoomed out
const structureWidth = () => Math.min(17, Math.max(5, (map.getZoom() - 7) * 3));
const structureLines = [];
// hundreds of lines: drawn on one canvas, which stays smooth while zooming
const structureRenderer = L.canvas({ pane: "structures", padding: 0.5 });

async function drawStructures() {
  const response = await fetch("/api/structures").catch(() => null);
  if (!response?.ok) return;
  for (const structure of await response.json()) {
    const line = L.polyline(structure.path, {
      renderer: structureRenderer, color: css(`--${structure.kind}`), weight: structureWidth(),
    }).bindTooltip(structure.kind === "tunnel" ? "Tunnel" : "Bridge").addTo(map);
    structureLines.push(line);
  }
}
map.on("zoomend", () => {
  for (const line of structureLines) line.setStyle({ weight: structureWidth() });
});
drawStructures();

const trainMarker = L.circleMarker([0, 0], {
  radius: 9, color: "#14213d", weight: 3, fillColor: "#ffd166", fillOpacity: 1,
});
let trainOnMap = false;
let zooming = false;
let trainPosition = null;

// Moves the dot, and the map with it when following. Not during a zoom: Leaflet is then still
// scaling the old picture, so anything moved now would jump.
function placeTrain() {
  if (zooming || !trainPosition) return;
  trainMarker.setLatLng(trainPosition);
  if ($("follow").checked) map.panTo(trainPosition, { animate: false });
}

// while following, zoom around the train (the centre), not around the mouse pointer
function applyZoomAnchor() {
  const anchor = $("follow").checked ? "center" : true;
  Object.assign(map.options, {
    scrollWheelZoom: anchor, doubleClickZoom: anchor, touchZoom: anchor,
  });
}

map.on("zoomstart", () => { zooming = true; });
map.on("zoomend", () => {
  zooming = false;
  placeTrain();
});

export function moveTrain(lat, lon) {
  trainPosition = [lat, lon];
  if (!trainOnMap) {
    trainMarker.setLatLng(trainPosition).addTo(map);
    trainOnMap = true;
    map.setView(trainPosition, 10, { animate: false });
  }
  placeTrain();
}

$("follow").addEventListener("change", () => {
  applyZoomAnchor();
  placeTrain();
});
applyZoomAnchor();
