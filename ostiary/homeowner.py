"""Homeowner-facing status, using the same sensor readings as the arming decision."""

from .config import Sensor
from .core.zones import blocking_zones


def exercise(sensor: Sensor) -> str:
    if sensor.kind == "24h" or sensor.property == "tamper":
        return "Check mounting and power. Arrange a supervised test of this always-active input."
    return {
        "contact": "When disarmed, open and close it and check its status.",
        "occupancy": "When disarmed, walk in front of it, then leave the room until it clears.",
        "vibration": "When disarmed, follow its vibration test and wait for it to clear.",
    }[sensor.property]


def _zone_problems(sensors, blocked, state, now):
    problems = []
    for name, position in blocked.items():
        sensor = sensors[name]
        label = sensor.display_name
        reading = state.readings.get(name)
        if position == "open":
            reason = "open" if sensor.property == "contact" else "active"
            action = f"Close {label}." if reason == "open" else f"Wait for {label} to clear."
            if sensor.kind == "24h" or sensor.property == "tamper":
                action = f"Check {label} and its mounting."
        elif reading is not None and reading.confirmed_offline:
            reason, action = "offline", f"{label} offline. Check its power and connection."
        else:
            stale = (
                reading is not None
                and not reading.offline
                and now - reading.reported_at > sensor.freshness
            )
            reason = "stale" if stale else "unconfirmed"
            action = f"{label}: {'report overdue' if stale else 'state unknown'}. " + exercise(
                sensor
            )
        problems.append(
            {
                "zone": name,
                "label": label,
                "state": "unknown" if reason in ("stale", "unconfirmed") else reason,
                "reason": reason,
                "action": action,
            }
        )
    return problems


def blockers(sensors, state, mode, bypass, now) -> str:
    blocked = blocking_zones(tuple(s.zone() for s in sensors), state.readings, mode, bypass, now)
    problems = _zone_problems({s.name: s for s in sensors}, blocked, state, now)
    return "; ".join(
        f"{p['label']}: {p['state'] if p['state'] != 'unknown' else 'state unknown'}"
        for p in problems
    )


def readiness(sensors, zones, state, now, *, links, walk, keypad, pin, online):
    """Read-only no-bypass prediction. Report console and door-station readiness separately."""
    gate = ""
    if walk:
        gate = "Walk test active. Finish or stop the test."
    elif not links.get("mqtt"):
        gate = "Sensing offline. Check the broker and Pi."
    elif not links.get("coordinator"):
        gate = "Coordinator offline. Check its power and network."
    elif state.last_at is not None and now < state.last_at:
        gate = "Clock changed. Wait for fresh sensor reports."
    keypad_gate = ""
    if not keypad:
        keypad_gate = "Door station disabled."
    elif not pin:
        keypad_gate = "PIN not set. Ask your installer to set the keypad PIN."
    elif not online:
        keypad_gate = "Door station offline. Check the keypad, display and buzzer."

    modes = {}
    for mode in ("home", "away"):
        blocked = blocking_zones(zones, state.readings, mode, (), now)
        problems = _zone_problems(sensors, blocked, state, now)
        sensor_message = " ".join(p["action"] for p in problems)
        reason = gate or sensor_message
        modes[mode] = {
            "ready": not reason,
            "keypad_ready": not (reason or keypad_gate),
            "blockers": problems,
            "message": reason or "Ready.",
            "keypad_message": gate or keypad_gate or sensor_message or "Ready.",
        }
    field = "keypad_message" if keypad else "message"
    home, away = modes["home"][field], modes["away"][field]
    if home == away:
        summary = "Home and Away ready." if home == "Ready." else f"Home and Away blocked. {home}"
    else:
        summary = " ".join(
            f"{mode.title()} ready."
            if message == "Ready."
            else f"{mode.title()} blocked. {message}"
            for mode, message in (("home", home), ("away", away))
        )
    return modes, summary


def maintenance(config, status, health) -> list[str]:
    actions = []
    if not status["links"]["mqtt"]:
        actions.append("The local broker is offline. Check the Pi power and Mosquitto service.")
    elif not status["links"]["coordinator"]:
        actions.append("The Zigbee coordinator is offline. Check its power, PoE switch and cable.")
    if config.keypad.enabled:
        if not status["keypad_online"]:
            actions.append(
                "The door keypad is offline. Check its USB, display and buzzer connections."
            )
        if not status["pin_configured"]:
            actions.append("Set the household keypad PIN with ostiary set-pin.")
    for sensor in config.sensors:
        name = sensor.display_name
        if sensor.name in health.low:
            actions.append(
                f"{name}: low battery. Replace it with the marked type. {exercise(sensor)}"
            )
        if sensor.name in health.silent or status["zones"][sensor.name] == "unknown":
            actions.append(f"{name}: sensor state unconfirmed. {exercise(sensor)}")
        elif status["zones"][sensor.name] == "open" and sensor.property == "contact":
            actions.append(f"{name}: open. Close it before arming, then check its status.")
    if not config.siren.bench_verified:
        actions.append(
            "The siren is disabled. Complete the physical cutoff check before enabling it."
        )
    return actions
