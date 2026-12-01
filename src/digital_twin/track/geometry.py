"""What the mapped railway looks like near a position: bend, bridges, tunnels and points.

Reads the file written by `prepare.py`.
"""

import gzip
import json
import math
from collections import defaultdict
from collections.abc import Iterable, Iterator
from pathlib import Path

from ..processing.geo import haversine_m

REFERENCE_FILE = Path(__file__).parent / "railway.json.gz"
CELL_DEG = 0.003  # grid for finding nearby points; larger than any search radius used


class PointGrid:
    """Items at positions, found again by distance."""

    def __init__(self, items: Iterable[tuple[float, float, object]] = ()) -> None:
        self._cells: dict[tuple[int, int], list[tuple[float, float, object]]] = defaultdict(list)
        for lat, lon, item in items:
            self._cells[self._cell(lat, lon)].append((lat, lon, item))

    @staticmethod
    def _cell(lat: float, lon: float) -> tuple[int, int]:
        return math.floor(lat / CELL_DEG), math.floor(lon / CELL_DEG)

    def near(self, lat: float, lon: float, within_m: float) -> Iterator[tuple[float, object]]:
        """(distance, item) of everything within `within_m`."""
        row, column = self._cell(lat, lon)
        for i in (row - 1, row, row + 1):
            for j in (column - 1, column, column + 1):
                for item_lat, item_lon, item in self._cells.get((i, j), ()):
                    distance = haversine_m(lat, lon, item_lat, item_lon)
                    if distance <= within_m:
                        yield distance, item


class TrackGeometry:
    def __init__(
        self,
        points: list[list[float]],
        structures: list[dict] | None = None,
        switches: list[list[float]] | None = None,
    ) -> None:
        """`points`: [lat, lon, curvature in 1/km, 1 if a high-speed line else 0].
        `structures`: {"kind": "bridge" | "tunnel", "path": [[lat, lon], ...],
        "points": [[lat, lon], ...] closely spaced}. `switches`: [lat, lon] of points."""
        self.structures = structures or []
        self._track = PointGrid((p[0], p[1], (p[3] == 0, p[2], (p[0], p[1]))) for p in points)
        self._structures = PointGrid(
            (lat, lon, index)
            for index, structure in enumerate(self.structures)
            for lat, lon in structure["points"]
        )
        self._switches = PointGrid((lat, lon, None) for lat, lon in switches or [])

    @classmethod
    def load(cls, path: Path = REFERENCE_FILE) -> "TrackGeometry | None":
        if not path.exists():
            return None
        with gzip.open(path, "rt", encoding="utf-8") as file:
            reference = json.load(file)
        return cls(reference["points"], reference["structures"], reference["switches"])

    def map_structures(self) -> list[dict]:
        """Bridges and tunnels of the high-speed lines, to draw on the map. All main lines
        would bury it."""
        return [
            {"kind": s["kind"], "path": s["path"]} for s in self.structures if s.get("highspeed")
        ]

    def curvature(self, lat: float, lon: float, within_m: float) -> float | None:
        """Curvature (1/km) of the nearest mapped track, high-speed lines first. None if no
        track is mapped within `within_m` of the position."""
        near = [
            (conventional, distance, curvature)
            for distance, (conventional, curvature, _) in self._track.near(lat, lon, within_m)
        ]
        return min(near)[2] if near else None

    def has_track(self, lat: float, lon: float, within_m: float) -> bool:
        return next(self._track.near(lat, lon, within_m), None) is not None

    def nearest_point(self, lat: float, lon: float, within_m: float) -> tuple[float, float] | None:
        """The closest stored point of a track (one every 50 m), high-speed lines first."""
        near = [
            (conventional, distance, point)
            for distance, (conventional, _, point) in self._track.near(lat, lon, within_m)
        ]
        return min(near)[2] if near else None

    def structures_near(self, lat: float, lon: float, within_m: float) -> dict[int, float]:
        """Index of each bridge or tunnel within reach, with its distance."""
        found: dict[int, float] = {}
        for distance, index in self._structures.near(lat, lon, within_m):
            found[index] = min(distance, found.get(index, distance))
        return found

    def features_near(self, lat: float, lon: float, within_m: float) -> list[str]:
        """What a position is near, in words: the closest bridge, tunnel and points."""
        nearest: dict[str, float] = {}
        for index, distance in self.structures_near(lat, lon, within_m).items():
            kind = self.structures[index]["kind"]
            nearest[kind] = min(distance, nearest.get(kind, distance))
        switches = [distance for distance, _ in self._switches.near(lat, lon, within_m)]
        if switches:
            nearest["points (switch)"] = min(switches)
        return [
            f"{kind} {round(distance, -1):.0f} m away"
            for kind, distance in sorted(nearest.items(), key=lambda item: item[1])
        ]
