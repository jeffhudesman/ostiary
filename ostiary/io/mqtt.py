"""Zigbee2MQTT transport. Only authenticated arm requests cross the command topic."""

import asyncio
import hashlib
import hmac
import json
import math
import re
import time
from collections.abc import Awaitable, Callable
from datetime import datetime

import aiomqtt

COMMAND = "ostiary/command"
BASE = "zigbee2mqtt"
NAME = re.compile(r"[\w. -]{1,100}")
NONCE = re.compile(r"[0-9a-f]{32}")
FIELDS = {"contact", "occupancy", "tamper", "vibration", "presence"}
MAX_PAYLOAD = 8192

Report = Callable[[str, bool | None, bool | None, int | None, float | None], Awaitable[None]]
Command = Callable[[str, tuple[str, ...], str, int], Awaitable[None]]
Link = Callable[[str, bool], Awaitable[None]]


def _mac(secret: bytes, fields: dict) -> str:
    body = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
    return hmac.new(secret, b"ostiary/command/v1\x00" + body, hashlib.sha256).hexdigest()


def sign_arm(secret: bytes, mode: str, bypass: tuple[str, ...], nonce: str, expires: int) -> bytes:
    """Sign one arm request. Use a new uuid4().hex and an expiry within 60 seconds."""
    fields = {
        "action": "arm",
        "mode": mode,
        "bypass": list(bypass),
        "nonce": nonce,
        "expires": expires,
    }
    return json.dumps({**fields, "mac": _mac(secret, fields)}).encode()


def _verified(data: dict, secret: bytes, now: float) -> bool:
    if set(data) != {"action", "mode", "bypass", "nonce", "expires", "mac"}:
        return False
    bypass = data["bypass"]
    return (
        data["action"] == "arm"
        and data["mode"] in ("home", "away")
        and isinstance(bypass, list)
        and len(bypass) <= 64
        and all(isinstance(item, str) and NAME.fullmatch(item) for item in bypass)
        and isinstance(data["nonce"], str)
        and NONCE.fullmatch(data["nonce"]) is not None
        and type(data["expires"]) is int
        and now < data["expires"] <= now + 60
        and isinstance(data["mac"], str)
        and re.fullmatch("[0-9a-f]{64}", data["mac"]) is not None
        and hmac.compare_digest(
            data["mac"], _mac(secret, {k: v for k, v in data.items() if k != "mac"})
        )
    )


def _seen_at(value: object, now: float) -> float | None:
    if value is None:
        return now
    try:
        if isinstance(value, str):
            date = datetime.fromisoformat(value)
            if date.tzinfo is None:
                return None
            stamp = date.timestamp()
        elif type(value) in (int, float):
            stamp = value / 1000 if value > 1e11 else float(value)
        else:
            return None
    except (ValueError, OverflowError, OSError):
        return None
    return stamp if math.isfinite(stamp) and 0 < stamp <= now else None


class MqttAdapter:
    def __init__(
        self,
        *,
        host: str,
        port: int,
        username: str,
        password: str,
        secret: bytes,
        sensors: dict[str, tuple[str, str]],
        siren: str | None,
        on_report: Report,
        on_command: Command,
        on_link: Link,
        siren_seconds: Callable[[], int],
        siren_incident: Callable[[], str | None] = lambda: None,
        clock: Callable[[], float] = time.time,
    ):
        names = [*sensors, *([siren] if siren else [])]
        if any(not NAME.fullmatch(name) or name == "bridge" for name in names):
            raise ValueError("invalid Zigbee2MQTT device name")
        if any(field not in FIELDS for _, field in sensors.values()):
            raise ValueError("unsupported sensor property")
        self.host, self.port = host, port
        self.username, self.password, self.secret = username, password, secret
        self.sensors, self.siren = dict(sensors), siren
        self.on_report, self.on_command, self.on_link = on_report, on_command, on_link
        self.siren_seconds, self.siren_incident = siren_seconds, siren_incident
        self.clock = clock
        self.client: aiomqtt.Client | None = None
        self.links: dict[str, bool] = {}
        self.siren_offline = False
        self.sent: tuple[bool, str | None] | None = None
        self.publish_lock = asyncio.Lock()

    async def _link(self, name: str, up: bool) -> None:
        if self.links.get(name) != up:
            self.links[name] = up
            await self.on_link(name, up)

    async def sync_siren(self) -> None:
        """Publish on desired state changes. Reconnect resets the last sent state."""
        async with self.publish_lock:
            while (
                self.siren
                and self.client
                and self.links.get("coordinator")
                and not self.siren_offline
            ):
                client = self.client
                seconds = max(0, min(65535, int(self.siren_seconds())))
                desired = (seconds > 0, self.siren_incident() if seconds else None)
                if desired == self.sent:
                    return
                command = {
                    "warning": {"mode": "emergency" if seconds else "stop", "duration": seconds}
                }
                try:
                    # Never queue a positive warning for later delivery to the bridge.
                    await client.publish(
                        f"{BASE}/{self.siren}/set",
                        json.dumps(command),
                        retain=False,
                        qos=0,
                        timeout=3,
                    )
                except aiomqtt.MqttError:
                    self.sent = None
                    return
                if client is not self.client:
                    return
                self.sent = desired
                # Re-evaluate after I/O: the deadline or even the incident may have changed.

    async def handle(self, topic: str, payload: bytes, retained: bool) -> None:
        if len(payload) > MAX_PAYLOAD:
            return
        try:
            data = json.loads(payload)
        except (ValueError, UnicodeError, RecursionError):
            return
        if not isinstance(data, dict):
            return
        now = self.clock()
        if topic == COMMAND:
            if not retained and _verified(data, self.secret, now):
                await self.on_command(
                    data["mode"], tuple(data["bypass"]), data["nonce"], data["expires"]
                )
            return
        if topic == f"{BASE}/bridge/state":
            if data.get("state") in ("online", "offline"):
                online = data["state"] == "online"
                # Even an online->online broadcast may be a Z2M restart.
                self.sent = None
                await self._link("coordinator", online)
                await self.sync_siren()
            return
        parts = topic.split("/")
        if parts[0] != BASE or len(parts) not in (2, 3):
            return
        device = parts[1]
        if len(parts) == 3:
            if parts[2] != "availability" or data.get("state") not in ("online", "offline"):
                return
            online = data["state"] == "online"
            if device == self.siren:
                self.siren_offline = not online
                self.sent = None
                await self.sync_siren()
            elif device in self.sensors:
                await self.on_report(self.sensors[device][0], None, online, None, None)
            return
        # A retained snapshot is never evidence of fresh physical activity.
        if retained or device not in self.sensors or not self.links.get("coordinator"):
            return
        zone, field = self.sensors[device]
        reading = data.get(field)
        opened = (not reading if field == "contact" else reading) if type(reading) is bool else None
        battery = data.get("battery")
        if type(battery) is not int or not 0 <= battery <= 100:
            battery = None
        stamp = _seen_at(data.get("last_seen"), now)
        if stamp is not None and (opened is not None or battery is not None):
            await self.on_report(zone, opened, None, battery, stamp)

    async def run(self) -> None:
        topics = [f"{BASE}/bridge/state", COMMAND]
        for device in self.sensors:
            topics.extend((f"{BASE}/{device}", f"{BASE}/{device}/availability"))
        if self.siren:
            topics.append(f"{BASE}/{self.siren}/availability")
        while True:
            try:
                async with aiomqtt.Client(
                    self.host,
                    self.port,
                    username=self.username,
                    password=self.password,
                    keepalive=15,
                    timeout=5,
                    max_queued_incoming_messages=1024,
                ) as client:
                    self.client = client
                    self.sent = None
                    await client.subscribe([(topic, 1) for topic in topics])
                    await self._link("mqtt", True)
                    async for message in client.messages:
                        if isinstance(message.payload, (bytes, bytearray)):
                            await self.handle(str(message.topic), message.payload, message.retain)
            except aiomqtt.MqttError:
                pass
            finally:
                self.client = None
                self.sent = None
            # Cancellation is a controlled daemon shutdown, not a broker outage.
            await self._link("mqtt", False)
            await self._link("coordinator", False)
            await asyncio.sleep(2)
