"""Joining the separate per-sensor messages back into one sample."""


class Aligner:
    """Collects values with the same timestamp, e.g. accel_x + accel_y + accel_z."""

    def __init__(self, names: tuple[str, ...], max_pending: int = 2000) -> None:
        self._size = len(names)
        self._pending: dict[float, dict[str, float]] = {}
        self._max_pending = max_pending

    def add(self, name: str, t: float, value: float) -> dict[str, float] | None:
        """Returns the complete sample once every name has arrived for `t`."""
        slot = self._pending.get(t)
        if slot is None:
            slot = self._pending[t] = {}
            if len(self._pending) > self._max_pending:
                del self._pending[next(iter(self._pending))]
        slot[name] = value
        if len(slot) < self._size:
            return None
        del self._pending[t]
        return slot
