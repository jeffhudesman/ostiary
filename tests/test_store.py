import multiprocessing
import os
import sqlite3

import pytest

from ostiary.store import Notice, Store

ARMED = {"phase": "armed_away"}
TRIGGERED = {"phase": "triggered", "incident_id": "abc", "siren_until": 195}
INTRUSION = Notice("alarm", "Door", "abc", "alarm-abc", "front door", 105)


def record_intrusion(store):
    return store.commit(
        TRIGGERED,
        at=105,
        source="sensor",
        actor="front door",
        event="intrusion",
        detail="armed_away -> triggered",
        notices=(INTRUSION,),
        nonce="sample-1",
    )


def crash_writer(path, stage):
    store = Store(path)

    def cut_power(statement):
        if statement.startswith(stage):
            os._exit(86)

    store._db.set_trace_callback(cut_power)
    record_intrusion(store)
    if stage == "after_commit":
        os._exit(86)
    raise AssertionError(f"fault injection missed {stage}")


@pytest.mark.parametrize(
    "stage",
    [
        "BEGIN IMMEDIATE",
        "INSERT INTO used_nonce",
        "INSERT INTO snapshot",
        "INSERT INTO audit",
        "INSERT INTO outbox",
        "COMMIT",
        "after_commit",
    ],
)
def test_process_killed_at_write_boundary(tmp_path, stage):
    path = tmp_path / "alarm.sqlite"
    store = Store(path)
    store.commit(ARMED, at=1, source="cli", actor="operator", event="arm")
    store.close()
    process = multiprocessing.get_context("spawn").Process(target=crash_writer, args=(path, stage))
    process.start()
    process.join(10)
    try:
        assert process.exitcode == 86
    finally:
        if process.is_alive():
            process.kill()
            process.join()

    store = Store(path)
    with sqlite3.connect(path) as reader:
        audit = list(reader.execute("SELECT source,actor,event FROM audit ORDER BY id"))
    if stage == "after_commit":
        assert store.load() == TRIGGERED
        assert audit[-1] == ("sensor", "front door", "intrusion")
        assert store.pending()[0].incident_at == 105
        assert not record_intrusion(store)
    else:
        assert store.load() == ARMED
        assert audit == [("cli", "operator", "arm")]
        assert store.pending() == []
        # Even a kill after nonce insertion may not consume this uncommitted event.
        assert record_intrusion(store)
    store.close()


def test_worker_interrupted_after_send_retries_same_message(tmp_path):
    path = tmp_path / "alarm.sqlite"
    store = Store(path)
    assert record_intrusion(store)
    first_send = store.pending()[0]
    store.close()  # the receiver accepted the push, but the worker never recorded delivery
    store = Store(path)
    (retry,) = store.pending()
    assert retry == first_send
    assert retry.incident_id == "abc" and retry.dedupe_key == "alarm-abc"
    store.delivered(retry.id, 108)
    store.close()
    store = Store(path)
    assert store.pending() == []
    assert store.load() == TRIGGERED
    store.close()


def test_nonce_replay_audited_without_state_or_outbox_change(tmp_path):
    path = tmp_path / "alarm.sqlite"
    store = Store(path)
    record_intrusion(store)
    store.close()
    store = Store(path)
    assert not store.commit(
        {"phase": "disarmed"},
        at=200,
        source="mqtt",
        actor="operator",
        event="disarm",
        nonce="sample-1",
        notices=(Notice("escalation", "replayed"),),
    )
    assert store.load() == TRIGGERED
    assert len(store.pending()) == 1
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT event,detail FROM audit ORDER BY id DESC LIMIT 1").fetchone() == (
            "replay_rejected",
            "disarm",
        )
    store.close()


def attempt_second_writer(path):
    try:
        store = Store(path)
    except BlockingIOError:
        return
    store.close()
    raise AssertionError("a second daemon acquired the same database")


def test_single_daemon_owner_and_clean_restart(tmp_path):
    path = tmp_path / "alarm.sqlite"
    store = Store(path)
    record_intrusion(store)
    process = multiprocessing.get_context("spawn").Process(
        target=attempt_second_writer, args=(path,)
    )
    process.start()
    process.join(10)
    try:
        assert process.exitcode == 0
    finally:
        if process.is_alive():
            process.kill()
            process.join()
        store.close()
    restarted = Store(path)
    assert restarted.load() == TRIGGERED
    restarted.close()
