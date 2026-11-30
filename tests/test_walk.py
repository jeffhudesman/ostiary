import pytest

from ostiary.config import Sensor
from ostiary.walk import DURATION, WalkTest


def sensor(name, prop, kind):
    return Sensor(
        name=name,
        device=name,
        model="bench",
        property=prop,
        kind=kind,
        report_interval=30,
        margin=10,
    )


SENSORS = [
    sensor("door", "contact", "entry"),
    sensor("motion", "occupancy", "interior"),
    sensor("case", "tamper", "24h"),
]
LINKS = {"mqtt": True, "coordinator": True}


@pytest.fixture
def setup():
    clocks = [100.0, 1.0]
    return clocks, WalkTest(SENSORS, lambda: clocks[0], lambda: clocks[1])


def test_walk_needs_fresh_activation_and_return_for_each_eligible_zone(setup):
    clocks, walk = setup
    status = walk.start("disarmed", LINKS)
    assert [s["step"] for s in status["steps"]] == ["activate", "activate", "excluded"]
    assert "Open" in status["steps"][0]["instruction"]
    clocks[0] += 5
    for invalid in (None, 99, 100, 106, float("nan")):
        walk.report("door", True, invalid)
    walk.report("door", None, 101)
    walk.report("case", True, 101)
    assert walk.status()["steps"][0]["step"] == "activate"
    walk.report("door", False, 102)
    walk.report("door", True, 101)  # older than the last observed closed state
    assert walk.status()["steps"][0]["step"] == "activate"
    walk.report("door", True, 103)
    walk.report("door", False, 103)  # duplicate timestamp
    assert walk.status()["steps"][0]["step"] == "clear"
    walk.report("door", False, 104)
    walk.report("motion", True, 105)
    assert "timeout" in walk.status()["steps"][1]["instruction"]
    clocks[0] += 50
    walk.report("motion", False, 106)  # received too late to count
    assert walk.active
    walk.report("motion", False, clocks[0])
    result = walk.status()
    assert result["state"] == "passed" and not walk.active
    assert result["steps"][0]["active_at"] == 103 and result["steps"][0]["cleared_at"] == 104


def test_cannot_start_while_armed_or_disconnected_or_extend_running_session(setup):
    clocks, walk = setup
    assert not walk.start("exit_delay", LINKS)["ok"]
    assert not walk.start("disarmed", {"mqtt": True})["ok"]
    assert not WalkTest(SENSORS[2:]).start("disarmed", LINKS)["ok"]
    status = walk.start("disarmed", LINKS)
    clocks[0] += 7
    again = walk.start("disarmed", LINKS)
    assert not again["ok"] and again["expires_at"] == status["expires_at"]


@pytest.mark.parametrize("phase,links", [("triggered", LINKS), ("disarmed", {"mqtt": False})])
def test_cancel_on_link_or_alarm_state_change(setup, phase, links):
    _, walk = setup
    walk.start("disarmed", LINKS)
    walk.reconcile(phase, links)
    assert walk.status()["state"] == "cancelled"
    walk.reconcile("disarmed", LINKS)
    assert not walk.active


@pytest.mark.parametrize("time_index", [0, 1])
def test_inactive_at_expiry_and_restart_requires_retesting(setup, time_index):
    clocks, walk = setup
    walk.start("disarmed", LINKS)
    clocks[0] += 2
    walk.report("door", True, 102)
    clocks[time_index] += DURATION
    assert walk.status()["state"] == "expired" and not walk.active
    assert walk.start("disarmed", LINKS)["steps"][0]["step"] == "activate"
    assert walk.stop()["state"] == "stopped"


def test_backward_clock_cancels_test(setup):
    clocks, walk = setup
    walk.start("disarmed", LINKS)
    clocks[0] -= 1
    assert walk.status()["state"] == "cancelled"


def test_motion_timeout_only_counts_after_matching_live_activation(setup):
    clocks, walk = setup
    walk.start("disarmed", LINKS)
    clocks[0] = 110
    walk.report("motion", False, 107)  # an unpaired timeout cannot start a step
    walk.report("motion", True, 109)
    walk.report("motion", False, 109)  # no later delivery yet
    assert walk.status()["steps"][1]["step"] == "clear"
    clocks[0] = 112
    walk.report("motion", True, 112)
    clocks[0] = 115
    walk.report("motion", False, 109)  # timeout from an earlier activation
    assert walk.status()["steps"][1]["clear_source"] is None
    walk.report("motion", False, 112)
    motion = walk.status()["steps"][1]
    assert (motion["active_at"], motion["cleared_at"]) == (109, 115)
    assert motion["clear_source"] == "converter_timeout" and "timeout" in motion["instruction"]


def test_equal_timestamp_exception_preserves_other_sensor_and_freshness_checks(setup):
    clocks, walk = setup
    walk.start("disarmed", LINKS)
    clocks[0] = 101
    for name in ("motion", "door"):
        walk.report(name, True, 101)
    clocks[0] = 105
    walk.report("door", False, 101)
    assert walk.status()["steps"][0]["step"] == "clear"
    walk.report("door", False, 104)
    door = walk.status()["steps"][0]
    assert door["clear_source"] == "device_report" and door["cleared_at"] == 104
    clocks[0] = 142
    walk.report("motion", False, 101)
    assert walk.status()["steps"][1]["step"] == "clear"
    walk.report("motion", False, 141)
    assert walk.status()["steps"][1]["clear_source"] == "device_report"
