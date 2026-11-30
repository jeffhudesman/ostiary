"""What the entry station learns from the daemon during and after an alarm."""

from contextlib import closing

import pytest

from ostiary.config import Config
from ostiary.service import Alarm
from ostiary.store import Store


@pytest.fixture
def house(tmp_path):
    contact = {"model": "test contact", "property": "contact", "report_interval": 90, "margin": 10}
    config = Config.model_validate(
        {
            "database": tmp_path / "house.sqlite",
            "exit_delay": 1,
            "keypad": {"enabled": True},
            "sensors": [
                {
                    **contact,
                    "name": "entry",
                    "device": "d1",
                    "label": "Front door",
                    "kind": "entry",
                },
                {
                    **contact,
                    "name": "kitchen",
                    "device": "d2",
                    "label": "Kitchen window",
                    "kind": "instant",
                    "trigger_on_unknown": True,
                },
            ],
            "notify": {
                "topic": "first",
                "escalation_topic": "second",
                "base_url": "http://localhost:2586",
                "ack_url": "https://pi.example/ack",
            },
        }
    )
    return config, [1000.0]


async def arm_away(alarm, now):
    await alarm.link("mqtt", True)
    await alarm.link("coordinator", True)
    for zone in ("entry", "kitchen"):
        await alarm.report(zone, False, None, None, now[0])
    assert (await alarm.command({"op": "arm", "mode": "away"}, "cli", "operator"))["ok"]
    now[0] += 1
    alarm.tick()
    assert alarm.state.phase == "armed_away"


async def station_status(alarm):
    return await alarm.command({"op": "status"}, "keypad", "door-keypad")


async def test_instant_zone_during_entry_is_the_trigger_and_recap_survives_restart(house):
    config, now = house
    with closing(Store(config.database)) as store:
        alarm = Alarm(config, store, lambda: now[0])
        await arm_away(alarm, now)
        await alarm.command({"op": "set_pin", "pin": "0915"}, "cli", "operator")
        now[0] += 1
        await alarm.report("entry", True, None, None, now[0])
        assert (await station_status(alarm))["phase"] == "entry_delay"
        now[0] += 1
        await alarm.report("kitchen", True, None, None, now[0])
        status = await station_status(alarm)
        assert status["phase"] == "triggered" and status["alarm_cause"] == "Kitchen window opened."
        now[0] += 1
        await alarm.report("kitchen", False, None, None, now[0])
        await alarm.report("entry", False, None, None, now[0])
        await alarm.report("entry", True, None, None, now[0])
        assert await alarm.acknowledge(status["incident_id"])
        assert (await station_status(alarm))["alarm_cause"] == "Kitchen window opened."
        now[0] += 1
        assert (
            await alarm.command({"op": "keypad_disarm", "pin": "0915"}, "keypad", "door-keypad")
        )["phase"] == "disarmed"
        status = await station_status(alarm)
        assert (
            status["alarm_cause"] is None and status["last_alarm_cause"] == "Kitchen window opened."
        )

    now[0] += 14.75
    with closing(Store(config.database)) as store:
        restarted = Alarm(config, store, lambda: now[0])
        assert (await station_status(restarted))["last_alarm_cause"] == "Kitchen window opened."
        now[0] += 0.25
        assert (await station_status(restarted))["last_alarm_cause"] is None


async def test_sensor_recovery_cannot_change_supervision_cause_into_open_contact(house):
    config, now = house
    with closing(Store(config.database)) as store:
        alarm = Alarm(config, store, lambda: now[0])
        await arm_away(alarm, now)
        now[0] += 1
        await alarm.report("kitchen", None, False, None, None)
        assert alarm.state.phase == "triggered"
        now[0] += 1
        await alarm.report("kitchen", True, None, None, now[0])
        status = await station_status(alarm)
        assert status["zones"]["kitchen"] == "open"
        assert status["alarm_cause"] == "Kitchen window stopped reporting."
        assert (await alarm.command({"op": "disarm"}, "cli", "operator"))["ok"]
        assert (await station_status(alarm))[
            "last_alarm_cause"
        ] == "Kitchen window stopped reporting."


async def test_old_incident_without_cause_uses_neutral_label(house):
    config, now = house
    with closing(Store(config.database)) as store:
        store.commit(
            {
                "state": {
                    "phase": "triggered",
                    "mode": "away",
                    "incident_id": "old",
                    "incident_zone": "kitchen",
                    "incident_at": now[0] - 30,
                },
                "health": {},
            },
            at=now[0] - 30,
            source="timer",
            actor="clock",
            event="tick",
        )
    with closing(Store(config.database)) as store:
        restarted = Alarm(config, store, lambda: now[0])
        status = await station_status(restarted)
        assert status["phase"] == "triggered"
        cause = status["alarm_cause"]
        assert (
            "Kitchen window" in cause and "opened" not in cause and "stopped reporting" not in cause
        )
