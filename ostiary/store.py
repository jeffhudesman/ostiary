"""The daemon's SQLite journal. Sending a notification happens after commit."""

import fcntl
import json
import os
import sqlite3
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass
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


_SCHEMA = """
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
            if version not in (0, 1):
                raise ValueError(f"unsupported Ostiary database version {version}")
            self._db.executescript(
                "BEGIN IMMEDIATE;\n" + _SCHEMA + "\nPRAGMA user_version=1; COMMIT;"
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

    def pending(self, limit: int = 32, *, after_id: int = 0) -> list[Pending]:
        rows = self._db.execute(
            "SELECT id,kind,message,incident_id,dedupe_key,created_at,zone,incident_at "
            "FROM outbox WHERE delivered_at IS NULL AND skipped_at IS NULL AND id>? "
            "ORDER BY id LIMIT ?",
            (after_id, limit),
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
