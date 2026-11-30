from ostiary.core.zones import Policy, Zone
from ostiary.health import LINK_GRACE, WEEK, Health, health_step

POLICY = Policy(zones=(Zone(name="door", kind="entry", freshness=70),))


def step(state, now, **kwargs):
    state, notices = health_step(state, POLICY, now, **kwargs)
    return state, [n.message for n in notices]


def test_silence_and_battery_are_durable_edges():
    state, _ = step(Health(), 0)
    state, notices = step(state, 3, zone="door", reported_at=1, battery=19)
    assert notices == ["Low battery: door (19%)"] and state.last_seen == {"door": 1}
    state, notices = step(state, 4, zone="door", reported_at=1, battery=19)
    assert not notices
    state, notices = step(state, 72)
    assert "Silent sensor: door" in notices
    restored = Health.model_validate_json(state.model_dump_json())
    state, notices = step(restored, 73, zone="door", reported_at=1, battery=100)
    assert not notices and state.silent == state.low == ("door",)
    state, notices = step(state, 74, zone="door", reported_at=73, battery=100)
    assert notices == ["Sensor reporting again: door", "Battery recovered: door (100%)"]
    assert state.silent == state.low == ()


def test_link_confirmation_loss_timeout_and_recovery():
    state, _ = step(Health(), 0, startup=True)
    state, notices = step(state, 1, link="mqtt", up=True)
    assert not notices
    state, notices = step(state, 1 + LINK_GRACE)
    assert len(notices) == 1 and "Check the coordinator power" in notices[0]
    state, notices = step(state, 33, link="coordinator", up=True)
    assert notices == ["coordinator recovered"]
    state, notices = step(state, 34, link="mqtt", up=False)
    assert (
        len(notices) == 1
        and "Check power to the Pi" in notices[0]
        and "coordinator" not in state.links
    )
    state, notices = step(state, 35, link="mqtt", up=False)
    assert not notices
    state, notices = step(state, 36, link="mqtt", up=True)
    assert notices == ["mqtt recovered"] and state.waiting_since == {"coordinator": 36}
    state, _ = step(state, 37, link="coordinator", up=True)
    state, notices = step(state, 38, link="coordinator", up=False)
    assert len(notices) == 1 and "Check the coordinator power" in notices[0]
    state, notices = step(state, 39, link="coordinator", up=False)
    assert not notices


def test_startup_forgets_old_success_and_allows_grace_for_status():
    state, _ = step(Health(), 0, link="mqtt", up=True)
    state, _ = step(state, 1, link="coordinator", up=True)
    state, notices = step(state, 2, startup=True)
    assert not notices and not state.links
    state, notices = step(state, 2 + LINK_GRACE)
    assert len(notices) == 1 and "Check power to the Pi" in notices[0]


def test_weekly_summary_after_long_gap_and_clock_reset():
    state, _ = step(Health(), 100, zone="door", reported_at=100)
    state, notices = step(state, 100 + 3 * WEEK)
    assert sum("Weekly health" in n for n in notices) == 1
    state, notices = step(state, 100 + 3 * WEEK + 1)
    assert not notices
    state, notices = step(state, 50, zone="door", reported_at=50)
    assert state.next_summary == 50 + WEEK and state.last_seen == {"door": 50}
    assert notices == ["Sensor reporting again: door"]


def test_absent_and_unrecognized_devices_never_refresh_the_clock():
    state, _ = step(Health(), 0, zone="alien", reported_at=0, battery=1)
    state, _ = step(state, 70, zone="door", reported_at=71)
    assert not state.last_seen and not state.low
    _, notices = step(state, 71)
    assert "Silent sensor: door" in notices
