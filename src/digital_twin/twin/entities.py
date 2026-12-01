"""Entities of the representation model.

Train         position, speed, motion state, distance travelled, current track segment
TrackSegment  2 km piece of the route: vibration statistics, share of anomalous windows, health
Relations     Train --located_on--> TrackSegment --next--> TrackSegment
"""

from dataclasses import asdict, dataclass, field
from enum import StrEnum

from ..config import (
    ANOMALOUS_RATE,
    CURVE_BEARING_CHANGE_DEG,
    ELEVATED_RATE,
    MIN_SCORED_WINDOWS,
)
from ..processing.geo import bearing_deg


class Health(StrEnum):
    PENDING = "pending"
    NORMAL = "normal"
    ELEVATED = "elevated"
    ANOMALOUS = "anomalous"
    GPS_UNRELIABLE = "gps_unreliable"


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

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class TrackSegment:
    id: int
    path: list[list[float]]  # [[lat, lon], ...] for the map
    windows: int = 0
    scored: int = 0  # windows judged by the model
    anomalous: int = 0
    alerts: int = 0
    disturbed: int = 0  # windows not judged because the sensor was moved
    reasons: dict[str, int] = field(default_factory=dict)  # why windows were flagged
    rms_sum: float = 0.0
    rms_max: float = 0.0
    speed_sum: float = 0.0
    gps_speed_kmh: float | None = None  # average from entry to exit, set when the train leaves
    gps_unreliable: bool = False  # positions jumped across this segment
    location_uncertain: bool = False  # next to an unreliable segment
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
        self.state = self._health()

    def add_alert(self) -> None:
        self.alerts += 1
        self.state = self._health()

    def mark_gps_unreliable(self) -> None:
        self.gps_unreliable = True
        self.state = self._health()

    def _health(self) -> Health:
        if self.gps_unreliable:
            return Health.GPS_UNRELIABLE
        rate = self.anomalous / max(self.scored, 1)
        enough = self.scored >= MIN_SCORED_WINDOWS
        if enough and rate >= ANOMALOUS_RATE and self.anomalous >= 2:
            return Health.ANOMALOUS
        # an alert counts however long the train spent here: at low speed the share is diluted
        if self.alerts or (enough and rate >= ELEVATED_RATE and self.anomalous >= 1):
            return Health.ELEVATED
        return Health.NORMAL if enough else Health.PENDING

    @property
    def shape(self) -> str | None:
        """ "curve" or "straight", from the change of direction along the path.

        None while the path is too short, or when the positions cannot be trusted.
        """
        path = self.path
        if self.gps_unreliable or len(path) < 6:
            return None
        change = bearing_deg(*path[-3], *path[-1]) - bearing_deg(*path[0], *path[2])
        change = abs((change + 180) % 360 - 180)
        return "curve" if change > CURVE_BEARING_CHANGE_DEG else "straight"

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
            "shape": self.shape,
            "path": self.path,
        }
