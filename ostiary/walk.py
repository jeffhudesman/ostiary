"""Guide a disarmed walk test using only position reports received during the session."""

import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, TypedDict

from .config import Sensor

DURATION = 10 * 60
SessionState = Literal["idle", "active", "passed", "cancelled", "expired", "stopped"]
Step = Literal["activate", "clear", "passed", "excluded"]


ClearSource = Literal["device_report", "converter_timeout"]


class StepView(TypedDict):
    zone: str
    property: str
    step: Step
    instruction: str
    active_at: float | None
    cleared_at: float | None
    clear_source: ClearSource | None


class WalkStatus(TypedDict, total=False):
    ok: bool
    error: str
    state: SessionState
    active: bool
    started_at: float | None
    expires_at: float | None
    reason: str
    steps: list[StepView]


_PROMPTS = {
    "contact": ("Open this door or window.", "Close it fully."),
    "occupancy": (
        "Walk across the motion sensor's field of view.",
        "Leave its field of view and wait for its occupancy timeout.",
    ),
    "vibration": (
        "Gently tap the protected surface.",
        "Stop moving the surface and wait for the vibration signal to clear.",
    ),
}


@dataclass
class Observation:
    sensor: Sensor
    active_at: float | None = None
    cleared_at: float | None = None
    last_report: float | None = None
    activation_received_at: float | None = None
    clear_source: ClearSource | None = None

    @property
    def excluded(self) -> bool:
        return self.sensor.kind == "24h" or self.sensor.property == "tamper"

    def view(self) -> StepView:
        step: Step
        if self.excluded:
            step, instruction = "excluded", "Leave this tamper or 24-hour sensor undisturbed."
        elif self.clear_source == "converter_timeout":
            step = "passed"
            instruction = "Motion was reported. The unchanged sensor timestamp indicates a Zigbee2MQTT timeout."
        elif self.cleared_at is not None:
            step, instruction = "passed", "Activation and return to normal were observed."
        elif self.active_at is not None:
            step, instruction = "clear", _PROMPTS[self.sensor.property][1]
        else:
            step, instruction = "activate", _PROMPTS[self.sensor.property][0]
        return StepView(
            zone=self.sensor.name,
            property=self.sensor.property,
            step=step,
            instruction=instruction,
            active_at=self.active_at,
            cleared_at=self.cleared_at,
            clear_source=self.clear_source,
        )


class WalkTest:
    def __init__(
        self,
        sensors: Sequence[Sensor],
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self._clock = clock
        self._monotonic = monotonic
        self._sensors = tuple(sensors)
        self._zones: dict[str, Observation] = {}
        self._state: SessionState = "idle"
        self._reason = ""
        self._start: float | None = None
        self._last_clock = 0.0
        self._deadline = 0.0

    def _check_time(self) -> None:
        if self._state != "active":
            return
        now = self._clock()
        assert self._start is not None
        if self._monotonic() >= self._deadline or now >= self._start + DURATION:
            self._state = "expired"
            self._reason = "The 10-minute test window ended. Start a new test to try again."
        elif now < self._last_clock:
            self.cancel("The clock moved backwards. Check the clock and start again.")
        self._last_clock = now

    @property
    def active(self) -> bool:
        self._check_time()
        return self._state == "active"

    def start(self, phase: str, links: Mapping[str, bool]) -> WalkStatus:
        if self.active:
            error = "A walk test is already active."
        elif phase != "disarmed":
            error = "Disarm the alarm before starting a walk test."
        elif not links.get("mqtt") or not links.get("coordinator"):
            error = "Restore the broker and coordinator connections before starting a walk test."
        elif all(s.kind == "24h" or s.property == "tamper" for s in self._sensors):
            error = "This system has no zones eligible for a disarmed walk test."
        else:
            self._zones = {s.name: Observation(s) for s in self._sensors}
            self._start = self._last_clock = self._clock()
            self._deadline = self._monotonic() + DURATION
            self._state, self._reason = "active", ""
            return self.status()
        return {**self.status(), "ok": False, "error": error}

    def status(self) -> WalkStatus:
        self._check_time()
        return WalkStatus(
            ok=True,
            state=self._state,
            active=self._state == "active",
            started_at=self._start,
            expires_at=self._start + DURATION if self._start is not None else None,
            reason=self._reason,
            steps=[o.view() for o in self._zones.values()],
        )

    def stop(self) -> WalkStatus:
        if self.active:
            self._state, self._reason = "stopped", "Stopped by operator."
        return self.status()

    def cancel(self, reason: str) -> None:
        if self._state == "active":
            self._state, self._reason = "cancelled", reason

    def reconcile(self, phase: str, links: Mapping[str, bool]) -> None:
        if not self.active:
            return
        if phase != "disarmed":
            self.cancel("Alarm left the disarmed state. Check the alarm before testing again.")
        elif not links.get("mqtt") or not links.get("coordinator"):
            self.cancel("Sensing connection lost. Restore it and start a new test.")

    def report(self, zone: str, opened: bool | None, reported_at: float | None) -> None:
        """Observe an accepted live report. The MQTT ingress separately rejects retained data."""
        if not self.active or type(opened) is not bool or reported_at is None:
            return
        observation = self._zones.get(zone)
        if observation is None or observation.excluded or observation.cleared_at is not None:
            return
        assert self._start is not None
        received_at = self._clock()
        age = received_at - reported_at
        if (
            not math.isfinite(reported_at)
            or reported_at <= self._start
            or not 0 <= age <= observation.sensor.freshness
            or (observation.last_report is not None and reported_at < observation.last_report)
        ):
            return
        same_stamp = reported_at == observation.last_report
        # A Zigbee2MQTT occupancy timeout can retain the last radio timestamp.
        # Keep its later receipt time in the walk evidence only.
        if same_stamp and (
            opened
            or observation.sensor.property != "occupancy"
            or observation.activation_received_at is None
            or received_at <= observation.activation_received_at
        ):
            return
        observation.last_report = reported_at
        if opened:
            observation.activation_received_at = received_at
            if observation.active_at is None:
                observation.active_at = reported_at
        elif observation.active_at is not None:
            observation.clear_source = "converter_timeout" if same_stamp else "device_report"
            observation.cleared_at = received_at if same_stamp else reported_at
            if all(item.excluded or item.cleared_at is not None for item in self._zones.values()):
                self._state = "passed"
                self._reason = "Observed activation and return to normal for every testable zone."
