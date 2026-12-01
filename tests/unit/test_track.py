"""The track reference built from OpenStreetMap."""

import math

import pytest

from digital_twin.track.geometry import TrackGeometry
from digital_twin.track.prepare import build, structures, switches

METRES_PER_DEGREE = 111_195


def way(points, **tags):
    return {"tags": tags, "geometry": [{"lat": lat, "lon": lon} for lat, lon in points]}


def circle(radius_m, first_deg, last_deg):
    """Points of an arc around (40, -3)."""
    scale = math.cos(math.radians(40.0))
    return [
        (
            40.0 + radius_m * math.sin(math.radians(a)) / METRES_PER_DEGREE,
            -3.0 + radius_m * math.cos(math.radians(a)) / (METRES_PER_DEGREE * scale),
        )
        for a in range(first_deg, last_deg + 1)
    ]


def test_curvature_follows_a_line_across_its_pieces():
    arc = circle(2000, 0, 60)
    pieces = [way(arc[i : i + 6]) for i in range(0, 60, 5)]  # about 170 m each

    points = build(pieces)

    middle = [p[2] for p in points[len(points) // 4 : -len(points) // 4]]
    assert middle == pytest.approx([0.5] * len(middle), rel=0.05)  # 1 / 2 km


def test_a_high_speed_line_is_preferred_to_a_nearer_one():
    track = TrackGeometry([[40.0, -3.0, 0.0, 0], [40.0002, -3.0, 0.4, 1]])

    assert track.curvature(40.0, -3.0, within_m=50) == 0.4
    assert track.curvature(41.0, -3.0, within_m=50) is None


def test_bridges_tunnels_and_points_are_taken_from_the_map():
    elements = [
        way([(40.0, -3.0), (40.001, -3.0)], bridge="yes"),
        way([(40.001, -3.0), (40.002, -3.0)], tunnel="yes"),
        way([(40.002, -3.0), (40.003, -3.0)], bridge="no"),
        {"type": "node", "lat": 40.001, "lon": -3.0},
        {"type": "node", "lat": 41.0, "lon": -3.0},  # not on a downloaded line
    ]

    assert [s["kind"] for s in structures(elements)] == ["bridge", "tunnel"]
    assert switches(elements) == [[40.001, -3.0]]
    assert len(structures(elements)[0]["points"]) == 7  # every 20 m or closer
