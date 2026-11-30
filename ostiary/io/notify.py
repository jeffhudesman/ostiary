"""Durable ntfy delivery and short-lived, incident-scoped acknowledgement tokens."""

import asyncio
import hashlib
import hmac
import logging
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from urllib.parse import quote, urlsplit

import aiohttp
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ostiary import contact_test
from ostiary.store import Pending, Store

log = logging.getLogger(__name__)


class NotifyConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    base_url: str
    topic: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    escalation_topic: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    ack_url: str
    ack_ttl: int = Field(default=600, ge=1, le=86400)

    @field_validator("base_url", "ack_url")
    @classmethod
    def check_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            not parsed.hostname
            or parsed.scheme != "https"
            and not (parsed.scheme == "http" and loopback)
        ):
            raise ValueError("use HTTPS or HTTP on loopback")
        if (
            parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("URL must not contain credentials, a query, or a fragment")
        return value.rstrip("/")

    @model_validator(mode="after")
    def check_routes(self) -> "NotifyConfig":
        if urlsplit(self.ack_url).scheme != "https" or not self.ack_url.endswith("/ack"):
            raise ValueError(
                "ack_url must be the HTTPS Tailscale acknowledgement route ending /ack"
            )
        if self.topic == self.escalation_topic:
            raise ValueError("the second contact needs a separate escalation topic")
        return self


def sign_ack(key: bytes, incident_id: str, expiry: int) -> str:
    payload = f"ostiary/ack/v1\n{incident_id}\n{expiry}".encode()
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def verify_ack(key: bytes, incident_id: str, expiry: int, token: str, now: float) -> bool:
    return (
        now < expiry
        and re.fullmatch(r"[0-9a-f]{64}", token) is not None
        and hmac.compare_digest(sign_ack(key, incident_id, expiry), token)
    )


def _stamp(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def notification(
    item: Pending,
    state: dict,
    config: NotifyConfig,
    ack_key: bytes,
    now: float,
) -> dict | None:
    escalation = item.kind == "escalation"
    active = bool(item.incident_id) and (
        state.get("incident_id") == item.incident_id and state.get("phase") == "triggered"
    )
    acknowledged = active and state.get("acknowledged", False)
    if escalation and (not active or acknowledged):
        return None

    topic = config.escalation_topic if escalation else config.topic
    body = {"topic": topic, "title": f"Ostiary · {item.kind}", "priority": 5 if active else 3}
    timestamp = _stamp(item.incident_at if item.incident_at is not None else item.created_at)
    if item.incident_id:
        status = ("acknowledged" if acknowledged else "triggered") if active else "closed"
        body["message"] = (
            f"{item.zone or 'Alarm'} · {timestamp}\nIncident {item.incident_id}\n"
            f"{status.capitalize()} as of {_stamp(now)}\nRef {item.dedupe_key}"
        )
        if active and not acknowledged:
            expiry = int(now) + config.ack_ttl
            body["actions"] = [
                {
                    "action": "http",
                    "label": "Acknowledge",
                    "method": "POST",
                    "url": f"{config.ack_url}/{quote(item.incident_id, safe='')}",
                    "headers": {
                        "Authorization": "Bearer " + sign_ack(ack_key, item.incident_id, expiry),
                        "X-Ostiary-Expiry": str(expiry),
                    },
                }
            ]
    else:
        body["message"] = f"{item.message}\n{timestamp} · Ref {item.dedupe_key}"
    return body


def contact_notification(
    item: Pending,
    store: Store,
    config: NotifyConfig,
    key: bytes,
    now: float,
) -> dict | None:
    run = contact_test.status(store, now)
    if run["state"] != "pending":
        return None
    run_id = run["run_id"]
    for contact, state in run["contacts"].items():
        if item.dedupe_key == f"test/{run_id}/{contact}" and state == "queued":
            expiry = run["expires_at"]
            return {
                "topic": config.topic if contact == "primary" else config.escalation_topic,
                "title": "Ostiary contact test",
                "message": f"{contact.capitalize()} contact test. Tap Confirm test before "
                f"{_stamp(expiry)}.\nRef {item.dedupe_key}",
                "priority": 3,
                "actions": [
                    {
                        "action": "http",
                        "label": "Confirm test",
                        "method": "POST",
                        "url": f"{config.ack_url.removesuffix('/ack')}/contact-test/{run_id}/{contact}",
                        "headers": {
                            "Authorization": "Bearer "
                            + contact_test.signature(key, run_id, contact, expiry),
                            "X-Ostiary-Expiry": str(expiry),
                        },
                    }
                ],
            }
    return None


async def deliver_pending(
    store: Store,
    config: NotifyConfig,
    session: aiohttp.ClientSession,
    token: str,
    ack_key: bytes,
    clock: Callable[[], float],
    *,
    contact_tests: bool | None = None,
) -> bool:
    """Attempt both contacts even when one topic is unavailable."""
    blocked = set()
    after = 0
    while rows := store.pending(32, after_id=after, contact_tests=contact_tests):
        for item in rows:
            after = item.id
            testing = item.kind == "contact_test"
            if testing:
                body = contact_notification(item, store, config, ack_key, clock())
            else:
                state = (store.load() or {}).get("state", {})
                body = notification(item, state, config, ack_key, clock())
            if body is None:
                store.skipped(item.id, clock())
                continue
            topic = body["topic"]
            if (testing, topic) in blocked:
                continue
            try:
                async with session.post(
                    config.base_url + "/",
                    json=body,
                    headers={"Authorization": f"Bearer {token}"},
                    allow_redirects=False,
                ) as response:
                    # A redirect or login page is not an ntfy message receipt.
                    if response.status != 200:
                        raise ValueError("unexpected HTTP status")
                    receipt = await response.json()
                    if not isinstance(receipt, dict) or not (
                        receipt.get("id")
                        and receipt.get("event") == "message"
                        and receipt.get("topic") == topic
                    ):
                        raise ValueError("unexpected ntfy receipt")
            except (aiohttp.ClientError, OSError, TimeoutError, ValueError):
                # Exception text, URLs and response bodies may contain credentials.
                log.warning("ntfy did not confirm %s notification %s", item.kind, item.id)
                blocked.add((testing, topic))
                continue
            store.delivered(item.id, clock())
        await asyncio.sleep(0)
    return not blocked


async def run_notifier(
    store: Store,
    config: NotifyConfig,
    token: str,
    ack_key: bytes,
    clock: Callable[[], float] = time.time,
) -> None:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6)) as session:

        async def worker(contact_tests: bool):
            backoff = 1
            while True:
                success = await deliver_pending(
                    store,
                    config,
                    session,
                    token,
                    ack_key,
                    clock,
                    contact_tests=contact_tests,
                )
                backoff = 1 if success else min(backoff * 2, 30)
                await asyncio.sleep(backoff)

        # A stalled test publish or retry never holds up alarm traffic.
        async with asyncio.TaskGroup() as workers:
            workers.create_task(worker(False))
            workers.create_task(worker(True))
