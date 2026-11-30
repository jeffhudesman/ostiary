"""The deterministic alarm policy. Times are UTC seconds; callers supply new IDs."""

from math import floor, isfinite
from typing import Literal

from pydantic import Field

from .zones import Mode, Model, Policy, Position, Reading, Zone, blocking_zones, zone_state

IncidentCause = Literal["activation", "supervision"]
Phase = Literal["disarmed", "exit_delay", "armed_home", "armed_away", "entry_delay", "triggered"]


class ClearedAlarm(Model):
    zone: str | None
    cause: IncidentCause | None
    disarmed_at: float


class State(Model):
    phase: Phase = "disarmed"
    mode: Mode | None = None
    bypass: tuple[str, ...] = ()
    deadline: float | None = None
    entry_zone: str | None = None
    incident_id: str | None = None
    incident_at: float | None = None
    incident_zone: str | None = None
    incident_cause: IncidentCause | None = None
    last_alarm: ClearedAlarm | None = None
    siren_until: float | None = None
    siren_expired: bool = False
    escalation_at: float | None = None
    acknowledged: bool = False
    escalated: bool = False
    readings: dict[str, Reading] = Field(default_factory=dict)
    unknown: tuple[str, ...] = ()
    last_at: float | None = None


class Event(Model):
    kind: Literal["arm", "disarm", "report", "offline", "online", "link_down", "tick", "ack"]
    mode: Mode | None = None
    bypass: tuple[str, ...] = ()
    zone: str | None = None
    value: Position | None = None
    reported_at: float | None = None
    incident_id: str | None = None


class Notice(Model):
    kind: Literal["alarm", "escalation", "supervision", "arm_failed"]
    message: str
    incident_cause: IncidentCause | None = None
    incident_at: float | None = None
    incident_id: str | None = None
    zone: str | None = None


class Result(Model):
    state: State
    notices: tuple[Notice, ...] = ()
    accepted: bool = True
    detail: str = ""


def siren_remaining(state: State, now: float) -> int:
    if (
        state.phase != "triggered"
        or state.siren_expired
        or state.siren_until is None
        or (state.last_at is not None and now < state.last_at)
    ):
        return 0
    # Device command accepts whole seconds. Rounding up could exceed the hard cutoff.
    return max(0, floor(state.siren_until - now))


def _blockers(state: State, policy: Policy, now: float) -> str:
    blocked = blocking_zones(policy.zones, state.readings, state.mode, state.bypass, now)
    return ", ".join(f"{name} ({position})" for name, position in blocked.items())


def _trigger(
    state: State,
    policy: Policy,
    incident: str,
    at: float,
    zone: str,
    cause: IncidentCause,
    notices: list[Notice],
) -> State:
    notices.append(
        Notice(
            kind="alarm",
            message=f"Alarm: {zone}",
            incident_id=incident,
            incident_at=at,
            zone=zone,
            incident_cause=cause,
        )
    )
    return state.model_copy(
        update={
            "phase": "triggered",
            "deadline": None,
            "entry_zone": None,
            "incident_id": incident,
            "incident_at": at,
            "incident_zone": zone,
            "incident_cause": cause,
            "last_alarm": None,
            "siren_until": at + policy.siren_duration,
            "escalation_at": at + policy.escalation_delay,
            "unknown": (),
        }
    )


def _timers(
    state: State,
    policy: Policy,
    now: float,
    incident: str,
    notices: list[Notice],
    rollback: bool = False,
) -> State:
    deadline = state.deadline
    if deadline is not None and (now >= deadline or rollback):
        if state.phase == "exit_delay":
            blocked = _blockers(state, policy, now)
            if blocked or rollback:
                reason = "clock moved backwards" if rollback else blocked
                notices.append(Notice(kind="arm_failed", message=f"Arming failed: {reason}"))
                return State(readings=state.readings)
            phase = "armed_home" if state.mode == "home" else "armed_away"
            state = state.model_copy(update={"phase": phase, "deadline": None})
        elif state.phase == "entry_delay":
            assert state.entry_zone is not None
            # A long outage cannot buy a fresh siren interval after an overdue entry.
            at = min(now, deadline)
            state = _trigger(state, policy, incident, at, state.entry_zone, "activation", notices)
    if state.phase == "triggered":
        if state.siren_until is not None and (now >= state.siren_until or rollback):
            state = state.model_copy(update={"siren_expired": True})
        if (
            state.escalation_at is not None
            and not state.escalated
            and not state.acknowledged
            and (now >= state.escalation_at or rollback)
        ):
            notices.append(
                Notice(
                    kind="escalation",
                    message=f"Unacknowledged: {state.incident_zone}",
                    incident_id=state.incident_id,
                    incident_at=state.incident_at,
                    incident_cause=state.incident_cause,
                    zone=state.incident_zone,
                )
            )
            state = state.model_copy(update={"escalated": True})
    return state


def _arm(state: State, event: Event, policy: Policy, now: float) -> tuple[State, str]:
    if state.phase != "disarmed" or event.mode is None:
        return state, "Arming requires a disarmed system and a home or away mode"
    eligible = {z.name for z in policy.zones if z.active(event.mode) and z.kind != "24h"}
    invalid = set(event.bypass) - eligible
    if invalid:
        return state, "Cannot bypass: " + ", ".join(sorted(invalid))
    candidate = state.model_copy(
        update={
            "mode": event.mode,
            "last_alarm": None,
            "bypass": tuple(sorted(set(event.bypass))),
            "phase": "exit_delay",
            "deadline": now + policy.exit_delay,
        }
    )
    blocked = _blockers(candidate, policy, now)
    return (state, f"Cannot arm: {blocked}") if blocked else (candidate, "")


def _sensor(
    state: State,
    event: Event,
    zone: Zone,
    policy: Policy,
    now: float,
    incident: str,
    notices: list[Notice],
) -> tuple[State, str]:
    previous = state.readings.get(zone.name)
    if event.kind == "online":
        # Availability does not make an old contact position fresh.
        if previous is None or not previous.confirmed_offline:
            return state, ""
        reading = previous.model_copy(update={"confirmed_offline": False})
        return state.model_copy(update={"readings": {**state.readings, zone.name: reading}}), ""
    if event.kind == "offline":
        previous = previous or Reading(value=None, reported_at=now)
        reading = previous.model_copy(
            update={"offline": True, "offline_since": now, "confirmed_offline": True}
        )
    else:
        at = now if event.reported_at is None else event.reported_at
        if (
            event.value is None
            or at > now
            or now - at > zone.freshness
            or (previous is not None and at < previous.reported_at)
            or (
                previous is not None
                and previous.offline_since is not None
                and at < previous.offline_since
            )
        ):
            return state, "Missing position or stale/future report"
        reading = Reading(value=event.value, reported_at=at)
    state = state.model_copy(update={"readings": {**state.readings, zone.name: reading}})
    if (
        zone_state(zone, reading, now) != "open"
        or zone_state(zone, previous, now) == "open"
        or zone.name in state.bypass
        or state.phase == "triggered"
    ):
        return state, ""
    if zone.kind == "24h":
        return _trigger(state, policy, incident, now, zone.name, "activation", notices), ""
    if state.phase in ("disarmed", "exit_delay") or not zone.active(state.mode):
        return state, ""
    if state.phase == "entry_delay" and zone.kind in ("entry", "interior"):
        return state, ""
    if zone.kind == "entry":
        return state.model_copy(
            update={
                "phase": "entry_delay",
                "entry_zone": zone.name,
                "deadline": now + zone.entry_delay,
            }
        ), ""
    return _trigger(state, policy, incident, now, zone.name, "activation", notices), ""


def _supervise(
    state: State, policy: Policy, now: float, incident: str, notices: list[Notice]
) -> State:
    if state.phase not in ("armed_home", "armed_away", "entry_delay"):
        return state
    missing = [
        z
        for z in policy.zones
        if z.active(state.mode)
        and z.name not in state.bypass
        and zone_state(z, state.readings.get(z.name), now) == "unknown"
    ]
    for zone in missing:
        if zone.name not in state.unknown:
            notices.append(
                Notice(kind="supervision", message=f"Unknown: {zone.name}", zone=zone.name)
            )
            if zone.trigger_on_unknown:
                return _trigger(state, policy, incident, now, zone.name, "supervision", notices)
    return state.model_copy(update={"unknown": tuple(z.name for z in missing)})


def transition(state: State, event: Event, policy: Policy, now: float, incident_id: str) -> Result:
    if not isfinite(now) or not incident_id:
        raise ValueError("a finite timestamp and a candidate incident ID are required")
    before = state
    notices: list[Notice] = []
    rollback = state.last_at is not None and now < state.last_at
    if rollback:
        state = state.model_copy(update={"readings": {}, "last_alarm": None})
        notices.append(Notice(kind="supervision", message="Clock moved backwards; recheck sensors"))
    if event.kind == "link_down":
        # Withdraw cached positions before a simultaneous exit-deadline readiness check.
        readings = {
            name: reading.model_copy(
                update={"offline": True, "offline_since": now, "confirmed_offline": False}
            )
            for name, reading in state.readings.items()
        }
        state = state.model_copy(update={"readings": readings})
    # Expiry wins a tie with any external input, including a disarm or acknowledge.
    state = _timers(state, policy, now, incident_id, notices, rollback)
    error = ""
    if event.kind == "arm":
        state, error = _arm(state, event, policy, now)
    elif event.kind == "disarm":
        last_alarm = state.last_alarm
        if state.phase == "triggered":
            last_alarm = ClearedAlarm(
                zone=state.incident_zone, cause=state.incident_cause, disarmed_at=now
            )
        state = State(readings=state.readings, last_at=state.last_at, last_alarm=last_alarm)
    elif event.kind == "ack":
        if (
            state.phase != "triggered"
            or state.incident_id != event.incident_id
            or state.acknowledged
        ):
            error = "Stale or replayed acknowledgement"
        else:
            state = state.model_copy(update={"acknowledged": True})
    elif event.kind in ("report", "offline", "online"):
        zone = next((z for z in policy.zones if z.name == event.zone), None)
        if zone is None:
            error = "Unknown zone"
        else:
            state, error = _sensor(state, event, zone, policy, now, incident_id, notices)
    state = _timers(state, policy, now, incident_id, notices)  # Includes zero-length delays.
    state = _supervise(state, policy, now, incident_id, notices)
    # Persist time while a deadline matters so a backward jump cannot extend it.
    timed = state.deadline is not None or (
        state.phase == "triggered"
        and (not state.siren_expired or (not state.acknowledged and not state.escalated))
    )
    if state != before or timed or rollback:
        state = state.model_copy(update={"last_at": now})
    return Result(state=state, accepted=not error, detail=error, notices=tuple(notices))
