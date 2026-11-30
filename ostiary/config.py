"""Strict, local configuration. Secrets never enter the serialized alarm state."""

import os
import stat
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .core.zones import Zone
from .io.keypad import KeypadConfig
from .io.notify import NotifyConfig
from .presence import PresenceConfig


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


DeviceName = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class Sensor(Settings):
    name: DeviceName
    device: DeviceName
    label: str | None = Field(default=None, min_length=1, max_length=48)
    model: str = Field(min_length=1)
    kind: Literal["entry", "instant", "interior", "24h"]
    property: Literal["contact", "occupancy", "vibration", "tamper"]
    report_interval: int = Field(gt=0)
    margin: int = Field(ge=0)
    entry_delay: int = Field(default=30, gt=0)
    trigger_on_unknown: bool = False

    @property
    def display_name(self) -> str:
        return self.label or self.name.replace("_", " ")

    @property
    def freshness(self) -> int:
        return self.report_interval + self.margin

    def zone(self) -> Zone:
        return Zone(
            name=self.name,
            kind=self.kind,
            freshness=self.freshness,
            entry_delay=self.entry_delay,
            trigger_on_unknown=self.trigger_on_unknown,
        )


class Broker(Settings):
    host: Literal["localhost", "127.0.0.1", "::1"] = "127.0.0.1"
    port: int = Field(default=1883, ge=1, le=65535)
    username: str = Field(default="ostiary", min_length=1)


class Notifications(NotifyConfig):
    ack_port: int = Field(default=8391, ge=1, le=65535)


class Siren(Settings):
    device: DeviceName = "hall_siren"
    model: Literal["HEIMAN HS2WD-E"] = "HEIMAN HS2WD-E"
    bench_verified: bool = False
    duration: int = Field(default=90, ge=1, le=600)


class Config(Settings):
    sensors: tuple[Sensor, ...] = Field(min_length=1)
    notify: Notifications
    mqtt: Broker = Broker()
    siren: Siren = Siren()
    keypad: KeypadConfig = Field(default_factory=KeypadConfig)
    presence: PresenceConfig = Field(default_factory=PresenceConfig)
    database: Path = Path("/var/lib/ostiary/ostiary.sqlite3")
    socket: Path = Path("/run/ostiary/control.sock")
    button_pin: int | None = Field(default=None, ge=0, le=27)
    exit_delay: int = Field(default=45, gt=0)
    escalation_delay: int = Field(default=120, gt=0)
    low_battery: int = Field(default=20, gt=0, lt=100)

    @model_validator(mode="after")
    def unique_devices(self):
        names = [sensor.name for sensor in self.sensors]
        devices = [sensor.device for sensor in self.sensors]
        for group in (names, devices + list(self.presence.devices) + [self.siren.device]):
            if len(group) != len(set(group)):
                raise ValueError("zone names and device assignments must be unique")
        labels = [s.display_name.casefold() for s in self.sensors]
        if len(set(labels)) != len(labels) or any(
            not s.display_name.isprintable() or s.display_name.strip() != s.display_name
            for s in self.sensors
        ):
            raise ValueError("choose distinct, printable sensor labels")
        if self.keypad.enabled and (
            self.keypad.buzzer_pin in (2, 3, self.button_pin) or self.button_pin in (2, 3)
        ):
            raise ValueError("keypad buzzer, I2C and disarm button need separate GPIO pins")
        if "bridge" in devices + list(self.presence.devices) + [self.siren.device]:
            raise ValueError("bridge is reserved by Zigbee2MQTT")
        return self


def load(path: Path) -> Config:
    return Config.model_validate(yaml.safe_load(path.read_text()))


SECRET_NAMES = {"MQTT_PASSWORD", "NTFY_TOKEN", "ACK_HMAC_KEY", "MQTT_HMAC_KEY"}


def read_secrets(path: Path) -> dict[str, str]:
    """Plain NAME=value lines. Never expand shell syntax or echo invalid values."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
        info = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.geteuid()
        ):
            raise ValueError("secret file must be owned by the service user with mode 0600")
        result = {}
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep or key in result or key not in SECRET_NAMES or not value:
                raise ValueError("invalid or duplicate secret file entry")
            result[key] = value
    if missing := SECRET_NAMES - result.keys():
        raise ValueError("missing secrets: " + ", ".join(sorted(missing)))
    for key in ("ACK_HMAC_KEY", "MQTT_HMAC_KEY"):
        if len(result[key].encode()) < 32:
            raise ValueError(f"{key} needs at least 32 bytes")
    if result["ACK_HMAC_KEY"] == result["MQTT_HMAC_KEY"]:
        raise ValueError("use independent keys for MQTT and acknowledgement")
    return result
