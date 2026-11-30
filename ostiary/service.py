"""Single-writer coordinator. No await between a transition and its durable commit."""

import time
from collections.abc import Callable
from uuid import uuid4

from .config import Config
from .core.state import Event, State, siren_remaining, transition
from .core.zones import Policy, zone_state
from .health import Health, health_step
from .presence import Presence
from .store import Notice, Store


class Alarm:
    def __init__(self, config: Config, store: Store, clock: Callable[[], float] = time.time):
        self.config = config
        self.store = store
        self.clock = clock
        self.policy = Policy(
            zones=tuple(sensor.zone() for sensor in config.sensors),
            exit_delay=config.exit_delay,
            escalation_delay=config.escalation_delay,
            siren_duration=config.siren.duration,
        )
        snapshot = store.load()
        self.state = State.model_validate(snapshot["state"]) if snapshot else State()
        self.health = Health.model_validate(snapshot["health"]) if snapshot else Health()
        self.links = {"mqtt": False, "coordinator": False}
        self.presence = Presence(config.presence)
        self.apply(Event(kind="link_down"), "system", "startup", health_args={"startup": True})

    def status(self) -> dict:
        now = self.clock()
        return {
            "ok": True,
            "phase": self.state.phase,
            "mode": self.state.mode,
            "bypass": self.state.bypass,
            "deadline": self.state.deadline,
            "incident_id": self.state.incident_id,
            "incident_at": self.state.incident_at,
            "acknowledged": self.state.acknowledged,
            "siren_until": self.state.siren_until,
            "siren_enabled": self.config.siren.bench_verified,
            "zones": {
                z.name: zone_state(z, self.state.readings.get(z.name), now)
                for z in self.policy.zones
            },
            "links": self.links.copy(),
        }

    def remaining(self) -> int:
        return siren_remaining(self.state, self.clock())

    def apply(
        self,
        event: Event,
        source: str,
        actor: str,
        *,
        nonce: str | None = None,
        health_args: dict | None = None,
    ) -> dict:
        now = self.clock()
        previous = self.state
        denied = event.kind == "arm" and not all(self.links.values())
        effective = Event(kind="tick") if denied else event
        result = transition(previous, effective, self.policy, now, uuid4().hex)
        error = result.detail
        if denied:
            missing = [
                f"{z.name} ({zone_state(z, previous.readings.get(z.name), now)})"
                for z in self.policy.zones
                if z.active(event.mode)
                and zone_state(z, previous.readings.get(z.name), now) != "closed"
            ]
            error = "Sensing connection unavailable" + (
                ": " + ", ".join(missing) if missing else ""
            )
        state = result.state
        health, notices = health_step(
            self.health,
            self.policy,
            now,
            low_battery=self.config.low_battery,
            **(health_args or {}),
        )
        for item in result.notices:
            notices.append(
                Notice(
                    item.kind,
                    item.message,
                    item.incident_id,
                    zone=item.zone,
                    incident_at=item.incident_at,
                )
            )
        if (
            event.kind != "tick"
            or health_args
            or state != previous
            or health != self.health
            or notices
            or error
            or nonce
        ):
            detail = f"{previous.phase} -> {state.phase}"
            if event.zone:
                detail += f"; zone={event.zone}"
            if event.kind == "arm":
                detail += f"; mode={event.mode}; bypass={','.join(event.bypass)}"
            if error:
                detail += f"; {error}"
            if notices:
                detail += "; " + "; ".join(n.message for n in notices)
            committed = self.store.commit(
                {"state": state.model_dump(mode="json"), "health": health.model_dump(mode="json")},
                at=now,
                event=event.kind,
                detail=detail,
                source=source,
                actor=actor,
                notices=notices,
                nonce=nonce,
            )
            if not committed:
                return {"ok": False, "phase": previous.phase, "error": "replayed command"}
            self.state, self.health = state, health
        return {"ok": not bool(error), "phase": state.phase, **({"error": error} if error else {})}

    def tick(self):
        now = self.clock()
        if self.presence.should_arm(now) and self.state.phase == "disarmed":
            self.apply(
                Event(kind="arm", mode=self.config.presence.mode), "presence", "local_zigbee"
            )
        else:
            self.apply(Event(kind="tick"), "timer", "clock")

    async def command(self, request: dict, source: str, actor: str) -> dict:
        if request["op"] == "status":
            self.apply(Event(kind="tick"), "timer", "clock")
            return self.status()
        event = Event(
            kind=request["op"], mode=request.get("mode"), bypass=request.get("bypass", ())
        )
        return self.apply(event, source, actor)

    async def acknowledge(self, incident_id: str) -> bool:
        return self.apply(Event(kind="ack", incident_id=incident_id), "ntfy", "ack_token")["ok"]

    async def rejected(self, reason: str):
        self.store.audit(self.clock(), "ntfy", "unknown", "ack_rejected", reason)

    async def mqtt_arm(self, mode: str, bypass: tuple[str, ...], nonce: str, expires: int):
        if self.clock() >= expires:
            self.store.audit(self.clock(), "mqtt", "mqtt-controller", "arm_expired")
            return
        self.apply(
            Event(kind="arm", mode=mode, bypass=bypass), "mqtt", "mqtt-controller", nonce=nonce
        )

    async def link(self, name: str, up: bool):
        self.links[name] = up
        if not up:
            self.presence.reset()
        self.apply(
            Event(kind="tick" if up else "link_down"),
            "transport",
            name,
            health_args={"link": name, "up": up},
        )

    async def report(
        self,
        zone: str,
        opened: bool | None,
        online: bool | None,
        battery: int | None,
        seen_at: float | None,
    ):
        if zone.startswith("presence/"):
            device = zone.removeprefix("presence/")
            if online is False:
                self.presence.offline(device)
            elif opened is not None and seen_at is not None:
                self.presence.report(device, opened, seen_at, self.clock())
            return
        if online is not None:
            self.apply(Event(kind="online" if online else "offline", zone=zone), "zigbee", zone)
        else:
            event = (
                Event(
                    kind="report",
                    zone=zone,
                    value="open" if opened else "closed",
                    reported_at=seen_at,
                )
                if opened is not None
                else Event(kind="tick")
            )
            self.apply(
                event,
                "zigbee",
                zone,
                health_args={
                    "zone": zone,
                    "reported_at": seen_at,
                    "battery": battery,
                },
            )
