"""Optional departure detection. A departure requests ordinary arming once."""

import math
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class PresenceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    devices: tuple[str, ...] = ()
    grace: int = Field(default=300, gt=0)
    freshness: int = Field(default=900, gt=0)
    mode: Literal["home", "away"] = "away"

    @model_validator(mode="after")
    def check_devices(self) -> Self:
        if self.enabled and not self.devices:
            raise ValueError("enabled presence requires at least one presence device")
        if len(self.devices) != len(set(self.devices)):
            raise ValueError("duplicate presence device")
        if any(not d.strip() or any(c in d for c in "/+#\0") for d in self.devices):
            raise ValueError("presence device must be a single MQTT topic component")
        return self


class Presence:
    def __init__(self, config: PresenceConfig):
        self.config = config
        self.reset()

    def reset(self) -> None:
        """Require fresh occupancy after startup, reconnect, or a wall clock rollback."""
        self._last_now: float | None = None
        self._vacant_since: float | None = None
        self._occupied_this_cycle = False
        self._reports: dict[str, tuple[bool, float]] = {}
        self._newest: dict[str, float] = {}

    def _all_vacant(self, now: float) -> bool:
        return len(self._reports) == len(self.config.devices) and all(
            not occupied and 0 <= now - seen <= self.config.freshness
            for occupied, seen in self._reports.values()
        )

    def _advance(self, now: float) -> bool:
        if not self.config.enabled:
            return False
        if not math.isfinite(now):
            self.reset()
            return False
        if self._last_now is not None and now < self._last_now:
            self.reset()
        self._last_now = now
        if not self._all_vacant(now):
            self._vacant_since = None
        return True

    def report(self, device: str, occupied: bool, seen_at: float, now: float) -> None:
        if not self._advance(now) or device not in self.config.devices:
            return
        if not math.isfinite(seen_at) or not 0 <= now - seen_at <= self.config.freshness:
            return
        newest = self._newest.get(device, -math.inf)
        # Conflicting observations at the same timestamp favor a person being present.
        if seen_at < newest or (seen_at == newest and not occupied):
            return
        self._reports[device] = (occupied, seen_at)
        self._newest[device] = seen_at
        if occupied:
            self._occupied_this_cycle = True
            self._vacant_since = None
        elif self._occupied_this_cycle and self._all_vacant(now) and self._vacant_since is None:
            self._vacant_since = now

    def offline(self, device: str) -> None:
        if device in self.config.devices:
            self._reports.pop(device, None)
            self._vacant_since = None

    def should_arm(self, now: float) -> bool:
        """Consume a departure even when the normal arming decision later refuses it."""
        if not self._advance(now) or self._vacant_since is None:
            return False
        if now - self._vacant_since < self.config.grace:
            return False
        self._vacant_since = None
        self._occupied_this_cycle = False
        return True
