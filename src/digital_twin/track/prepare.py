"""Build the track reference file from OpenStreetMap (run once, needs internet).

    python -m digital_twin.track.prepare

Downloads the railway lines of the route area (no sidings or yards) and their points (switches),
follows each line across its pieces and records the curvature every SAMPLE_M metres, the bridges
and tunnels, and the points on those lines. The area is a fixed box, not derived from the recorded
positions.

Data © OpenStreetMap contributors, Open Database Licence (ODbL).
"""

import argparse
import gzip
import json
import logging
import math
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

from ..logs import configure_logging
from ..processing.geo import bearing_deg, haversine_m
from .geometry import REFERENCE_FILE

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
AREA = "40.30,-3.75,41.75,2.20"  # south, west, north, east: Madrid to Barcelona
QUERY = (
    f'[out:json][timeout:200];(way["railway"="rail"][!"service"]({AREA});'
    f'node["railway"="switch"]({AREA}););out tags geom;'
)
STRUCTURE_STEP_M = 20.0  # spacing of the points used to notice a bridge or tunnel
SAMPLE_M = 50.0  # spacing of the stored points
CHORD_M = 250.0  # curvature from the points this far before and after
MIN_CHORD_M = 100.0  # shorter than this (end of a line), the curvature is not measured
MAX_JOIN_ANGLE = 20.0  # a connected piece turning more than this is another line

log = logging.getLogger(__name__)
Point = tuple[float, float]


def download() -> dict:
    data = urllib.parse.urlencode({"data": QUERY}).encode()
    request = urllib.request.Request(
        OVERPASS_URL, data=data, headers={"User-Agent": "rail-route-study/1.0"}
    )
    with urllib.request.urlopen(request, timeout=240) as response:
        return json.load(response)


class Lines:
    """The mapped pieces of railway and how they connect at their ends."""

    def __init__(self, ways: list[list[Point]]) -> None:
        self.ways = ways
        self._at_end: dict[Point, list[tuple[int, bool]]] = defaultdict(list)
        for index, way in enumerate(ways):
            self._at_end[way[0]].append((index, False))
            self._at_end[way[-1]].append((index, True))  # to be walked backwards

    def _continuation(self, index: int, path: list[Point]) -> tuple[int, list[Point]] | None:
        """The connected piece that carries on most nearly straight from the end of `path`."""
        heading = bearing_deg(*path[-2], *path[-1])
        best = None
        for other, backwards in self._at_end[path[-1]]:
            if other == index:
                continue
            points = self.ways[other][::-1] if backwards else self.ways[other]
            turn = abs((bearing_deg(*points[0], *points[1]) - heading + 180) % 360 - 180)
            if turn <= MAX_JOIN_ANGLE and (best is None or turn < best[0]):
                best = (turn, other, points)
        return None if best is None else (best[1], best[2])

    def walk(self, index: int, path: list[Point], distance: float) -> tuple[Point, float]:
        """Go `distance` metres along `path` and its continuations. Returns the point reached
        and how far it really is along the line (less if the line ends)."""
        travelled, position = 0.0, 0
        while travelled < distance:
            if position == len(path) - 1:
                following = self._continuation(index, path)
                if following is None:
                    break
                index, path, position = following[0], following[1], 0
            a, b = path[position], path[position + 1]
            step = haversine_m(*a, *b)
            if travelled + step >= distance:
                share = (distance - travelled) / step
                return (a[0] + share * (b[0] - a[0]), a[1] + share * (b[1] - a[1])), distance
            travelled += step
            position += 1
        return path[position], travelled


def curvature_per_km(before: Point, here: Point, after: Point) -> float:
    """1 / radius of the circle through three points, in 1/km."""

    def metres(point: Point) -> tuple[float, float]:
        east = (point[1] - here[1]) * 111_195 * math.cos(math.radians(here[0]))
        return east, (point[0] - here[0]) * 111_195

    (ax, ay), (cx, cy) = metres(before), metres(after)
    sides = math.hypot(ax, ay) * math.hypot(cx, cy) * math.hypot(cx - ax, cy - ay)
    return 0.0 if sides == 0 else 2 * abs(ax * cy - ay * cx) / sides * 1000


def sample(way: list[Point]) -> list[tuple[Point, list[Point], list[Point]]]:
    """Points every SAMPLE_M along a piece, each with the line ahead of and behind it."""
    samples, left = [], 0.0
    for i, (a, b) in enumerate(zip(way[:-1], way[1:], strict=True)):
        length = haversine_m(*a, *b)
        while left < length:
            share = left / length
            point = (a[0] + share * (b[0] - a[0]), a[1] + share * (b[1] - a[1]))
            ahead = [point, *way[i + 1 :]]
            behind = [point, *way[i::-1]]
            samples.append((point, ahead, behind))
            left += SAMPLE_M
        left -= length
    return samples


def _way_points(element: dict) -> list[Point]:
    points = [(g["lat"], g["lon"]) for g in element["geometry"]]
    return [p for i, p in enumerate(points) if i == 0 or p != points[i - 1]]


def _rounded(points: list[Point]) -> list[list[float]]:
    return [[round(lat, 5), round(lon, 5)] for lat, lon in points]


def structures(elements: list[dict]) -> list[dict]:
    """Bridges and tunnels: the pieces of line tagged as one."""
    found = []
    for element in elements:
        if element.get("type", "way") != "way":
            continue
        tags = element.get("tags", {})
        kind = next((k for k in ("tunnel", "bridge") if tags.get(k, "no") != "no"), None)
        points = _way_points(element)
        if kind is None or len(points) < 2:
            continue
        close = []
        for a, b in zip(points[:-1], points[1:], strict=True):
            n = max(math.ceil(haversine_m(*a, *b) / STRUCTURE_STEP_M), 1)
            close += [
                (a[0] + i / n * (b[0] - a[0]), a[1] + i / n * (b[1] - a[1])) for i in range(n)
            ]
        close.append(points[-1])
        found.append(
            {
                "kind": kind,
                "highspeed": tags.get("highspeed") == "yes",
                "path": _rounded(points),
                "points": _rounded(close),
            }
        )
    return found


def switches(elements: list[dict]) -> list[list[float]]:
    """Points (switches) that lie on one of the downloaded lines, not in yards."""
    on_line = {
        point
        for element in elements
        if element.get("type", "way") == "way"
        for point in _way_points(element)
    }
    return _rounded(
        [
            (e["lat"], e["lon"])
            for e in elements
            if e.get("type") == "node" and (e["lat"], e["lon"]) in on_line
        ]
    )


def build(elements: list[dict]) -> list[list[float]]:
    """[lat, lon, curvature, high-speed] for every sampled point of every piece."""
    ways, highspeed = [], []
    for element in elements:
        if element.get("type", "way") != "way":
            continue
        points = _way_points(element)
        if len(points) > 1:
            ways.append(points)
            highspeed.append(int(element.get("tags", {}).get("highspeed") == "yes"))
    lines = Lines(ways)
    result = []
    for index, way in enumerate(ways):
        for point, ahead, behind in sample(way):
            _, forward = lines.walk(index, ahead, CHORD_M)
            _, backward = lines.walk(index, behind, CHORD_M)
            chord = min(forward, backward)
            if chord < MIN_CHORD_M:
                continue
            after, _ = lines.walk(index, ahead, chord)
            before, _ = lines.walk(index, behind, chord)
            curvature = curvature_per_km(before, point, after)
            result.append(
                [round(point[0], 5), round(point[1], 5), round(curvature, 3), highspeed[index]]
            )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the track reference file.")
    parser.add_argument("--input", help="a saved Overpass reply, instead of downloading")
    parser.add_argument("--out", type=Path, default=REFERENCE_FILE)
    args = parser.parse_args()
    configure_logging()

    reply = json.loads(Path(args.input).read_text("utf-8")) if args.input else download()
    points = build(reply["elements"])
    reference = {
        "source": "© OpenStreetMap contributors, Open Database Licence (ODbL)",
        "osm_timestamp": reply.get("osm3s", {}).get("timestamp_osm_base"),
        "query": QUERY,
        "columns": ["lat", "lon", "curvature_per_km", "highspeed"],
        "points": points,
        "structures": structures(reply["elements"]),
        "switches": switches(reply["elements"]),
    }
    with gzip.GzipFile(args.out, "wb", mtime=0) as file:
        file.write(json.dumps(reference, separators=(",", ":")).encode("utf-8"))
    log.info(
        "%d track points, %d bridge and tunnel pieces, %d points (switches) written to %s",
        len(points),
        len(reference["structures"]),
        len(reference["switches"]),
        args.out,
    )


if __name__ == "__main__":
    main()
