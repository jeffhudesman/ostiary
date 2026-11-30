import pytest
from pydantic import ValidationError

from ostiary.presence import Presence, PresenceConfig


@pytest.fixture
def presence():
    return Presence(PresenceConfig(enabled=True, devices=("alice", "bob"), grace=10, freshness=20))


def test_one_request_per_fresh_observed_departure(presence):
    presence.report("alice", False, 0, 0)
    presence.report("bob", False, 0, 0)
    assert not presence.should_arm(10)
    presence.report("alice", True, 11, 11)
    presence.report("alice", False, 12, 12)
    presence.report("bob", False, 18, 18)
    assert not presence.should_arm(21)
    assert presence.should_arm(22)
    presence.report("alice", False, 23, 23)
    presence.report("bob", False, 23, 23)
    assert not presence.should_arm(34)  # operator disarmed while both people remained away
    presence.report("bob", True, 35, 35)
    presence.report("bob", False, 36, 36)
    presence.report("alice", False, 40, 40)
    assert presence.should_arm(46)


def test_stale_or_missing_device_breaks_continuity(presence):
    presence.report("alice", True, 0, 0)
    presence.report("bob", False, 0, 0)
    presence.report("alice", False, 15, 15)
    # Bob expired at 20 even though no poll occurred until after his next check-in.
    presence.report("bob", False, 24, 24)
    assert not presence.should_arm(25)
    presence.offline("bob")
    presence.report("bob", False, 24, 25)  # a duplicate old packet cannot establish availability
    assert not presence.should_arm(34)
    presence.report("bob", False, 34, 34)
    presence.report("alice", False, 35, 35)
    assert presence.should_arm(44)


def test_bad_observations_cannot_request_arming(presence):
    presence.report("unknown", True, 0, 0)
    presence.report("alice", True, 10, 10)
    presence.report("bob", False, 10, 10)
    for timestamp in (9, 10, 12, float("nan")):
        presence.report("alice", False, timestamp, 11)
    assert not presence.should_arm(21)


@pytest.mark.parametrize("event", ["rollback", "reset"])
def test_rollback_and_reconnect_require_new_occupancy(presence, event):
    presence.report("alice", True, 50, 50)
    presence.report("alice", False, 51, 51)
    presence.report("bob", False, 51, 51)
    if event == "rollback":
        assert not presence.should_arm(49)
    else:
        presence.reset()
    presence.report("alice", False, 52, 52)
    presence.report("bob", False, 52, 52)
    assert not presence.should_arm(62)


def test_presence_flag_and_configuration():
    with pytest.raises(ValidationError):
        PresenceConfig(enabled=True)
    disabled = Presence(PresenceConfig(devices=("alice",)))
    disabled.report("alice", True, 0, 0)
    disabled.report("alice", False, 1, 1)
    assert not disabled.should_arm(301)
