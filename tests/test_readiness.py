"""Pre-arm feedback uses live arming policy; bypass warnings live through the arming cycle."""

import pytest

from ostiary.config import Config
from ostiary.io.keypad import KeypadConfig, Panel
from ostiary.service import Alarm
from ostiary.store import Store


@pytest.fixture
def household(tmp_path):
    cfg = Config.model_validate(
        {
            "database": tmp_path / "house.db",
            "keypad": {"enabled": True},
            "sensors": [
                {
                    "name": "door",
                    "label": "Side door",
                    "device": "d",
                    "kind": "entry",
                    "property": "contact",
                    "model": "test contact",
                    "report_interval": 20,
                    "margin": 5,
                },
                {
                    "name": "pir",
                    "label": "Landing",
                    "device": "p",
                    "kind": "interior",
                    "property": "occupancy",
                    "model": "test PIR",
                    "report_interval": 5,
                    "margin": 1,
                },
            ],
            "notify": {
                "topic": "first",
                "escalation_topic": "second",
                "base_url": "http://localhost:2586",
                "ack_url": "https://house.example/ack",
            },
        }
    )
    now = [100.0]
    store = Store(cfg.database)
    try:
        yield Alarm(cfg, store, lambda: now[0]), now
    finally:
        store.close()


async def test_mode_readiness_predicts_real_unbypassed_arm_and_updates_without_keypress(household):
    alarm, now = household
    await alarm.link("mqtt", True)
    await alarm.link("coordinator", True)
    await alarm.command({"op": "set_pin", "pin": "5407"}, "cli", "operator")
    alarm.keypad_connection(True)
    await alarm.report("door", False, None, None, now[0])
    await alarm.report("pir", True, None, None, now[0])
    status = alarm.status()
    home, away = (status["readiness"][m] for m in ("home", "away"))
    assert home["ready"] and home["keypad_ready"] and not away["ready"]
    assert away["blockers"][0]["label"] == "Landing"
    assert away["blockers"][0]["state"] == "active"
    assert (
        "Home ready" in status["homeowner_message"]
        and "Away blocked" in status["homeowner_message"]
    )
    assert not (await alarm.command({"op": "arm", "mode": "away"}, "keypad", "pad"))["ok"]
    await alarm.report("pir", False, None, None, now[0])
    assert alarm.status()["homeowner_message"] == "Home and Away ready."
    now[0] += 7
    reason = alarm.status()["readiness"]["away"]["blockers"][0]
    assert (reason["state"], reason["reason"]) == ("unknown", "stale")
    assert (await alarm.command({"op": "arm", "mode": "home"}, "keypad", "pad"))["ok"]


async def test_offline_evidence_is_distinct_from_network_loss_or_unconfirmed_position(household):
    alarm, now = household
    await alarm.link("mqtt", True)
    await alarm.link("coordinator", True)

    def problem():
        return alarm.status()["readiness"]["home"]["blockers"][0]

    assert problem()["reason"] == "unconfirmed"
    # The device can announce offline before Ostiary has ever seen its position.
    await alarm.report("door", None, False, None, None)
    assert problem()["state"] == "offline" and "power" in problem()["action"]
    await alarm.report("door", None, True, None, None)
    assert problem()["reason"] == "unconfirmed"
    await alarm.report("door", False, None, None, now[0])
    assert alarm.status()["readiness"]["home"]["ready"]
    await alarm.link("mqtt", False)
    assert problem()["state"] == "unknown"
    assert "broker" in alarm.status()["readiness"]["home"]["message"]


async def test_station_and_walk_gates_do_not_misrepresent_cli_readiness(household):
    alarm, now = household
    await alarm.link("mqtt", True)
    await alarm.link("coordinator", True)
    for zone in ("pir", "door"):
        await alarm.report(zone, False, None, None, now[0])

    def verdict():
        return alarm.status()["readiness"]["away"]

    assert verdict()["ready"] and not verdict()["keypad_ready"]
    assert "PIN not set" in verdict()["keypad_message"] and verdict()["message"] == "Ready."
    await alarm.command({"op": "set_pin", "pin": "0248"}, "cli", "operator")
    assert "station offline" in verdict()["keypad_message"]
    alarm.keypad_connection(True)
    assert verdict()["keypad_ready"]
    await alarm.command({"op": "walk_start"}, "cli", "operator")
    assert not verdict()["ready"] and "Walk test" in verdict()["message"]
    await alarm.command({"op": "walk_stop"}, "cli", "operator")
    assert verdict()["ready"]


async def test_armed_bypass_stays_named_during_pin_and_offline_then_clears(household):
    alarm, now = household
    await alarm.link("mqtt", True)
    await alarm.link("coordinator", True)
    await alarm.report("door", True, None, None, now[0])
    await alarm.command({"op": "set_pin", "pin": "5107"}, "cli", "operator")
    assert (
        await alarm.command({"op": "arm", "mode": "home", "bypass": ["door"]}, "cli", "operator")
    )["ok"]
    assert alarm.status()["bypass_labels"] == ["Side door"]
    now[0] += alarm.policy.exit_delay
    alarm.tick()
    panel = Panel(KeypadConfig(), alarm.command)
    panel.status = alarm.status()
    panel.connection("keyboard", True)
    assert panel.status["phase"] == "armed_home"
    await panel.key("4", 1)
    for keyboard in (True, False):
        panel.connection("keyboard", keyboard)
        _, body, footer = panel.screen(2, now[0])
        assert "Side door" in body and "Bypassed: 1" in footer
    panel.connection("keyboard", True)
    await panel.key("enter", 3)
    _, body, footer = panel.screen(4, now[0])
    assert "digits" in body.lower() or "digit PIN" in body
    assert "Side door" in body and "Bypassed" in footer
    await alarm.command({"op": "disarm"}, "cli", "operator")
    panel.status = alarm.status()
    assert not panel.status["bypass_labels"] and "Bypassed" not in panel.screen(5, now[0])[2]
