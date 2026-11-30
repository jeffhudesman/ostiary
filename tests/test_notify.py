"""Check the real HTTP publish path against an ntfy-compatible local receiver."""

from contextlib import asynccontextmanager

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from ostiary.io.notify import NotifyConfig, deliver_pending, sign_ack, verify_ack
from ostiary.store import Notice, Store

INCIDENT = "5c22b704544345a391dd0b546f7fa81e"
KEY = bytes(range(32))
ACTIVE = {"state": {"phase": "triggered", "incident_id": INCIDENT, "acknowledged": False}}


def test_only_incident_and_expiry_signed_by_issuer_are_accepted():
    token = sign_ack(KEY, INCIDENT, 150)
    assert verify_ack(KEY, INCIDENT, 150, token, 149.9)
    assert not verify_ack(KEY, INCIDENT, 150, token, 150)
    assert not verify_ack(KEY, INCIDENT + "1", 150, token, 125)
    assert not verify_ack(KEY, INCIDENT, 160, token, 125)
    assert not verify_ack(KEY, INCIDENT, 150, "invalid token", 125)


def enqueue(store):
    store.commit(
        ACTIVE,
        at=101,
        actor="door",
        source="mqtt",
        event="triggered",
        notices=[Notice("alarm", "", INCIDENT, "first", "Door", 100)],
    )
    store.commit(
        ACTIVE,
        at=105,
        actor="timer",
        source="clock",
        event="escalated",
        notices=[Notice("escalation", "", INCIDENT, "second", "Door", 100)],
    )


@asynccontextmanager
async def receiver(handler):
    app = web.Application()
    app.router.add_post("/", handler)
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        config = NotifyConfig(
            base_url=str(server.make_url("/")),
            topic="primary",
            escalation_topic="backup",
            ack_url="https://alarm.example.ts.net/ack",
            ack_ttl=120,
        )
        yield session, config


def receipt(topic):
    return web.json_response({"id": "test-receipt", "event": "message", "topic": topic})


@pytest.mark.asyncio
async def test_outbox_recovery_after_publish_before_receipt_is_saved(tmp_path, monkeypatch):
    sent = []

    async def ntfy(request):
        assert request.headers["Authorization"] == "Bearer ntfy-token"
        payload = await request.json()
        sent.append(payload)
        return receipt(payload["topic"])

    def power_cut(*args):
        raise RuntimeError("power cut")

    db = tmp_path / "state.sqlite"
    async with receiver(ntfy) as (session, config):
        store = Store(db)
        enqueue(store)
        monkeypatch.setattr(store, "delivered", power_cut)
        with pytest.raises(RuntimeError, match="power cut"):
            await deliver_pending(store, config, session, "ntfy-token", KEY, lambda: 110)
        store.close()
        (action,) = sent[0]["actions"]
        assert action["method"] == "POST"
        assert action["url"] == f"{config.ack_url}/{INCIDENT}"
        assert action["label"] == "Acknowledge"
        expiry = int(action["headers"]["X-Ostiary-Expiry"])
        token = action["headers"]["Authorization"].removeprefix("Bearer ")
        assert verify_ack(KEY, INCIDENT, expiry, token, 111)

        # Recover after local disarm and a new incident; send the original alert
        # with its status at dispatch, and suppress its obsolete escalation.
        store = Store(db)
        store.commit(
            {"state": {"phase": "triggered", "incident_id": "new"}},
            at=115,
            actor="door",
            source="mqtt",
            event="triggered",
        )
        assert await deliver_pending(store, config, session, "ntfy-token", KEY, lambda: 400)
        assert store.pending() == []
        store.close()

    assert [p["topic"] for p in sent] == ["primary", "primary"]
    first, retry = (p["message"] for p in sent)
    for message in first, retry:
        assert INCIDENT in message and "Ref first" in message
        assert "00:01:40 UTC" in message  # original incident time
    assert "Closed as of 1970-01-01 00:06:40 UTC" in retry
    assert "actions" not in sent[1]


@pytest.mark.asyncio
async def test_primary_failure_does_not_block_escalation_or_lose_primary_alert():
    failure = True
    topics = []

    async def ntfy(request):
        body = await request.json()
        topic = body["topic"]
        topics.append(topic)
        if topic == "primary" and failure:
            return web.Response(status=503)
        return receipt(topic)

    async with receiver(ntfy) as (session, config):
        store = Store(":memory:")
        enqueue(store)
        assert not await deliver_pending(store, config, session, "ntfy-token", KEY, lambda: 110)
        assert [p.dedupe_key for p in store.pending()] == ["first"]
        failure = False
        assert await deliver_pending(store, config, session, "ntfy-token", KEY, lambda: 111)
        assert not store.pending()
        store.close()
    assert topics == ["primary", "backup", "primary"]
