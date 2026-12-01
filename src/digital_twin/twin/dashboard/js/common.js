// Small helpers and labels used by several parts of the dashboard.

export const HEALTH_LABELS = {
  pending: "not enough data",
  normal: "normal",
  elevated: "warning",
  anomalous: "serious",
  gps_unreliable: "GPS unreliable",
};

export const $ = (id) => document.getElementById(id);

// "Straight", "Gentle curve, R 6.2 km"; the dash means not known
export function bendText(segment) {
  if (!segment?.bend) return "-";
  const name = segment.bend[0].toUpperCase() + segment.bend.slice(1);
  if (segment.radius_m === null) return name;
  const radius = segment.radius_m < 1000
    ? `${segment.radius_m} m`
    : `${(segment.radius_m / 1000).toFixed(1)} km`;
  return `${name}, R ${radius}`;
}
export const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
export const hms = (t) => new Date(t * 1000).toISOString().slice(11, 19);
export const escapeHtml = (text) =>
  String(text).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
