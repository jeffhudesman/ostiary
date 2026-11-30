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


def test_history_is_chronological_bounded_and_replay_atomic():
    store = Store(":memory:")
    store.commit(
        ARMED,
        at=22,
        source="cli",
        actor="private-identity",
        event="arm",
        detail="raw private error",
        nonce="original-command",
        history=[(22, "A"), (22, "B")],
    )
    store.audit(20, "timer", "clock", "recovery", history=[(20, "C")])
    assert not store.commit(
        ARMED,
        at=23,
        source="cli",
        actor="other",
        event="arm",
        nonce="original-command",
        history=[(23, "Duplicate")],
    )
    for n in range(200):
        store.audit(23 + n, "keypad", "private-device-id", "pin_rejected", "private payload")
    assert store.history() == [
        {"at": 20.0, "message": "C"},
        {"at": 22.0, "message": "A"},
        {"at": 22.0, "message": "B"},
    ]
    assert store.history(1) == [{"at": 22.0, "message": "B"}]
    for invalid in (-1, 0, 101, True, 0.5, "20"):
        with pytest.raises(ValueError):
            store.history(invalid)
    with pytest.raises(sqlite3.IntegrityError):
        # A failure after the audit insert keeps the human history, snapshot, nonce
        # and outbox together. The previous entry for A must not be replaced.
        store.commit(
            TRIGGERED,
            at=42,
            source="timer",
            actor="clock",
            event="tick",
            history=[(42, "Alarm triggered.")],
            notices=(INTRUSION, INTRUSION),
        )
    assert store.load() == ARMED
    assert store.history(1) == [{"at": 22.0, "message": "B"}]
    store.close()


def _legacy_database(path):
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE audit (
            id INTEGER PRIMARY KEY, at REAL NOT NULL, source TEXT NOT NULL,
            actor TEXT NOT NULL, event TEXT NOT NULL, detail TEXT NOT NULL
        );
        PRAGMA user_version=2;
        """)
        rows = [
            (1, "arm", "disarmed -> disarmed; mode=away; bypass=; Cannot arm: private-door"),
            (2, "arm", "disarmed -> exit_delay; mode=away; bypass=private-zone"),
            (3, "tick", "exit_delay -> armed_away"),
            (4, "report", "armed_away -> entry_delay; zone=private-door"),
            (5, "tick", "entry_delay -> triggered; Alarm: private-door"),
            (6, "ack", "triggered -> triggered"),
            (7, "ack", "triggered -> triggered; Stale or replayed acknowledgement"),
            (8, "disarm", "triggered -> disarmed"),
            (9, "arbitrary", "armed_away -> triggered; arbitrary private text"),
        ]
        db.executemany(
            "INSERT INTO audit(at,source,actor,event,detail) VALUES (?,'private','private',?,?)",
            rows,
        )
        db.executemany(
            "INSERT INTO audit(at,source,actor,event,detail) VALUES (?,'timer','clock','tick',?)",
            ((n, "disarmed -> disarmed") for n in range(10, 1010)),
        )
        db.execute(
            "INSERT INTO audit(at,source,actor,event,detail) VALUES "
            "(1010,'timer','clock','tick','exit_delay -> disarmed; private payload')"
        )


def test_migration_streams_legacy_events_preserving_audit_and_restores_from_backup(tmp_path):
    path = tmp_path / "source.sqlite"
    _legacy_database(path)
    store = Store(path)
    expected = [
        "Arming request refused.",
        "Arming countdown started.",
        "Armed in Away mode.",
        "Entry countdown started.",
        "Alarm triggered.",
        "Alarm acknowledged.",
        "Disarmed.",
        "Exit countdown ended without arming.",
    ]
    assert [entry["message"] for entry in store.history()] == expected
    copy = tmp_path / "backup.sqlite"
    with sqlite3.connect(path) as reader, sqlite3.connect(copy) as target:
        assert reader.execute("SELECT actor,detail FROM audit WHERE id=1").fetchone() == (
            "private",
            "disarmed -> disarmed; mode=away; bypass=; Cannot arm: private-door",
        )
        reader.backup(target)
    store.close()
    for db_path in (copy, path):
        restarted = Store(db_path)
        assert [entry["message"] for entry in restarted.history()] == expected
        restarted.close()


def test_migration_failure_rolls_back_and_can_retry(tmp_path, monkeypatch):
    from ostiary import store as store_module

    path = tmp_path / "legacy.sqlite"
    _legacy_database(path)
    original = store_module._legacy_summary

    def interrupt(event, detail):
        if detail == "exit_delay -> disarmed; private payload":
            raise RuntimeError("simulated migration interruption")
        return original(event, detail)

    monkeypatch.setattr(store_module, "_legacy_summary", interrupt)
    with pytest.raises(RuntimeError):
        Store(path)
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert "household_message" not in [row[1] for row in db.execute("PRAGMA table_info(audit)")]
    monkeypatch.setattr(store_module, "_legacy_summary", original)
    restored = Store(path)
    assert len(restored.history()) == 8
    restored.close()
