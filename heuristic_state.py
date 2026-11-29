"""Persistence for explicitly configured experimental heuristic states."""

import math
from fuse_features import STEP_SECONDS


class PersistentState:
    def __init__(self):
        self.reset()

    def reset(self):
        self.confirmed = "uncertain"
        self.pending = None
        self.count = 0
        self.previous_end = None

    def update(self, proposed, end, required, valid=True):
        consecutive = self.previous_end is None or math.isclose(
            end - self.previous_end, STEP_SECONDS, rel_tol=0, abs_tol=1e-6,
        )
        if not valid or not consecutive or proposed == "uncertain":
            self.reset()
        if not valid or proposed == "uncertain":
            return "uncertain", self.snapshot()
        self.count = self.count + 1 if self.pending == proposed else 1
        self.pending, self.previous_end = proposed, end
        if self.count >= required:
            self.confirmed = proposed
        state = self.confirmed
        return state, self.snapshot()

    def snapshot(self):
        return {"confirmed": self.confirmed, "pending": self.pending,
                "consecutive_windows": self.count, "previous_end_pc_s": self.previous_end}
