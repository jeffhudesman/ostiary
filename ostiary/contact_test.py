"""A short-lived delivery test, independent of alarm incidents and their acknowledgements."""

import hashlib
import hmac
import re
from uuid import uuid4

from .store import Store


def status(store: Store, now: float) -> dict:
    rows = store.contact_test_rows()
    if not rows:
        return {
            "run_id": None,
            "started_at": None,
            "expires_at": None,
            "state": "not_started",
            "contacts": {},
        }
    first = rows[0]
    contacts = {}
    for row in rows:
        state = "queued"
        if row["delivered_at"] is not None:
            state = "received_by_ntfy"
        if row["confirmed_at"] is not None:
            state = "confirmed"
        contacts[row["contact"]] = state
    state = "pending"
    if all(value == "confirmed" for value in contacts.values()):
        state = "confirmed"
    elif not first["started_at"] <= now < first["expires_at"]:
        state = "expired"
    return {
        "run_id": first["run_id"],
        "started_at": first["started_at"],
        "expires_at": first["expires_at"],
        "state": state,
        "contacts": contacts,
    }


def start(store: Store, now: float, ttl: int = 600, *, actor: str = "local_operator") -> dict:
    if ttl < 1:
        raise ValueError("test lifetime must be positive")
    current = status(store, now)
    if current["state"] != "pending":
        store.create_contact_test(uuid4().hex, now, int(now) + ttl, actor)
        return status(store, now)
    return current


def confirm(store: Store, run_id: str, contact: str, now: float) -> bool:
    return store.confirm_contact_test(run_id, contact, now)


def signature(key: bytes, run_id: str, contact: str, expiry: int) -> str:
    message = f"ostiary/contact-test/v1\n{run_id}\n{contact}\n{expiry}".encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def verify(key: bytes, run_id: str, contact: str, expiry: int, token: str, now: float) -> bool:
    return (
        now < expiry
        and re.fullmatch(r"[0-9a-f]{64}", token) is not None
        and hmac.compare_digest(signature(key, run_id, contact, expiry), token)
    )
