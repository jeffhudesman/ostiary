"""Table tests for alarm decisions. All timestamps and incident IDs are injected."""

import pytest

from ostiary.core.state import Event, State, siren_remaining, transition
from ostiary.core.zones import Policy, Zone

POLICY = Policy(
    zones=tuple(
        Zone(name=name, kind=kind, freshness=60, entry_delay=5)
        for name, kind in (
            ("door", "entry"),
            ("window", "instant"),
            ("hall", "interior"),
            ("case", "24h"),
        )
    ),
    exit_delay=10,
    siren_duration=10,
    escalation_delay=3,
)


def step(state, kind, now, policy=POLICY, **fields):
    return transition(state, Event(kind=kind, **fields), policy, now, "incident-1")


def report(state, zone, value, now=0, **fields):
    return step(state, "report", now, zone=zone, value=value, **fields).state


def closed():
    state = State()
    for zone in POLICY.zones:
        state = report(state, zone.name, "closed")
    return state


def exiting(mode="away"):
    result = step(closed(), "arm", 0, mode=mode)
    assert result.accepted and result.state.phase == "exit_delay"
    return result.state


def armed(mode="away"):
    result = step(exiting(mode), "tick", 10)
    assert result.state.phase == "armed_" + mode
    return result.state


def entering():
    return report(armed(), "door", "open", 11)


def test_arming_refusal_names_all_bad_zones_with_state():
    state = report(State(), "door", "open")
    result = step(state, "arm", 0, mode="away")
    assert not result.accepted and result.state.phase == "disarmed"
    for expected in ["door (open)", "window (unknown)", "hall (unknown)", "case (unknown)"]:
        assert expected in result.detail


def test_bypass_names_only_valid_for_one_arming_cycle():
    state = report(closed(), "door", "open")
    result = step(state, "arm", 1, mode="away", bypass=["door"])
    assert result.accepted and result.state.bypass == ("door",)
    state = step(result.state, "tick", 11).state
    assert state.phase == "armed_away"
    state = step(state, "disarm", 12).state
    assert not state.bypass and not step(state, "arm", 13, mode="away").accepted
    for invalid in ("typo", "case"):
        assert not step(state, "arm", 13, mode="away", bypass=[invalid]).accepted


@pytest.mark.parametrize("zone", ["door", "window", "hall"])
def test_open_at_exit_deadline_aborts_and_alerts(zone):
    result = step(report(exiting(), zone, "open", 2), "tick", 10)
    assert result.state.phase == "disarmed"
    assert [(n.kind, zone in n.message) for n in result.notices] == [("arm_failed", True)]


def test_stale_at_exit_deadline_aborts_and_alerts():
    state = step(closed(), "arm", 60, mode="away").state
    result = step(state, "tick", 70)
    assert result.state.phase == "disarmed" and "door (unknown)" in result.notices[0].message


def test_entry_door_may_open_then_close_during_exit():
    state = report(exiting(), "door", "open", 2)
    state = report(state, "door", "closed", 8)
    assert step(state, "tick", 10).state.phase == "armed_away"


def test_entry_deadline_fixed_through_motion_and_reopened_door():
    state = entering()
    for at, zone, value in [(12, "hall", "open"), (13, "door", "closed"), (14, "door", "open")]:
        state = report(state, zone, value, at)
        assert state.phase == "entry_delay" and state.deadline == 16
    result = step(state, "tick", 16)
    assert result.state.phase == "triggered" and result.state.incident_zone == "door"


@pytest.mark.parametrize("zone", ["case", "window"])
def test_priority_zones_trigger_during_entry(zone):
    result = step(entering(), "report", 12, zone=zone, value="open")
    assert result.state.phase == "triggered" and result.state.incident_at == 12
    assert [n.kind for n in result.notices] == ["alarm"]


def test_tamper_active_even_when_disarmed_or_exiting():
    for state in (closed(), exiting(), armed("home")):
        assert report(state, "case", "open", 11).phase == "triggered"


def test_interior_only_ignored_in_home_and_as_entry_follower():
    assert report(armed("home"), "hall", "open", 12).phase == "armed_home"
    assert report(armed(), "hall", "open", 12).phase == "triggered"
    state = report(closed(), "hall", "open")
    assert step(state, "arm", 0, mode="home").accepted


@pytest.mark.parametrize("loss", ["age", "offline"])
def test_unknown_active_zone_warns_once_and_recovers(loss):
    state = armed()
    if loss == "offline":
        result = step(state, "offline", 12, zone="door")
        now = 12
    else:
        result = step(state, "tick", 61)
        now = 61
    assert result.state.phase == "armed_away"
    assert any(n.kind == "supervision" and n.zone == "door" for n in result.notices)
    assert not step(result.state, "tick", now).notices
    assert "door" in step(result.state, "online", now, zone="door").state.unknown
    recovered = report(result.state, "door", "closed", now + 1)
    assert "door" not in recovered.unknown


def test_zone_may_be_configured_to_trigger_on_unknown():
    zones = (POLICY.zones[0].model_copy(update={"trigger_on_unknown": True}), *POLICY.zones[1:])
    policy = POLICY.model_copy(update={"zones": zones})
    result = step(armed(), "offline", 15, policy=policy, zone="door")
    assert result.state.phase == "triggered" and result.state.incident_zone == "door"


@pytest.mark.parametrize("at", [-99, 1, 12])
def test_future_stale_or_out_of_order_report_cannot_clear_active_contact(at):
    state = report(armed(), "door", "open", 11)
    result = step(state, "report", 11, reported_at=at, zone="door", value="closed")
    assert not result.accepted and result.state.readings["door"].value == "open"


def test_round_trip_and_siren_cutoff_across_overdue_entry_and_reconnect():
    restored = State.model_validate_json(entering().model_dump_json())
    result = step(restored, "tick", 17)
    state = result.state
    assert state.incident_at == 16 and state.siren_until == 26
    assert siren_remaining(state, 17.1) == 8
    state = step(State.model_validate_json(state.model_dump_json()), "tick", 40).state
    assert siren_remaining(state, 40) == 0 and state.phase == "triggered"
    assert state.siren_until == 26 and siren_remaining(state, 24) == 0


def test_ack_only_matching_incident_once_and_siren_keeps_sounding():
    state = report(armed(), "window", "open", 11)
    assert not step(state, "ack", 11, incident_id="old").accepted
    state = step(state, "ack", 12, incident_id="incident-1").state
    assert state.phase == "triggered" and state.acknowledged and siren_remaining(state, 12) == 9
    assert not step(state, "ack", 12, incident_id="incident-1").accepted
    assert not step(state, "tick", 100).notices
    assert siren_remaining(step(state, "disarm", 101).state, 101) == 0


def test_overdue_after_restart_delivers_alarm_and_escalation_once():
    result = step(entering(), "tick", 100)
    assert result.state.incident_at == 16 and siren_remaining(result.state, 100) == 0
    assert [n.kind for n in result.notices] == ["alarm", "escalation"]
    assert not step(result.state, "tick", 101).notices


def test_rollback_cannot_extend_siren_or_postpone_entry_or_escalation():
    state = step(entering(), "tick", 12).state
    result = step(State.model_validate_json(state.model_dump_json()), "tick", 5)
    assert result.state.phase == "triggered" and siren_remaining(result.state, 5) == 0
    assert {n.kind for n in result.notices} == {"supervision", "alarm", "escalation"}
    sounding = report(armed(), "window", "open", 11)
    restarted = step(sounding, "tick", 2).state
    assert restarted.siren_until == sounding.siren_until and siren_remaining(restarted, 2) == 0
    assert not restarted.readings


def test_boot_or_transport_loss_before_due_exit_invalidates_snapshot():
    result = step(exiting(), "link_down", 10)
    assert result.state.phase == "disarmed" and "door (unknown)" in result.notices[0].message
    result = step(result.state, "report", 11, zone="door", value="closed", reported_at=3)
    assert not result.accepted and result.state.readings["door"].offline
    assert not report(result.state, "door", "closed", 11).readings["door"].offline


def test_link_down_still_processes_overdue_entry():
    result = step(entering(), "link_down", 27)
    assert result.state.phase == "triggered" and result.state.incident_at == 16
    assert not siren_remaining(result.state, 27)


def test_overdue_alarm_notice_keeps_original_time_if_disarmed_in_same_transaction():
    result = step(entering(), "disarm", 100)
    assert result.state.phase == "disarmed"
    assert {(n.incident_id, n.incident_at) for n in result.notices} == {("incident-1", 16)}
