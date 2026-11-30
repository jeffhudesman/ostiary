import asyncio
from contextlib import suppress
from urllib.parse import urlsplit

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from ostiary import contact_test
from ostiary.io.local import ack_app
from ostiary.io.notify import NotifyConfig, deliver_pending, run_notifier, sign_ack
from ostiary.store import Notice, Store


def config(receiver):
    return NotifyConfig(
        base_url=str(receiver.make_url("/")),
        topic="alarm-first",
        escalation_topic="alarm-second",
        ack_url="https://house.example.ts.net/ack",
    )


def test_contact_run_resumes_persistently_and_invalidates_old_attempts(tmp_path):
    path = tmp_path / "alarm.sqlite"
    store = Store(path)
    assert contact_test.status(store, 50)["state"] == "not_started"
    initial = contact_test.start(store, 50, 10)
    assert initial["contacts"] == {"primary": "queued", "secondary": "queued"}
    assert contact_test.start(store, 51) == initial
    assert len(store.pending()) == 2
    store.close()
    store = Store(path)
    assert contact_test.status(store, 59) == initial
    assert contact_test.status(store, 60)["state"] == "expired"
    assert not contact_test.confirm(store, initial["run_id"], "primary", 60)
    next_run = contact_test.start(store, 61, 10)
    assert next_run["run_id"] != initial["run_id"]
    # A rollback across runs cannot restore an older run's authority.
    assert not contact_test.confirm(store, initial["run_id"], "primary", 55)
    assert not contact_test.confirm(store, next_run["run_id"], "primary", 60)
    store.close()


@pytest.mark.asyncio
async def test_each_contact_confirms_own_run_after_server_receipt(tmp_path):
    sent = {}
    now = 200
    key = b"test-key"
    store = Store(tmp_path / "alarm.db")
    old = contact_test.start(store, 100, 10)
    current = contact_test.start(store, now, 10)
    run_id = current["run_id"]

    async def publish(req):
        body = await req.json()
        sent[body["topic"]] = body
        return web.json_response({"id": "receipt", "event": "message", "topic": body["topic"]})

    rejected = []

    async def reject(reason):
        rejected.append(reason)

    async def confirm(run, contact):
        return contact_test.confirm(store, run, contact, now)

    async def acknowledge(incident):
        pytest.fail("contact test must never acknowledge alarm incidents")

    receiver = web.Application()
    receiver.router.add_post("/", publish)
    app = ack_app(key, acknowledge, reject, lambda: now, confirm_contact=confirm)
    async with (
        TestServer(receiver) as ntfy,
        TestServer(app) as endpoint,
        aiohttp.ClientSession() as session,
    ):
        assert await deliver_pending(store, config(ntfy), session, "token", key, lambda: now)
        assert not store.pending()  # Superseded test rows were retired without publishing.
        assert set(sent) == {"alarm-first", "alarm-second"}
        assert contact_test.status(store, now)["contacts"] == dict.fromkeys(
            ("primary", "secondary"), "received_by_ntfy"
        )

        for topic, contact, other in [
            ("alarm-first", "primary", "secondary"),
            ("alarm-second", "secondary", "primary"),
        ]:
            body = sent[topic]
            assert body["priority"] == 3 and body["title"] == "Ostiary contact test"
            assert old["run_id"] not in body["message"]
            (action,) = body["actions"]
            assert action["label"] == "Confirm test" and action["method"] == "POST"
            path = urlsplit(action["url"]).path
            assert path == f"/contact-test/{run_id}/{contact}"
            headers = action["headers"]
            async with session.post(
                endpoint.make_url(f"/ack/{run_id}"), headers=headers
            ) as invalid:
                assert invalid.status == 403
            wrong = {**headers, "Authorization": "Bearer " + sign_ack(key, run_id, 210)}
            async with session.post(endpoint.make_url(path), headers=wrong) as invalid:
                assert invalid.status == 403
            async with session.post(
                endpoint.make_url(f"/contact-test/{run_id}/{other}"), headers=headers
            ) as invalid:
                assert invalid.status == 403
            async with session.post(endpoint.make_url(path), headers=headers) as result:
                assert result.status == 204
            async with session.post(endpoint.make_url(path), headers=headers) as replay:
                assert replay.status == 409
            if contact == "primary":
                assert contact_test.status(store, now)["state"] == "pending"

        assert contact_test.status(store, now)["state"] == "confirmed"
        now = 210
        async with session.post(endpoint.make_url(path), headers=headers) as expired:
            assert expired.status == 403

    assert rejected
    assert store.load() is None  # No state machine snapshot or alarm incident was created.
    store.close()


@pytest.mark.asyncio
async def test_stalled_test_does_not_delay_real_notification_and_receipt_cannot_undo_confirmation():
    store = Store(":memory:")
    run_id = contact_test.start(store, 100)["run_id"]
    waiting, release, real = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def publish(req):
        body = await req.json()
        if body["title"] == "Ostiary contact test" and body["topic"] == "alarm-first":
            waiting.set()
            await release.wait()
        elif body["title"] == "Ostiary · alarm":
            real.set()
        return web.json_response({"id": "receipt", "event": "message", "topic": body["topic"]})

    receiver = web.Application()
    receiver.router.add_post("/", publish)
    async with TestServer(receiver) as ntfy:
        worker = asyncio.create_task(
            run_notifier(store, config(ntfy), "token", b"key", lambda: 101)
        )
        try:
            await asyncio.wait_for(waiting.wait(), 3)
            # An ntfy client already received the push while the publish HTTP response is delayed.
            assert contact_test.confirm(store, run_id, "primary", 101)
            store.commit(
                {"state": {"phase": "triggered", "incident_id": "incident"}},
                at=101,
                source="zigbee",
                actor="door",
                event="alarm",
                notices=[Notice("alarm", "door", "incident")],
            )
            await asyncio.wait_for(real.wait(), 3)
            release.set()
            async with asyncio.timeout(3):
                while store.pending():
                    await asyncio.sleep(0.01)
            assert contact_test.status(store, 102)["contacts"] == {
                "primary": "confirmed",
                "secondary": "received_by_ntfy",
            }
        finally:
            release.set()
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
    store.close()
