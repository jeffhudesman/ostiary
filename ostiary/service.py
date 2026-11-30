"""Single-writer coordinator. No await between a transition and its durable commit."""

import time
from collections.abc import Callable
from uuid import uuid4

from . import contact_test
from .commissioning import commission_record
from .config import Config
from .core.state import Event, IncidentCause, State, siren_remaining, transition
from .core.zones import Policy, zone_state
from .health import Health, health_step
from .history import transition_entries
from .homeowner import blockers, exercise, maintenance, readiness
from .pin import PinService
from .presence import Presence
from .store import HISTORY_DEFAULT, HISTORY_MAX, Notice, Store
from .walk import WalkTest

ALARM_RECAP_SECONDS = 15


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
        self.walk = WalkTest(config.sensors, clock)
        self.pins = PinService(store, clock)
        self.keypad_online = False
        self.arm_failure = snapshot.get("arm_failure") if snapshot else None
        self.sensors = {s.name: s for s in config.sensors}
        self.labels = {s.name: s.display_name for s in config.sensors}
        self.apply(Event(kind="link_down"), "system", "startup", health_args={"startup": True})

    def _alarm_cause(self, zone: str | None, cause: IncidentCause | None) -> str:
        sensor = self.sensors.get(zone) if zone else None
        if sensor is None:
            return "Trigger details unavailable."
        if cause == "supervision":
            return f"{sensor.display_name} stopped reporting."
        if cause == "activation":
            action = {
                "contact": "opened",
                "occupancy": "detected motion",
                "vibration": "detected vibration",
                "tamper": "reported tamper",
            }[sensor.property]
            return f"{sensor.display_name} {action}."
        # Older snapshots identify the zone without recording why it triggered.
        return f"{sensor.display_name} triggered the alarm."

    def status(self) -> dict:
        now = self.clock()
        pin = self.pins.configured()
        cause = None
        last_cause = None
        modes = {}
        ready = ""
        if self.state.phase == "triggered":
            cause = self._alarm_cause(self.state.incident_zone, self.state.incident_cause)
        elif self.state.phase == "disarmed":
            last = self.state.last_alarm
            if last and 0 <= now - last.disarmed_at < ALARM_RECAP_SECONDS:
                last_cause = self._alarm_cause(last.zone, last.cause)
            modes, ready = readiness(
                self.sensors,
                self.policy.zones,
                self.state,
                now,
                links=self.links,
                walk=self.walk.active,
                keypad=self.config.keypad.enabled,
                pin=pin,
                online=self.keypad_online,
            )
            if self.arm_failure:
                ready += " Last exit: " + self.arm_failure
        bypass_labels = [self.labels.get(name, name) for name in self.state.bypass]
        messages = {
            "disarmed": ready,
            "exit_delay": "Arming. Close the entry door before the countdown ends.",
            "armed_home": "Armed at home."
            if bypass_labels
            else "Armed at home. Interior motion is allowed.",
            "armed_away": "Armed away."
            if bypass_labels
            else "Armed away. Doors, windows and interior zones are monitored.",
            "entry_delay": "Enter your PIN and press Enter to disarm.",
            "triggered": f"Alarm active. {cause} Enter your PIN and press Enter to disarm.",
        }
        return {
            "ok": True,
            "pin_configured": pin,
            "readiness": modes,
            "bypass_labels": bypass_labels,
            "keypad_online": self.keypad_online,
            "arm_failure": self.arm_failure,
            "alarm_cause": cause,
            "last_alarm_cause": last_cause,
            "zone_labels": self.labels,
            "homeowner_message": messages[self.state.phase]
            + (" Bypassed: " + ", ".join(bypass_labels) + "." if bypass_labels else ""),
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
        walk_denied = event.kind == "arm" and self.walk.active
        denied = event.kind == "arm" and (walk_denied or not all(self.links.values()))
        effective = Event(kind="tick") if denied else event
        result = transition(previous, effective, self.policy, now, uuid4().hex)
        error = result.detail
        if walk_denied:
            error = "Walk test active. Finish it or run ostiary walk stop before arming."
        elif denied:
            missing = blockers(self.config.sensors, previous, event.mode, event.bypass, now)
            error = "Sensing connection unavailable" + (". " + missing if missing else "")
        state = result.state
        health, notices = health_step(
            self.health,
            self.policy,
            now,
            low_battery=self.config.low_battery,
            sensors=self.sensors,
            **(health_args or {}),
        )
        arm_failure = self.arm_failure
        if event.kind == "disarm" or (event.kind == "arm" and not error):
            arm_failure = None
        for item in result.notices:
            message = item.message
            if item.kind == "arm_failed":
                cause = blockers(self.config.sensors, state, previous.mode, previous.bypass, now)
                arm_failure = "Did not arm. " + (cause + ". Try again." if cause else item.message)
                message = arm_failure
            elif item.kind == "supervision" and item.zone in self.sensors:
                sensor = self.sensors[item.zone]
                message = f"{sensor.display_name}: state unknown. {exercise(sensor)}"
            notices.append(
                Notice(
                    item.kind,
                    message,
                    item.incident_id,
                    zone=self.labels.get(item.zone, item.zone),
                    incident_at=item.incident_at,
                )
            )
        refusal = error
        if event.kind == "arm" and error.startswith("Cannot arm:"):
            refusal = "Cannot arm. " + blockers(
                self.config.sensors, state, event.mode, event.bypass, now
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
            history = transition_entries(
                previous, result, event, now, source, self.sensors, refusal, arm_failure
            )
            committed = self.store.commit(
                {
                    "state": state.model_dump(mode="json"),
                    "health": health.model_dump(mode="json"),
                    "arm_failure": arm_failure,
                },
                at=now,
                event=event.kind,
                detail=detail,
                source=source,
                actor=actor,
                notices=notices,
                nonce=nonce,
                history=history,
            )
            if not committed:
                return {"ok": False, "phase": previous.phase, "error": "replayed command"}
            self.state, self.health, self.arm_failure = state, health, arm_failure
        self.walk.reconcile(state.phase, self.links)
        reply = {"ok": not bool(error), "phase": state.phase}
        if error:
            reply.update(error=error, message=refusal)
        return reply

    def tick(self):
        now = self.clock()
        if (
            not self.walk.active
            and self.presence.should_arm(now)
            and self.state.phase == "disarmed"
        ):
            self.apply(
                Event(kind="arm", mode=self.config.presence.mode), "presence", "local_zigbee"
            )
        else:
            self.apply(Event(kind="tick"), "timer", "clock")

    async def command(self, request: dict, source: str, actor: str) -> dict:
        op = request["op"]
        if op == "status":
            if source != "keypad":
                self.apply(Event(kind="tick"), "timer", "clock")
            return self.status()
        if op == "keypad_disarm" and source == "keypad":
            if not await self.pins.verify(request["pin"], actor=actor):
                seconds = self.pins.retry_after()
                message = (
                    f"Too many attempts. Try again in {seconds}s." if seconds else "PIN incorrect."
                )
                return {"ok": False, "message": message}
            return self.apply(Event(kind="disarm"), source, actor)
        if op == "arm" and source == "keypad":
            reason = ""
            if not self.pins.configured():
                reason = "Set the household PIN before arming at the keypad."
            elif not self.keypad_online:
                reason = "Entry station not ready. Check the display and buzzer."
            if reason:
                at = self.clock()
                self.store.audit(
                    at,
                    source,
                    actor,
                    "arm_refused",
                    reason,
                    history=[(at, f"Arm request refused via the keypad. {reason}")],
                )
                return {"ok": False, "message": reason}
        if op not in {"arm", "disarm"}:
            if source != "cli":
                return {"ok": False, "error": "Operator access required"}
            return await self.operator(request, actor)
        if source == "keypad" and op == "disarm":
            return {"ok": False, "error": "PIN required"}
        event = Event(
            kind=request["op"], mode=request.get("mode"), bypass=request.get("bypass", ())
        )
        return self.apply(event, source, actor)

    async def operator(self, request: dict, actor: str) -> dict:
        op = request["op"]
        if op == "history":
            limit = request.get("limit", HISTORY_DEFAULT)
            if type(limit) is not int or not 1 <= limit <= HISTORY_MAX:
                return {"ok": False, "error": f"History limit must be between 1 and {HISTORY_MAX}."}
            return {"ok": True, "events": self.store.history(limit)}
        if op == "set_pin":
            try:
                await self.pins.set(request["pin"], actor=actor)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "message": "Household keypad PIN saved."}
        if op.startswith("walk_"):
            self.apply(Event(kind="tick"), "timer", "clock")
            if op == "walk_start":
                result = self.walk.start(self.state.phase, self.links)
                if result["ok"]:
                    self.presence.reset()
            elif op == "walk_stop":
                result = self.walk.stop()
            else:
                result = self.walk.status()
            if op != "walk_status":
                self.store.audit(self.clock(), "cli", actor, op, result["state"])
            for step in result["steps"]:
                step["label"] = self.labels[step["zone"]]
            return result
        if op == "doctor":
            status = self.status()
            return {**status, "actions": maintenance(self.config, status, self.health)}
        if op == "contacts_start":
            if self.state.phase != "disarmed":
                return {"ok": False, "error": "Disarm before starting a contact test."}
            return {"ok": True, **contact_test.start(self.store, self.clock(), actor=actor)}
        if op == "contacts_status":
            return {"ok": True, **contact_test.status(self.store, self.clock())}
        if op == "commission_record":
            try:
                return commission_record(
                    self.config.database,
                    actor=actor,
                    **{k: v for k, v in request.items() if k != "op"},
                )
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
        return {"ok": False, "error": "Unknown operator command"}

    async def confirm_contact(self, run_id: str, contact: str) -> bool:
        return contact_test.confirm(self.store, run_id, contact, self.clock())

    def keypad_connection(self, online: bool) -> None:
        self.keypad_online = online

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
            if self.walk.active:
                return
            device = zone.removeprefix("presence/")
            if online is False:
                self.presence.offline(device)
            elif opened is not None and seen_at is not None:
                self.presence.report(device, opened, seen_at, self.clock())
            return
        if online is not None:
            if online is False and zone in self.sensors:
                self.walk.cancel(f"{self.labels[zone]} went offline. Restore it and start again.")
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
            result = self.apply(
                event,
                "zigbee",
                zone,
                health_args={
                    "zone": zone,
                    "reported_at": seen_at,
                    "battery": battery,
                },
            )
            if result["ok"] and opened is not None:
                self.walk.report(zone, opened, seen_at)
