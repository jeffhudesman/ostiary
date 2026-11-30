"""Operator-entered bench evidence for the installed reference kit."""

import sqlite3
from contextlib import closing
from pathlib import Path

KIT = {
    "host": "Raspberry Pi 5 4 GB, official 27 W PSU, M.2 HAT+ and Raspberry Pi SSD",
    "coordinator": "SMLIGHT SLZB-06M via TP-Link TL-SG1005P PoE switch",
    "contact": "Aqara MCCGQ11LM",
    "motion": "Aqara RTCGQ14LM (Motion Sensor P1)",
    "siren": "HEIMAN HS2WD-E (requires an isolated device-side cutoff test)",
    "entry_station": "Targus AKP10US, Adafruit #326 OLED, PUI AI-1223-TWT-5V-2-R",
    "ups": "APC Back-UPS Pro BR1000MS (120 V reference)",
}

CHECKS = {
    "kit": "Record actual device models, firmware, Pi OS, Ostiary and Zigbee2MQTT versions.",
    "sensor-intervals": "Record each model, observation period, longest state interval and margin.",
    "walk-test": "Record the walk result for every zone, including activation and return to normal.",
    "siren-cutoff": "Record commanded seconds, measured stop time with link cut, and reconnect result.",
    "phone-free-disarm": "Record home/away arming, PIN disarm, entry cues and keypad loss behavior.",
    "wan": "Record local arming, sensor, siren, disarm and notification results with WAN unplugged.",
    "mains": "Record each powered component and a real alarm/disarm cycle on UPS power.",
    "ups-runtime": "Record measured minutes to UPS low-battery or shutdown, load, and clock recovery.",
    "contacts": "Record both recipients' actual receipt, acknowledgement and escalation results.",
    "crash-recovery": "Record incident, persisted deadline, retried alert and siren state after restart.",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS commissioning_observation (
    id INTEGER PRIMARY KEY, recorded_at TEXT NOT NULL, actor TEXT NOT NULL,
    check_name TEXT NOT NULL, result TEXT NOT NULL, evidence TEXT NOT NULL
)
"""


def commission_record(
    database: Path,
    *,
    action: str,
    actor: str,
    check: str | None = None,
    result: str | None = None,
    evidence: str | None = None,
) -> dict:
    """Record an operator observation or show the current kit's evidence.

    Use only behind the daemon's authenticated operator socket. This table lives
    in the alarm database so SQLite backup includes the record. A kit entry
    starts a new baseline; observations for previous hardware are kept on disk.
    """
    if action not in ("set", "show"):
        raise ValueError("choose set or show for the commissioning record")
    if action == "set":
        if not isinstance(check, str) or check not in CHECKS:
            raise ValueError("choose one of: " + ", ".join(CHECKS))
        if result not in ("pass", "fail", "pending"):
            raise ValueError("choose pass, fail or pending")
        if not isinstance(evidence, str) or not 1 <= len(evidence.strip()) <= 2000:
            raise ValueError("supply observations in --evidence (1 to 2000 characters)")
        evidence = evidence.strip()
        if not evidence.isprintable():
            raise ValueError("evidence must be a single line of plain text")
    elif any(value is not None for value in (check, result, evidence)):
        raise ValueError("show does not accept check, result or evidence")

    uri = Path(database).resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db, db:
        db.execute(_SCHEMA)
        if action == "set":
            db.execute(
                "INSERT INTO commissioning_observation(recorded_at, actor, check_name, result,"
                " evidence) VALUES(strftime('%Y-%m-%dT%H:%M:%fZ','now'), ?, ?, ?, ?)",
                (actor, check, result, evidence),
            )
        rows = db.execute(
            "SELECT check_name, result, evidence, recorded_at, actor FROM commissioning_observation"
            " WHERE id IN (SELECT MAX(id) FROM commissioning_observation WHERE id >="
            " COALESCE((SELECT MAX(id) FROM commissioning_observation WHERE check_name='kit'), 0)"
            " GROUP BY check_name)"
        ).fetchall()
    checks = {name: {"result": "pending", "instructions": note} for name, note in CHECKS.items()}
    for name, recorded_result, note, timestamp, operator in rows:
        if name in checks:
            checks[name].update(result=recorded_result, evidence=note, at=timestamp, actor=operator)
    return {
        "ok": True,
        "kit": KIT.copy(),
        "checks": checks,
        "complete": all(row["result"] == "pass" for row in checks.values()),
    }
