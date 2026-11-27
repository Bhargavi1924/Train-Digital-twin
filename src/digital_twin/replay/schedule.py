"""When each reading is due.

A reading with dataset time T is published at wall-clock  anchor_wall + (T - anchor_data) / speed.
Until the speed is changed the anchors are the start of the replay (t0 and T0). A speed change
moves both anchors to "now", so the replay continues from the same data time without jumping.
"""


class Schedule:
    def __init__(self, wall_start: float, data_start: float, speed: float) -> None:
        self._anchor_wall = wall_start
        self._anchor_data = data_start
        self.speed = speed

    def target(self, t: float) -> float:
        """Wall-clock time at which the reading with dataset time `t` is due."""
        return self._anchor_wall + (t - self._anchor_data) / self.speed

    def data_time(self, now: float) -> float:
        return self._anchor_data + (now - self._anchor_wall) * self.speed

    def set_speed(self, speed: float, now: float) -> None:
        self._anchor_data = self.data_time(now)
        self._anchor_wall = now
        self.speed = speed
