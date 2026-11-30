"""Household timeline entries derived from the committed alarm decisions."""

from collections.abc import Mapping

from .config import Sensor
from .core.state import Event, Result, State

VIA = {
    "cli": "the local CLI",
    "gpio": "the disarm button",
    "keypad": "the keypad",
    "mqtt": "the MQTT controller",
    "ntfy": "the notification",
    "presence": "presence auto-arm",
}


def transition_entries(
    before: State,
    result: Result,
    event: Event,
    now: float,
    source: str,
    sensors: Mapping[str, Sensor],
    refusal: str,
    arm_failure: str | None,
) -> list[tuple[float, str]]:
    after = result.state
    via = VIA.get(source, "the local service")
    events: list[tuple[float, str]] = []
    # Timers run before inputs. A late disarm, for example, can both record an
    # overdue alarm at its original deadline and clear it in one transaction.
    failed = any(n.kind == "arm_failed" for n in result.notices)
    if failed:
        events.append((now, arm_failure or "Did not arm at the end of the exit countdown."))
    elif before.phase == "exit_delay" and before.deadline is not None and before.deadline <= now:
        events.append((before.deadline, f"Armed in {(before.mode or 'away').title()} mode."))

    sensor = sensors.get(event.zone) if event.zone is not None else None
    entry_started = before.phase != "entry_delay" and after.phase == "entry_delay"
    due_entry = (
        before.phase == "entry_delay"
        and before.deadline is not None
        and (before.deadline <= now or (before.last_at is not None and before.last_at > now))
    )
    alarms = [n for n in result.notices if n.kind == "alarm"]
    if (
        sensor
        and event.value == "open"
        and result.accepted
        and not due_entry
        and (entry_started or any(n.zone == event.zone for n in alarms))
    ):
        mode = before.mode or after.mode
        context = f" in {mode.title()} mode" if mode else " while disarmed"
        if (
            mode
            and before.phase == "exit_delay"
            and before.deadline is not None
            and now < before.deadline
        ):
            context = f" while arming in {mode.title()} mode"
        change = "opened" if sensor.property == "contact" else "activated"
        message = f"{sensor.display_name} {change}{context}."
        if entry_started:
            message += " Entry countdown started."
        events.append((now, message))

    for notice in alarms:
        cause = sensors.get(notice.zone) if notice.zone is not None else None
        if cause and any(n.kind == "supervision" and n.zone == cause.name for n in result.notices):
            message = f"Alarm triggered: {cause.display_name} state unknown."
        else:
            message = f"Alarm triggered: {cause.display_name}." if cause else "Alarm triggered."
        at = notice.incident_at if notice.incident_at is not None else now
        events.append((at, message))
    if any(n.kind == "escalation" for n in result.notices):
        events.append((now, "No acknowledgement. Notification queued for the second contact."))

    if event.kind == "arm":
        if refusal:
            # Bypass validation may contain caller-supplied names. Use a fixed
            # explanation instead of copying arbitrary command content to history.
            reason = "Cannot bypass that zone." if refusal.startswith("Cannot bypass:") else refusal
            events.append((now, f"Arm request refused via {via}. {reason}"))
        elif event.mode is not None:
            action = "Armed" if after.phase in ("armed_home", "armed_away") else "Arming"
            message = f"{action} in {event.mode.title()} mode via {via}."
            if after.bypass:
                labels = ", ".join(sensors[z].display_name for z in after.bypass)
                message += f" Bypassed for this cycle: {labels}."
            events.append((now, message))
    elif event.kind == "disarm" and before.phase != "disarmed" and not failed:
        events.append((now, f"Disarmed via {via}."))
    elif event.kind == "ack" and result.accepted:
        events.append((now, f"Alarm acknowledged via {via}."))
    return events
