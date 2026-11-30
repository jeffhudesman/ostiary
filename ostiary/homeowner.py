"""Homeowner-facing status, using the same sensor readings as the arming decision."""

from .config import Sensor
from .core.zones import zone_state


def exercise(sensor: Sensor) -> str:
    if sensor.kind == "24h" or sensor.property == "tamper":
        return "Check mounting and power. Arrange a supervised test of this always-active input."
    return {
        "contact": "When disarmed, open and close it and check its status.",
        "occupancy": "When disarmed, walk in front of it, then leave the room until it clears.",
        "vibration": "When disarmed, follow its vibration test and wait for it to clear.",
    }[sensor.property]


def blockers(sensors, state, mode, bypass, now) -> str:
    problems = []
    for sensor in sensors:
        zone = sensor.zone()
        if not zone.active(mode) or zone.name in bypass:
            continue
        position = zone_state(zone, state.readings.get(zone.name), now)
        if position == "unknown":
            problems.append(f"{sensor.display_name}: state unknown")
        elif position == "open":
            description = "open" if sensor.property == "contact" else "active"
            problems.append(f"{sensor.display_name}: {description}")
    return "; ".join(problems)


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
