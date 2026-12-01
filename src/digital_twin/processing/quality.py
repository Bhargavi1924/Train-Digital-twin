"""Checks applied to every reading as it arrives.

The data is treated as unknown until received. A reading that fails a check is counted and
reported, never changed; it is just not used to derive state.
"""

import math
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum

from ..config import GAP_S, VALID_RANGE
from ..sensors import BY_NAME, PublishMode
from ..timeutil import parse_timestamp


class Issue(StrEnum):
    BAD_TIMESTAMP = "bad_timestamp"
    BAD_VALUE = "bad_value"
    OUT_OF_ORDER = "out_of_order"
    DUPLICATE_TIMESTAMP = "duplicate_timestamp"
    OUT_OF_RANGE = "out_of_range"
    GAP = "gap"
    LOST_MESSAGE = "lost_message"
    REDELIVERED = "redelivered"
    GPS_JUMP = "gps_jump"  # raised by the speed estimator
    OFF_TRACK = "off_track"  # raised by the twin: far from any mapped railway


# Issues that keep a reading out of the derived state.
UNUSABLE = frozenset(
    {
        Issue.BAD_TIMESTAMP,
        Issue.BAD_VALUE,
        Issue.OUT_OF_ORDER,
        Issue.DUPLICATE_TIMESTAMP,
        Issue.OUT_OF_RANGE,
        Issue.REDELIVERED,
    }
)


@dataclass
class Checked:
    t: float | None = None
    value: float | None = None
    issues: list[Issue] = field(default_factory=list)
    usable: bool = True


def _is_continuous(name: str) -> bool:
    """Sensors sent on change are legitimately silent while their value stays the same."""
    sensor = BY_NAME.get(name)
    return sensor is None or sensor.mode is PublishMode.EVERY_ROW


class QualityChecker:
    """Keeps per-sensor memory (last timestamp and sequence number) and issue counts."""

    def __init__(self) -> None:
        self.counts: dict[str, Counter] = {}
        self._last_t: dict[str, float] = {}
        self._last_seq: dict[str, int] = {}
        self._parsed: tuple[object, float] | None = None  # readings of one row share timestamps

    def record(self, name: str, issue: Issue, amount: int = 1) -> None:
        self.counts.setdefault(name, Counter())[issue] += amount

    def check(self, name: str, timestamp: object, value: object, seq: int | None = None) -> Checked:
        result = Checked()
        if seq is not None and self._check_sequence(name, seq, result):
            return result

        result.t = self._parse(timestamp)
        if result.t is None:
            self._flag(name, Issue.BAD_TIMESTAMP, result)

        is_number = isinstance(value, int | float) and not isinstance(value, bool)
        if is_number and math.isfinite(value):
            result.value = float(value)
            bounds = VALID_RANGE.get(name)
            if bounds and not bounds[0] <= result.value <= bounds[1]:
                self._flag(name, Issue.OUT_OF_RANGE, result)
        else:
            self._flag(name, Issue.BAD_VALUE, result)

        if result.t is not None:
            self._check_time(name, result)

        result.usable = UNUSABLE.isdisjoint(result.issues)
        return result

    def _flag(self, name: str, issue: Issue, result: Checked, amount: int = 1) -> None:
        result.issues.append(issue)
        self.record(name, issue, amount)

    def _check_sequence(self, name: str, seq: int, result: Checked) -> bool:
        """Detect lost and repeated MQTT messages. Returns True for a repeat."""
        last = self._last_seq.get(name)
        if last is not None:
            if seq <= last:
                self._flag(name, Issue.REDELIVERED, result)
                result.usable = False
                return True
            if seq > last + 1:
                self._flag(name, Issue.LOST_MESSAGE, result, seq - last - 1)
        self._last_seq[name] = seq
        return False

    def _parse(self, timestamp: object) -> float | None:
        if self._parsed and self._parsed[0] == timestamp:
            return self._parsed[1]
        try:
            t = parse_timestamp(timestamp)
        except (TypeError, ValueError):
            return None
        self._parsed = (timestamp, t)
        return t

    def _check_time(self, name: str, result: Checked) -> None:
        last = self._last_t.get(name)
        if last is not None:
            if result.t < last:
                self._flag(name, Issue.OUT_OF_ORDER, result)
                return
            if result.t == last:
                self._flag(name, Issue.DUPLICATE_TIMESTAMP, result)
            elif result.t - last > GAP_S and _is_continuous(name):
                self._flag(name, Issue.GAP, result)
        self._last_t[name] = result.t
