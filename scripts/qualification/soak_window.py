"""A sampled quiet window also requires no intervening durable work."""
from dataclasses import dataclass


@dataclass
class ZeroWorkWindow:
    maximum_sample_gap: float = 90.0
    zero_since: float | None = None
    previous_sample: float | None = None
    previous_activity: str | None = None

    def observe(self, *, complete: bool, activity: str | None, now: float) -> int:
        gap = self.previous_sample is not None and now - self.previous_sample > self.maximum_sample_gap
        changed = activity != self.previous_activity
        if not complete:
            self.zero_since = None
        elif self.zero_since is None or gap or changed:
            self.zero_since = now
        self.previous_sample, self.previous_activity = now, activity
        return 0 if self.zero_since is None else int(now - self.zero_since)

    def failed_observation(self) -> None:
        self.zero_since = None
        self.previous_sample = None

