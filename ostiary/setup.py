"""Prepare an operator-reviewed configuration and commission an installed daemon."""

import os
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import yaml
from pydantic import ValidationError

from .config import Config, Notifications, Sensor

# Each preset identifies hardware, not a measured sensor interval.
DOOR = {
    "device": "front_door",
    "label": "Front door",
    "model": "Aqara MCCGQ11LM",
    "kind": "entry",
    "property": "contact",
}
MOTION = {
    "device": "hall_motion",
    "label": "Hall motion",
    "model": "Aqara RTCGQ14LM",
    "kind": "interior",
    "property": "occupancy",
}
Ask = Callable[[str], str]
Say = Callable[[str], None]


def _text(ask: Ask, prompt: str, default: str = "") -> str:
    while True:
        answer = ask(f"{prompt}" + (f" [{default}]" if default else "") + ": ").strip()
        if answer or default:
            return answer or default


def _choice(ask: Ask, prompt: str, choices: tuple[str, ...], default: str) -> str:
    while True:
        answer = _text(ask, f"{prompt} ({'/'.join(choices)})", default).lower()
        if choices == ("yes", "no"):
            answer = {"y": "yes", "n": "no"}.get(answer, answer)
        if answer in choices:
            return answer


def _integer(ask: Ask, field: str, default: int | None, minimum: int) -> int:
    while True:
        answer = _text(
            ask, f"{field} (integer ≥ {minimum})", str(default) if default is not None else ""
        )
        if answer.isascii() and answer.isdigit() and len(answer) <= 9 and int(answer) >= minimum:
            return int(answer)


def _sensor(ask: Ask, say: Say, preset: dict, reserved: set[str], used: set[str]) -> dict:
    data = preset.copy()
    while True:
        device = _text(ask, "Paired Zigbee2MQTT device name", data.get("device", ""))
        zone = _text(ask, "Stable alarm zone ID", data.get("name", device))
        if device in reserved or zone in used:
            say("That device or zone is already assigned. Enter a unique name.")
            continue
        data.update(
            device=device,
            name=zone,
            label=_text(ask, "Homeowner-facing label", data.get("label") or zone),
            model=_text(ask, "Hardware model", data.get("model", "")),
            property=_choice(
                ask,
                "Reported property",
                ("contact", "occupancy", "vibration", "tamper"),
                data.get("property", "contact"),
            ),
            kind=_choice(
                ask,
                "Alarm rule",
                ("entry", "instant", "interior", "24h"),
                data.get("kind", "entry"),
            ),
        )
        if data["kind"] == "entry":
            data["entry_delay"] = _integer(
                ask, "Entry delay in seconds", data.get("entry_delay", 30), 1
            )
        data["report_interval"] = _integer(
            ask,
            "Longest measured routine report interval in seconds",
            data.get("report_interval"),
            1,
        )
        data["margin"] = _integer(
            ask,
            "Additional freshness margin in seconds",
            data.get("margin", max(1, data["report_interval"] // 2)),
            0,
        )
        try:
            Sensor.model_validate(data)
        except ValidationError as error:
            say(_errors(error))
            continue
        return data


def _errors(error: ValidationError) -> str:
    return "\n".join(
        f"{'.'.join(map(str, item['loc']))}: {item['msg']}"
        for item in error.errors(include_input=False, include_context=False)
    )


def _write_new(path: Path, text: str) -> None:
    # Link a finished private file into place. An existing file, even a symlink,
    # always wins, including if another installer saves during the prompts.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent) as draft:
        draft.write(text)
        draft.flush()
        os.fsync(draft.fileno())
        os.link(draft.name, path)


def configure(
    output: Path, existing: Path | None = None, *, ask: Ask = input, say: Say = print
) -> int:
    try:
        if os.path.lexists(output):
            say(f"Choose a new output path; {output} already exists.")
            return 1
        if not output.parent.is_dir():
            say(f"The output directory does not exist: {output.parent}")
            return 1
        data = yaml.safe_load(existing.read_text()) if existing else {}
        if existing:
            Config.model_validate(data)
        say(
            "Pair one device at a time using Zigbee2MQTT. Match the physical sensor to its "
            "device name, then close pairing. Open and close it or move and wait for clear. "
            "Measure routine reporting through a quiet period before setting its freshness window."
        )
        sensors = []
        reserved = {
            "bridge",
            data.get("siren", {}).get("device", "hall_siren"),
            *data.get("presence", {}).get("devices", []),
        }
        used: set[str] = set()
        if existing:
            presets = data["sensors"]
        else:
            presets = [DOOR]
            if (
                _choice(ask, "Include the reference hallway motion sensor", ("yes", "no"), "yes")
                == "yes"
            ):
                presets.append(MOTION)
        for index, preset in enumerate(presets):
            say(f"Sensor {index + 1}: {preset.get('label') or preset['device']}")
            edit = not existing or _choice(ask, "Edit this sensor", ("yes", "no"), "no") == "yes"
            sensor = _sensor(ask, say, preset, reserved, used) if edit else preset
            sensors.append(sensor)
            reserved.add(sensor["device"])
            used.add(sensor["name"])
        while _choice(ask, "Add another sensor", ("yes", "no"), "no") == "yes":
            sensor = _sensor(ask, say, {}, reserved, used)
            sensors.append(sensor)
            reserved.add(sensor["device"])
            used.add(sensor["name"])
        data["sensors"] = sensors
        notify = dict(data.get("notify", {}))
        say("Use separate ntfy topics and subscriptions for the two contacts.")
        while True:
            notify["base_url"] = _text(
                ask, "ntfy server URL", notify.get("base_url", "http://127.0.0.1:2586")
            )
            notify["topic"] = _text(
                ask, "Primary contact topic", notify.get("topic", "ostiary-primary")
            )
            notify["escalation_topic"] = _text(
                ask, "Secondary contact topic", notify.get("escalation_topic", "ostiary-secondary")
            )
            notify["ack_url"] = _text(
                ask, "HTTPS Tailscale Serve URL ending in /ack", notify.get("ack_url", "")
            )
            try:
                Notifications.model_validate(notify)
            except ValidationError as error:
                say(_errors(error))
                # An invalid URL could contain credentials. Do not print it as the next default.
                for problem in error.errors(include_input=False, include_context=False):
                    if problem["loc"] and problem["loc"][0] in {"base_url", "ack_url"}:
                        notify.pop(problem["loc"][0], None)
                continue
            break
        data["notify"] = notify
        keypad = dict(data.get("keypad", {}))
        if (
            _choice(
                ask,
                "Enable the installed USB keypad, OLED and buzzer",
                ("yes", "no"),
                "yes" if keypad.get("enabled") else "no",
            )
            == "yes"
        ):
            say(
                "Provision the dedicated input device, I²C, buzzer, and local PIN per deploy/keypad.md."
            )
            keypad["enabled"] = True
            keypad["device"] = _text(
                ask,
                "Dedicated keypad device path",
                keypad.get("device", "/dev/input/ostiary-keypad"),
            )
            data["keypad"] = keypad
        elif keypad:
            data["keypad"] = {**keypad, "enabled": False}
        validated = Config.model_validate(data)
        say("Review the proposed configuration:")
        preview = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        say(preview)
        if _choice(ask, f"Save this configuration to {output}", ("yes", "no"), "no") != "yes":
            say("Setup cancelled.")
            return 1
        _write_new(output, preview)
        say(
            f"Saved {len(validated.sensors)} sensor(s) to {output}. Follow deploy/setup.md to "
            "install the reviewed file, configure broker permissions and start Ostiary. "
            "Then run ostiary commission."
        )
        return 0
    except (KeyboardInterrupt, EOFError):
        say("Setup cancelled.")
        return 1
    except ValidationError as error:
        say(_errors(error))
        return 1
    except (OSError, yaml.YAMLError) as error:
        say(f"Could not prepare configuration: {error}")
        return 1


def _render_walk(result: dict) -> str:
    lines = [f"Sensor walk: {result['state']}"]
    for step in result["steps"]:
        lines.append(f"  {step.get('label') or step['zone']} — {step['instruction']}")
    if result.get("reason"):
        lines.append(result["reason"])
    return "\n".join(lines)


def _render_contacts(result: dict) -> str:
    labels = {
        "queued": "waiting for ntfy; check the server, publisher token and topic permissions",
        "received_by_ntfy": "accepted by ntfy; open the subscription and tap Confirm test on Tailscale",
        "confirmed": "confirmed by the recipient",
    }
    lines = [f"Delivery test: {result['state']}"]
    for name, state in result["contacts"].items():
        lines.append(f"  {name.capitalize()} contact — {labels[state]}")
    return "\n".join(lines)


def commission(
    request: Callable[[dict], dict],
    *,
    ask: Ask = input,
    say: Say = print,
    watch_seconds: float = 90,
) -> int:
    """Watch bounded, resumable operator checks; only daemon observations establish a pass."""

    def call(op: str) -> dict:
        result = request({"op": op})
        if not result.get("ok"):
            raise ValueError(result.get("error", "request refused by the alarm"))
        return result

    try:
        walk = call("walk_status")
        contacts = call("contacts_status")
        if not walk["active"]:
            say(f"Previous sensor walk: {walk['state']}. The alarm must be disarmed for a walk.")
            if _choice(ask, "Start a fresh sensor walk", ("yes", "no"), "yes") == "yes":
                # Contacts can be checked even when a device blocks the walk.
                attempt = request({"op": "walk_start"})
                if not attempt.get("ok"):
                    say(f"Walk could not start: {attempt.get('error', 'request refused')}")
                    walk = {**walk, "state": "blocked"}
                else:
                    walk = attempt
        if contacts["state"] != "pending":
            say(f"Previous two-contact delivery test: {contacts['state']}.")
            if (
                _choice(ask, "Send a fresh test push to both contacts", ("yes", "no"), "yes")
                == "yes"
            ):
                contacts = call("contacts_start")
        if walk["active"] or contacts["state"] == "pending":
            say(
                "Follow each sensor instruction. Both recipients should tap Confirm test on their "
                "own notifications. Watching live for up to "
                f"{watch_seconds:g} seconds. Ctrl+C leaves the checks running until their deadlines."
            )
        end = time.monotonic() + watch_seconds
        previous = ("", "")
        while True:
            current = (_render_walk(walk), _render_contacts(contacts))
            for old, new in zip(previous, current, strict=True):
                if old != new:
                    say(new)
            previous = current
            if not walk["active"] and contacts["state"] != "pending":
                break
            remaining = end - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(1, remaining))
            if walk["active"]:
                walk = call("walk_status")
            if contacts["state"] == "pending":
                contacts = call("contacts_status")
        if walk["state"] == "passed" and contacts["contacts"] == {
            "primary": "confirmed",
            "secondary": "confirmed",
        }:
            say(
                "The daemon observed the sensor walk and both recipients confirmed delivery. "
                "Record the results and complete the hardware checks in tests/physical/README.md."
            )
            return 0
        say(
            "Commissioning is incomplete. Run ostiary commission to continue an active test "
            "or start again after it expires."
        )
        return 1
    except (KeyboardInterrupt, EOFError):
        say("Paused. Run ostiary commission to view any active checks.")
        return 1
    except (OSError, ValueError) as error:
        say(f"Commissioning unavailable: {error}")
        return 1
