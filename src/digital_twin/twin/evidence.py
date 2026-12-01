"""What an engineer needs to check an alarm: the vibration around it and the conditions."""

from collections.abc import Iterable

from ..config import EVIDENCE_S
from .entities import TrackSegment


class EvidenceStore:
    """Keeps the windows from EVIDENCE_S before to EVIDENCE_S after each alarm."""

    def __init__(self) -> None:
        self._records: dict[int, dict] = {}
        self._open: list[dict] = []  # records still waiting for the windows after their alarm

    def open(self, alert: dict, history: Iterable[dict], cabin: dict) -> None:
        """`history` ends with the window that raised the alarm."""
        t = alert["t"]
        record = {
            "t": t,
            "cabin": cabin,
            "windows": [w for w in history if t - w["t"] <= EVIDENCE_S],
        }
        self._records[alert["id"]] = record
        self._open.append(record)

    def add_window(self, window: dict) -> None:
        self._open = [r for r in self._open if window["t"] - r["t"] <= EVIDENCE_S]
        for record in self._open:
            record["windows"].append(window)

    def get(self, alert_id: int) -> dict | None:
        return self._records.get(alert_id)


def reliability_notes(
    segment: TrackSegment | None, windows: list[dict], drifting: bool
) -> list[str]:
    """Reasons to trust the judgement less, in plain words."""
    notes = []
    if segment is not None and segment.gps_unreliable:
        notes.append("GPS is unreliable in this section: the position cannot be trusted.")
    elif segment is not None and segment.location_uncertain:
        notes.append("Next to unreliable GPS: the position is uncertain.")
    disturbed = sum(w["disturbed"] for w in windows)
    if disturbed:
        notes.append(f"The sensor was moved during {disturbed} of these seconds: not judged.")
    unscored = sum(w["score"] is None and not w["disturbed"] for w in windows)
    if unscored:
        notes.append(f"{unscored} seconds were not judged (conditions unknown to the model).")
    if drifting:
        notes.append("Vibration has drifted from the training period: judge with more care.")
    return notes
