import sqlite3

import pytest

from ostiary.commissioning import CHECKS, commission_record
from ostiary.store import Store


def test_manual_record_survives_restart_backup_and_tracks_new_hardware(tmp_path):
    path = tmp_path / "alarm.sqlite3"

    def observe(check, result, evidence):
        return commission_record(
            path, actor="uid:1001", action="set", check=check, result=result, evidence=evidence
        )

    store = Store(path)
    initial = commission_record(path, actor="uid:1001", action="show")
    assert not initial["complete"]
    assert all(x["result"] == "pending" for x in initial["checks"].values())
    observe("kit", "pass", "Fixture A, firmware 1.0")
    for check in CHECKS.keys() - {"kit", "siren-cutoff"}:
        observe(check, "pass", f"Observation for {check} recorded at the bench.")
    result = observe("siren-cutoff", "fail", "Warning continued past 5 seconds.")
    assert not result["complete"]
    store.close()

    store = Store(path)
    row = commission_record(path, actor="uid:1002", action="show")["checks"]["siren-cutoff"]
    assert row["result"] == "fail" and row["actor"] == "uid:1001" and row["at"].endswith("Z")
    assert observe("siren-cutoff", "pass", "5 seconds commanded, 5 seconds observed.")["complete"]
    with sqlite3.connect(path) as live, sqlite3.connect(tmp_path / "backup") as copy:
        live.backup(copy)
    assert commission_record(tmp_path / "backup", actor="uid:1001", action="show")["complete"]

    new = observe("kit", "pass", "Replacement unit B, firmware 2.0")
    assert not new["complete"] and new["checks"]["siren-cutoff"]["result"] == "pending"
    store.close()


@pytest.mark.parametrize(
    "check,result,evidence",
    [("intrusion", "pass", "door"), ("wan", "verified", "door"), ("wan", "pass", " ")],
)
def test_invalid_record_never_becomes_a_pass(tmp_path, check, result, evidence):
    path = tmp_path / "alarm.sqlite3"
    Store(path).close()
    with pytest.raises(ValueError):
        commission_record(
            path, actor="operator", action="set", check=check, result=result, evidence=evidence
        )
    assert not commission_record(path, actor="operator", action="show")["complete"]
