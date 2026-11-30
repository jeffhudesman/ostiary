"""The daemon's SQLite journal. Sending a notification happens after commit."""

import fcntl
import json
import os
import sqlite3
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4


@dataclass(frozen=True)
class Notice:
    kind: str
    message: str
    incident_id: str | None = None
    dedupe_key: str | None = None
    zone: str | None = None
    incident_at: float | None = None


@dataclass(frozen=True)
class Pending:
    id: int
    kind: str
    message: str
    incident_id: str | None
    dedupe_key: str
    created_at: float
    zone: str | None
    incident_at: float | None


@dataclass(frozen=True)
class PinRecord:
    salt: bytes = field(repr=False)
    digest: bytes = field(repr=False)
    failures: int
    locked_until: float | None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS contact_test (
    run_id TEXT NOT NULL, contact TEXT NOT NULL CHECK(contact IN ('primary','secondary')),
    started_at REAL NOT NULL, expires_at INTEGER NOT NULL, confirmed_at REAL,
    outbox_id INTEGER NOT NULL UNIQUE, PRIMARY KEY(run_id,contact)
);
CREATE TABLE IF NOT EXISTS snapshot (
    id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, at REAL NOT NULL, source TEXT NOT NULL,
    actor TEXT NOT NULL, event TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS used_nonce (nonce TEXT PRIMARY KEY NOT NULL);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY, created_at REAL NOT NULL, kind TEXT NOT NULL,
    message TEXT NOT NULL, incident_id TEXT, dedupe_key TEXT UNIQUE NOT NULL,
    zone TEXT, incident_at REAL, delivered_at REAL, skipped_at REAL
);
CREATE INDEX IF NOT EXISTS undelivered ON outbox(id)
    WHERE delivered_at IS NULL AND skipped_at IS NULL;
CREATE TABLE IF NOT EXISTS keypad_pin (
    id INTEGER PRIMARY KEY CHECK(id=1),
    salt BLOB NOT NULL, digest BLOB NOT NULL,
    failures INTEGER NOT NULL DEFAULT 0, locked_until REAL
);
"""


class Store:
    """One synchronous writer in the asyncio service. CLI clients use its socket."""

    def __init__(self, path: str | Path):
        self._resources = ExitStack()
        try:
            if str(path) != ":memory:":
                filename = Path(path)
                filename.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                # SQLite inherits the database file's permissions for its WAL and SHM.
                fd = os.open(filename, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
                self._resources.enter_context(os.fdopen(fd, "r+b"))
                # SQLite serializes writes, but two daemons would each cache their own State.
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise BlockingIOError("another Ostiary daemon owns this database") from exc
            self._db = sqlite3.connect(path)
            self._resources.callback(self._db.close)
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=FULL")
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2):
                raise ValueError(f"unsupported Ostiary database version {version}")
            self._db.executescript(
                "BEGIN IMMEDIATE;\n" + _SCHEMA + "\nPRAGMA user_version=2; COMMIT;"
            )
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self._resources.close()

    def load(self) -> dict[str, Any] | None:
        row = self._db.execute("SELECT body FROM snapshot WHERE id=1").fetchone()
        return None if row is None else json.loads(row[0])

    def _add_audit(self, at: float, source: str, actor: str, event: str, detail: str) -> None:
        self._db.execute(
            "INSERT INTO audit(at,source,actor,event,detail) VALUES (?,?,?,?,?)",
            (at, source, actor, event, detail),
        )

    def audit(self, at: float, source: str, actor: str, event: str, detail: str = "") -> None:
        with self._db:
            self._add_audit(at, source, actor, event, detail)

    def commit(
        self,
        snapshot: dict[str, Any],
        *,
        at: float,
        source: str,
        actor: str,
        event: str,
        detail: str = "",
        notices: Sequence[Notice] = (),
        nonce: str | None = None,
    ) -> bool:
        """Commit a transition atomically; a repeated nonce only adds an audit entry."""
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            if nonce is not None:
                claimed = self._db.execute(
                    "INSERT INTO used_nonce(nonce) VALUES (?) ON CONFLICT(nonce) DO NOTHING",
                    (nonce,),
                )
                if not claimed.rowcount:
                    self._add_audit(at, source, actor, "replay_rejected", event)
                    return False
            self._db.execute(
                "INSERT INTO snapshot(id,body) VALUES(1,?) "
                "ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                (json.dumps(snapshot, allow_nan=False, separators=(",", ":")),),
            )
            self._add_audit(at, source, actor, event, detail)
            for notice in notices:
                self._db.execute(
                    "INSERT INTO outbox(created_at,kind,message,incident_id,dedupe_key,"
                    "zone,incident_at) VALUES(?,?,?,?,?,?,?)",
                    (
                        at,
                        notice.kind,
                        notice.message,
                        notice.incident_id,
                        notice.dedupe_key or uuid4().hex,
                        notice.zone,
                        notice.incident_at,
                    ),
                )
        return True

    def create_contact_test(self, run_id: str, at: float, expires: int, actor: str) -> None:
        with self._db:
            for contact in ("primary", "secondary"):
                queued = self._db.execute(
                    "INSERT INTO outbox(created_at,kind,message,dedupe_key) "
                    "VALUES(?,'contact_test','',?)",
                    (at, f"test/{run_id}/{contact}"),
                )
                self._db.execute(
                    "INSERT INTO contact_test(run_id,contact,started_at,expires_at,outbox_id) "
                    "VALUES(?,?,?,?,?)",
                    (run_id, contact, at, expires, queued.lastrowid),
                )
            self._add_audit(at, "cli", actor, "contact_test_started", run_id)

    def contact_test_rows(self) -> list[dict]:
        rows = self._db.execute(
            "SELECT c.*, o.delivered_at FROM contact_test c JOIN outbox o ON o.id=c.outbox_id "
            "WHERE c.run_id=(SELECT run_id FROM contact_test ORDER BY outbox_id DESC LIMIT 1)"
        )
        return [dict(row) for row in rows]

    def confirm_contact_test(self, run_id: str, contact: str, now: float) -> bool:
        with self._db:
            updated = self._db.execute(
                "UPDATE contact_test SET confirmed_at=? WHERE run_id=? AND contact=? "
                "AND confirmed_at IS NULL AND started_at<=? AND expires_at>? "
                "AND run_id=(SELECT run_id FROM contact_test ORDER BY outbox_id DESC LIMIT 1)",
                (now, run_id, contact, now, now),
            )
            if updated.rowcount:
                self._add_audit(now, "ntfy", contact, "contact_test_confirmed", run_id)
            return bool(updated.rowcount)

    def pending(
        self, limit: int = 32, *, after_id: int = 0, contact_tests: bool | None = None
    ) -> list[Pending]:
        rows = self._db.execute(
            "SELECT id,kind,message,incident_id,dedupe_key,created_at,zone,incident_at "
            "FROM outbox WHERE delivered_at IS NULL AND skipped_at IS NULL AND id>? "
            "AND (? IS NULL OR (kind='contact_test')=?) ORDER BY id LIMIT ?",
            (after_id, contact_tests, contact_tests, limit),
        )
        return [Pending(**dict(row)) for row in rows]

    def delivered(self, id: int, at: float) -> None:
        with self._db:
            self._db.execute(
                "UPDATE outbox SET delivered_at=? WHERE id=? "
                "AND delivered_at IS NULL AND skipped_at IS NULL",
                (at, id),
            )

    def skipped(self, id: int, at: float) -> None:
        """Retire a stale escalation without claiming that it reached the recipient."""
        with self._db:
            self._db.execute(
                "UPDATE outbox SET skipped_at=? WHERE id=? "
                "AND delivered_at IS NULL AND skipped_at IS NULL",
                (at, id),
            )

    def pin_record(self) -> PinRecord | None:
        row = self._db.execute(
            "SELECT salt,digest,failures,locked_until FROM keypad_pin WHERE id=1"
        ).fetchone()
        return None if row is None else PinRecord(**dict(row))

    def set_pin_hash(self, salt: bytes, digest: bytes, at: float, source: str, actor: str) -> None:
        with self._db:
            self._db.execute(
                "INSERT INTO keypad_pin(id,salt,digest) VALUES(1,?,?) ON CONFLICT(id) "
                "DO UPDATE SET salt=excluded.salt,digest=excluded.digest,failures=0,locked_until=NULL",
                (salt, digest),
            )
            self._add_audit(at, source, actor, "pin_set", "")

    def pin_attempt(
        self,
        failures: int,
        locked_until: float | None,
        at: float,
        source: str,
        actor: str,
        event: str,
    ) -> None:
        with self._db:
            self._db.execute(
                "UPDATE keypad_pin SET failures=?,locked_until=? WHERE id=1",
                (failures, locked_until),
            )
            self._add_audit(at, source, actor, event, "")
