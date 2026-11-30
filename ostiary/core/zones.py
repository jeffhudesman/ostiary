"""Zone configuration and interpretation of the most recent position report."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Position = Literal["open", "closed"]
ZoneState = Literal["open", "closed", "unknown"]
Mode = Literal["home", "away"]


class Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class Zone(Model):
    name: str = Field(min_length=1)
    kind: Literal["entry", "instant", "interior", "24h"]
    freshness: int = Field(gt=0)
    entry_delay: int = Field(default=30, ge=0)
    trigger_on_unknown: bool = False

    def active(self, mode: Mode | None) -> bool:
        return self.kind == "24h" or (
            mode is not None and (mode == "away" or self.kind != "interior")
        )


class Policy(Model):
    zones: tuple[Zone, ...] = Field(min_length=1)
    exit_delay: int = Field(default=30, ge=0)
    siren_duration: int = Field(default=120, gt=0, le=65535)
    escalation_delay: int = Field(default=120, gt=0)

    @model_validator(mode="after")
    def unique_names(self) -> Self:
        if len({zone.name for zone in self.zones}) != len(self.zones):
            raise ValueError("zone names must be unique")
        return self


class Reading(Model):
    value: Position | None
    reported_at: float
    offline: bool = False
    offline_since: float | None = None
    # Transport loss also invalidates readings; only a device availability event confirms offline.
    confirmed_offline: bool = False


def zone_state(zone: Zone, reading: Reading | None, now: float) -> ZoneState:
    if reading is None or reading.value is None or reading.offline:
        return "unknown"
    age = now - reading.reported_at
    return reading.value if 0 <= age <= zone.freshness else "unknown"


def blocking_zones(
    zones: tuple[Zone, ...],
    readings: dict[str, Reading],
    mode: Mode | None,
    bypass: tuple[str, ...],
    now: float,
) -> dict[str, ZoneState]:
    """Use the same active zones and freshness boundary for arming and live readiness."""
    return {
        z.name: position
        for z in zones
        if z.active(mode)
        and z.name not in bypass
        and (position := zone_state(z, readings.get(z.name), now)) != "closed"
    }
