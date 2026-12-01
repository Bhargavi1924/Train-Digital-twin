"""Was the sensor itself being moved?

A train turns slowly, so the gyroscope of a sensor that stays put reads almost nothing. Large
rotation means something moved the sensor, and its vibration then says nothing about the track.
The window before and after is excluded too, so a window is released only once the next one is
known.
"""

from dataclasses import dataclass


@dataclass
class Judged[T]:
    item: T
    disturbed: bool


class DisturbanceFilter[T]:
    def __init__(self, limit: float | None) -> None:
        """`limit` is None when there is nothing to compare with (no trained model)."""
        self.limit = limit
        self._held: Judged[T] | None = None
        self._previous_moved = False

    def add(self, item: T, gyro_max: float) -> Judged[T] | None:
        """Returns the previous item, now that both its neighbours are known."""
        moved = self.limit is not None and gyro_max > self.limit
        released = self._held
        if released is not None:
            released.disturbed = released.disturbed or moved
        self._held = Judged(item, moved or self._previous_moved)
        self._previous_moved = moved
        return released

    def flush(self) -> Judged[T] | None:
        """The last item, which has no following window."""
        released, self._held = self._held, None
        return released
