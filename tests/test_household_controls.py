"""Door station behavior through the daemon, including a failed exit and loss of MQTT."""

import json

import pytest

from ostiary.config import Config
from ostiary.io.local import _operator_request
from ostiary.service import Alarm
from ostiary.store import Store


async def test_household_keypad_cycle_and_recovery(tmp_path):
    cfg = Config.model_validate(
        {
            "sensors": [
                {
                    "name": "entry",
                    "device": "door1",
                    "kind": "entry",
                    "label": "Kitchen door",
                    "property": "contact",
                    "model": "Aqara",
                    "report_interval": 600,
                    "margin": 20,
                }
            ],
            "keypad": {"enabled": True},
            "database": tmp_path / "alarm.db",
            "exit_delay": 3,
            "notify": {
                "topic": "first",
                "escalation_topic": "other",
                "ack_url": "https://pi.test/ack",
                "base_url": "http://localhost:2586",
            },
        }
    )
    now = [1000.0]

    def open_alarm():
        store = Store(cfg.database)
        return store, Alarm(cfg, store, lambda: now[0])

    store, alarm = open_alarm()

    async def pad(op, **fields):
        return await alarm.command({"op": op, **fields}, "keypad", "door-keypad")

    try:
        await alarm.link("mqtt", True)
        await alarm.link("coordinator", True)
        await alarm.report("entry", False, None, None, now[0])
        assert not (await pad("arm", mode="away"))["ok"]
        assert not (await pad("set_pin", pin="123456"))["ok"]
        assert (await alarm.command({"op": "set_pin", "pin": "039182"}, "cli", "uid:42"))["ok"]
        # A keypad with a disconnected display/buzzer cannot silently arm the house.
        assert not (await pad("arm", mode="away"))["ok"]
        alarm.keypad_connection(True)
        assert (await pad("arm", mode="away"))["phase"] == "exit_delay"
        now[0] += 1
        await alarm.report("entry", True, None, 10, now[0])
        now[0] += 3
        alarm.tick()
        assert (
            alarm.state.phase == "disarmed"
            and "Kitchen door: open" in alarm.status()["arm_failure"]
        )
        assert "Kitchen door" in (await pad("arm", mode="home"))["message"]
        await alarm.report("entry", False, None, 10, now[0])
        assert (await pad("arm", mode="home"))["ok"]
        now[0] += 4
        alarm.tick()
        assert alarm.state.phase == "armed_home" and not alarm.status()["arm_failure"]
        assert not (await pad("disarm"))["ok"]
        await alarm.link("mqtt", False)
    finally:
        store.close()

    store, alarm = open_alarm()
    try:
        assert alarm.status()["phase"] == "armed_home"
        assert not (await pad("keypad_disarm", pin="012345"))["ok"]
        assert (await pad("keypad_disarm", pin="039182"))["phase"] == "disarmed"
    finally:
        store.close()


def test_operator_protocol_keeps_internal_keypad_and_hardware_identity_private():
    for body in (
        {"op": "keypad_disarm", "pin": "1234"},
        {"op": "disarm", "source": "keypad"},
        {"op": "set_pin", "actor": "admin"},
    ):
        with pytest.raises(ValueError):
            _operator_request(json.dumps(body).encode())
