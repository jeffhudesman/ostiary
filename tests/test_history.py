"""Household timeline through the daemon, including a late deadline on restart."""

import pytest

from ostiary.config import Config
from ostiary.service import Alarm
from ostiary.store import HISTORY_MAX, Store


@pytest.fixture
def kit(tmp_path):
    clock = [1000]
    cfg = Config.model_validate(
        {
            "database": tmp_path / "db",
            "exit_delay": 2,
            "notify": {
                "topic": "a",
                "escalation_topic": "b",
                "ack_url": "https://pi.example.ts.net/ack",
                "base_url": "http://127.0.0.1:2586",
            },
            "sensors": [
                {
                    "name": "entry_1",
                    "label": "Mudroom door",
                    "device": "sensor_1",
                    "model": "test",
                    "kind": "entry",
                    "entry_delay": 5,
                    "property": "contact",
                    "report_interval": 60,
                    "margin": 30,
                }
            ],
        }
    )
    return clock, cfg


async def connected(cfg, store, clock):
    alarm = Alarm(cfg, store, lambda: clock[0])
    await alarm.link("mqtt", True)
    await alarm.link("coordinator", True)
    return alarm


async def cycle(alarm, clock):
    await alarm.report("entry_1", False, None, 80, clock[0])
    assert (await alarm.command({"op": "arm", "mode": "away"}, "cli", "admin"))["ok"]
    clock[0] += 2
    alarm.tick()
    clock[0] += 1
    await alarm.report("entry_1", True, None, 80, clock[0])
    clock[0] += 1
    # Repeated motion/contact reports and timer ticks are not timeline events.
    await alarm.report("entry_1", True, None, 80, clock[0])
    alarm.tick()


async def test_incident_time_survives_restart_and_no_routine_chatter(kit):
    clock, cfg = kit
    store = Store(cfg.database)
    try:
        alarm = await connected(cfg, store, clock)
        await cycle(alarm, clock)
    finally:
        store.close()
    clock[0] = 1030  # Original entry deadline was 1008.
    store = Store(cfg.database)
    try:
        alarm = Alarm(cfg, store, lambda: clock[0])
        assert alarm.state.phase == "triggered"
        assert await alarm.acknowledge(alarm.state.incident_id)
        assert not await alarm.acknowledge(alarm.state.incident_id)
        assert (await alarm.command({"op": "set_pin", "pin": "615390"}, "cli", "admin"))["ok"]
        assert (await alarm.command({"op": "keypad_disarm", "pin": "615390"}, "keypad", "keypad"))[
            "ok"
        ]
        result = await alarm.command({"op": "history"}, "cli", "admin")
        assert result["events"] == [
            {"at": 1000, "message": "Arming in Away mode via the local CLI."},
            {"at": 1002, "message": "Armed in Away mode."},
            {"at": 1003, "message": "Mudroom door opened in Away mode. Entry countdown started."},
            {"at": 1008, "message": "Alarm triggered: Mudroom door."},
            {"at": 1030, "message": "Alarm acknowledged via the notification."},
            {"at": 1030, "message": "Disarmed via the keypad."},
        ]
        limited = await alarm.command({"op": "history", "limit": 2}, "cli", "admin")
        assert limited["events"] == result["events"][-2:]
        assert not (await alarm.command({"op": "history"}, "keypad", "keypad"))["ok"]
        for bad_limit in (True, "7", 0, -1, HISTORY_MAX + 1):
            assert not (await alarm.command({"op": "history", "limit": bad_limit}, "cli", "admin"))[
                "ok"
            ]
    finally:
        store.close()


async def test_bypass_failure_and_named_arm_refusal(kit):
    clock, cfg = kit
    store = Store(cfg.database)
    try:
        alarm = await connected(cfg, store, clock)
        arm = {"op": "arm", "mode": "home"}
        assert not (await alarm.command(arm, "cli", "admin"))["ok"]
        assert (await alarm.command({**arm, "bypass": ["entry_1"]}, "cli", "admin"))["ok"]
        clock[0] += 2
        alarm.tick()
        await alarm.command({"op": "disarm"}, "gpio", "bcm:21")
        await alarm.report("entry_1", False, None, None, clock[0])
        assert (await alarm.command(arm, "cli", "admin"))["ok"]
        clock[0] += 1
        await alarm.report("entry_1", True, None, None, clock[0])
        clock[0] += 1
        alarm.tick()
        events = [
            e["message"] for e in (await alarm.command({"op": "history"}, "cli", "admin"))["events"]
        ]
        assert "Mudroom door: state unknown" in events[0]
        assert "Bypassed for this cycle: Mudroom door" in events[1]
        assert "Armed in Home mode." in events
        assert "Disarmed via the disarm button." in events
        assert events[-1].startswith("Did not arm. Mudroom door: open")
    finally:
        store.close()


async def test_due_alarm_and_disarm_in_single_transaction(kit):
    clock, cfg = kit
    store = Store(cfg.database)
    try:
        alarm = await connected(cfg, store, clock)
        await cycle(alarm, clock)
        clock[0] = 1010
        await alarm.command({"op": "disarm"}, "cli", "admin")
        events = store.history(2)
        assert events == [
            {"at": 1008, "message": "Alarm triggered: Mudroom door."},
            {"at": 1010, "message": "Disarmed via the local CLI."},
        ]
    finally:
        store.close()


def test_immediate_delays_record_achieved_state_and_distinguish_supervision(kit):
    from ostiary.core.state import Event, State, transition
    from ostiary.core.zones import Policy
    from ostiary.history import transition_entries

    _, cfg = kit
    door = cfg.sensors[0]
    sensors = {door.name: door}
    zone = door.zone().model_copy(update={"entry_delay": 0, "trigger_on_unknown": True})
    policy = Policy(zones=(zone,), exit_delay=0)

    def apply(state, event, at):
        result = transition(state, event, policy, at, "incident")
        entries = transition_entries(state, result, event, at, "mqtt", sensors, result.detail, None)
        return result.state, entries

    bypassed, history = apply(State(), Event(kind="arm", mode="home", bypass=[door.name]), 1000)
    assert bypassed.phase == "armed_home"
    assert history == [
        (1000, "Armed in Home mode via the MQTT controller. Bypassed for this cycle: Mudroom door.")
    ]

    closed, _ = apply(State(), Event(kind="report", zone=door.name, value="closed"), 1000)
    monitored, history = apply(closed, Event(kind="arm", mode="away"), 1001)
    assert history == [(1001, "Armed in Away mode via the MQTT controller.")]
    _, history = apply(monitored, Event(kind="report", zone=door.name, value="open"), 1002)
    assert history == [
        (1002, "Mudroom door opened in Away mode."),
        (1002, "Alarm triggered: Mudroom door."),
    ]
    _, history = apply(monitored, Event(kind="offline", zone=door.name), 1002)
    assert history == [(1002, "Alarm triggered: Mudroom door state unknown.")]
