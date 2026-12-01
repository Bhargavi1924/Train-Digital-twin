"""Entities of the representation model.

Train         position, speed, motion state, distance travelled, current track segment
TrackSegment  2 km piece of the route: vibration statistics, share of anomalous windows, health
Relations     Train --located_on--> TrackSegment --next--> TrackSegment
"""

from dataclasses import asdict, dataclass, field
from enum import StrEnum

from ..config import (
    ANOMALOUS_RATE,
    BEND_MIN_POINTS,
    BEND_QUANTILE,
    BEND_STRAIGHT_RADIUS_M,
    BEND_TIGHT_RADIUS_M,
    ELEVATED_RATE,
    MIN_SCORED_WINDOWS,
)


class Health(StrEnum):
    PENDING = "pending"
    NORMAL = "normal"
    ELEVATED = "elevated"
    ANOMALOUS = "anomalous"
    GPS_UNRELIABLE = "gps_unreliable"


def bend_level(radius_m: float | None) -> str | None:
    if radius_m is None:
        return None
    if radius_m > BEND_STRAIGHT_RADIUS_M:
        return "straight"
    return "tight curve" if radius_m < BEND_TIGHT_RADIUS_M else "gentle curve"


def bend_fields(radius_m: float | None) -> dict:
    """For the dashboard; a radius is only meaningful for a curve."""
    bend = bend_level(radius_m)
    curve = bend not in (None, "straight")
    return {"bend": bend, "radius_m": round(radius_m, -2) if curve else None}


def radius_of(curvature: float) -> float:
    """Metres, from a curvature in 1/km. Infinite for a straight line."""
    return 1000.0 / curvature if curvature > 0 else float("inf")


@dataclass
class Train:
    lat: float | None = None
    lon: float | None = None
    speed_kmh: float = 0.0
    speed_reliable: bool = True
    state: str | None = None
    heading: float | None = None
    altitude: float | None = None
    distance_km: float = 0.0
    segment: int | None = None
    curvature: float | None = None  # of the mapped track at this position, 1/km
    adjusted: bool = False  # lat, lon were moved onto the mapped track

    def to_dict(self) -> dict:
        radius = None if self.curvature is None else radius_of(self.curvature)
        return {**asdict(self), **bend_fields(radius)}


# a segment only ever moves up this list (or to GPS_UNRELIABLE), so colours do not flicker
SEVERITY = (Health.PENDING, Health.NORMAL, Health.ELEVATED, Health.ANOMALOUS)


@dataclass
class TrackSegment:
    id: int
    path: list[list[float]]  # [[lat, lon], ...] for the map
    windows: int = 0
    scored: int = 0  # windows judged by the model
    anomalous: int = 0
    alerts: int = 0
    serious_alerts: int = 0
    disturbed: int = 0  # windows not judged because the sensor was moved
    reasons: dict[str, int] = field(default_factory=dict)  # why windows were flagged
    rms_sum: float = 0.0
    rms_max: float = 0.0
    speed_sum: float = 0.0
    curvatures: list[float] = field(default_factory=list, repr=False)  # of the mapped track, 1/km
    gps_speed_kmh: float | None = None  # average from entry to exit, set when the train leaves
    gps_unreliable: bool = False  # the positions in this segment cannot be trusted
    gps_problem: str | None = None  # why not
    location_uncertain: bool = False  # next to an unreliable segment
    closed: bool = False  # the train has left: the share of unusual seconds is final
    breaks: list[int] = field(default_factory=list, repr=False)  # path indexes after a gap
    state: Health = Health.PENDING
    version: int = field(default=0, repr=False)  # for sending only changes to the dashboard

    def add_window(
        self, rms: float, speed_kmh: float, flagged: bool | None, cause: str | None = None
    ) -> None:
        """`flagged` is None when the model did not judge the window."""
        if cause:
            self.reasons[cause] = self.reasons.get(cause, 0) + 1
        self.windows += 1
        self.rms_sum += rms
        self.rms_max = max(self.rms_max, rms)
        self.speed_sum += speed_kmh
        if flagged is not None:
            self.scored += 1
            self.anomalous += int(flagged)
        self._update()

    def add_alert(self) -> None:
        self.alerts += 1
        self._update()

    def add_serious_alert(self) -> None:
        """One of the segment's alerts went on: it is now a serious one."""
        self.serious_alerts += 1
        self._update()

    def mark_gps_unreliable(self, problem: str = "positions jump") -> None:
        self.gps_unreliable = True
        self.gps_problem = self.gps_problem or problem
        self._update()

    def close(self) -> None:
        """The train has left the segment."""
        self.closed = True
        self._update()

    def _update(self) -> None:
        new = self._health()
        if new is not Health.GPS_UNRELIABLE and SEVERITY.index(new) < SEVERITY.index(self.state):
            return
        self.state = new

    def _health(self) -> Health:
        if self.gps_unreliable:
            return Health.GPS_UNRELIABLE
        enough = self.scored >= MIN_SCORED_WINDOWS
        # while the train is inside, the share swings with every second, so only alarms count
        rate = self.anomalous / max(self.scored, 1) if self.closed else 0.0
        # orange and red mean the same for a segment as for the alarm circles on it
        if self.serious_alerts or (enough and rate >= ANOMALOUS_RATE and self.anomalous >= 2):
            return Health.ANOMALOUS
        # an alert counts however long the train spent here: at low speed the share is diluted
        if self.alerts or (enough and rate >= ELEVATED_RATE and self.anomalous >= 1):
            return Health.ELEVATED
        return Health.NORMAL if enough else Health.PENDING

    @property
    def radius_m(self) -> float | None:
        """Radius of the segment's tighter part on the mapped track. None while too little of it
        is matched, or when the positions cannot be trusted. Infinite for a straight line."""
        if self.gps_unreliable or len(self.curvatures) < BEND_MIN_POINTS:
            return None
        ordered = sorted(self.curvatures)
        return radius_of(ordered[int(BEND_QUANTILE * (len(ordered) - 1))])

    @property
    def bend(self) -> str | None:
        return bend_level(self.radius_m)

    def break_path(self) -> None:
        """The next path point is not joined to the one before it."""
        if self.path:
            self.breaks.append(len(self.path))

    def path_parts(self) -> list[list[list[float]]]:
        """The path as unbroken lines."""
        edges = [0, *self.breaks, len(self.path)]
        parts = [self.path[a:b] for a, b in zip(edges[:-1], edges[1:], strict=True)]
        return [part for part in parts if len(part) > 1]

    def to_dict(self) -> dict:
        n = max(self.windows, 1)
        return {
            "id": self.id,
            "state": self.state,
            "n": self.windows,
            "n_scored": self.scored,
            "n_anom": self.anomalous,
            "alerts": self.alerts,
            "n_disturbed": self.disturbed,
            "reasons": dict(self.reasons),
            "rms_mean": round(self.rms_sum / n, 1),
            "rms_max": round(self.rms_max, 1),
            "speed_kmh": round(self.speed_sum / n, 1),
            "gps_speed_kmh": None if self.gps_speed_kmh is None else round(self.gps_speed_kmh),
            "location_uncertain": self.location_uncertain,
            "gps_problem": self.gps_problem,
            **bend_fields(self.radius_m),
            "path": self.path_parts(),
        }
