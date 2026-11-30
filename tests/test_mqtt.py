import asyncio
import contextlib
import json
from unittest.mock import AsyncMock

import aiomqtt
import pytest

from ostiary.io.mqtt import BASE, COMMAND, MqttAdapter, sign_arm


def adapter(**overrides):
    params = {
        "host": "localhost",
        "port": 1883,
        "username": "test",
        "password": "unused",
        "secret": bytes(32),
        "sensors": {"door": ("hall", "contact"), "pir": ("room", "occupancy")},
        "siren": "warning",
        "on_report": AsyncMock(),
        "on_command": AsyncMock(),
        "on_link": AsyncMock(),
        "siren_seconds": lambda: 30,
        "clock": lambda: 1000,
    }
    return MqttAdapter(**{**params, **overrides})


async def test_device_identity_freshness_and_availability():
    transport = adapter()
    await transport.handle(f"{BASE}/bridge/state", b'{"state":"online"}', True)
    for device, data, retained in [
        ("alien", b'{"contact":false}', False),
        ("door", b'{"contact":false}', True),
        ("door", b'{"contact":true,"last_seen":1001}', False),
        ("door", b'{"contact":false,"last_seen":"broken"}', False),
        ("door", b'{"contact":"false","battery":true}', False),
    ]:
        await transport.handle(f"{BASE}/{device}", data, retained)
    transport.on_report.assert_not_awaited()
    await transport.handle(f"{BASE}/door", b'{"contact":false,"last_seen":999}', False)
    transport.on_report.assert_awaited_with("hall", True, None, None, 999)
    await transport.handle(f"{BASE}/door", b'{"battery":73}', False)
    transport.on_report.assert_awaited_with("hall", None, None, 73, 1000)
    await transport.handle(f"{BASE}/door/availability", b'{"state":"offline"}', True)
    transport.on_report.assert_awaited_with("hall", None, False, None, None)
    await transport.handle(f"{BASE}/pir", b'{"occupancy":true}', False)
    transport.on_report.assert_awaited_with("room", True, None, None, 1000)


async def test_mqtt_only_authenticates_short_lived_nonretained_arm():
    transport = adapter()
    nonce = "a" * 32
    signed = sign_arm(transport.secret, "away", ("room",), nonce, 1050)
    body = json.loads(signed)
    for payload in [
        json.dumps({**body, "action": "disarm"}).encode(),
        json.dumps({**body, "bypass": ["hall", "room"]}).encode(),
        json.dumps({**body, "mode": "home"}).encode(),
        sign_arm(transport.secret, "away", (), nonce, 900),
        sign_arm(transport.secret, "away", (), nonce, 1061),
        sign_arm(b"wrong", "away", (), nonce, 1050),
        b"{}",
        b"{",
        b"[" * 4000 + b"]" * 4000,
    ]:
        await transport.handle(COMMAND, payload, False)
    await transport.handle(COMMAND, signed, True)
    transport.on_command.assert_not_awaited()
    await transport.handle(COMMAND, signed, False)
    transport.on_command.assert_awaited_once_with("away", ("room",), nonce, 1050)


@pytest.mark.integration
async def test_zigbee_and_siren_across_coordinator_loss(mqtt_broker):
    host, port, user, password = mqtt_broker
    reports, commands, links = asyncio.Queue(), asyncio.Queue(), asyncio.Queue()
    now = [1000]
    transport = adapter(
        host=host,
        port=port,
        username=user,
        password=password,
        on_report=lambda *args: reports.put(args),
        on_command=lambda *args: commands.put(args),
        on_link=lambda *args: links.put(args),
        siren_seconds=lambda: max(0, 1050 - now[0]),
        clock=lambda: now[0],
    )
    with pytest.raises(aiomqtt.MqttCodeError) as denied:
        async with aiomqtt.Client(host, port):
            pytest.fail("broker admitted an anonymous client")
    assert denied.value.rc in (5, 0x87)  # MQTT 3.1.1 and MQTT 5 Not Authorized codes.
    async with aiomqtt.Client(host, port, username=user, password=password) as z2m:
        await z2m.subscribe(f"{BASE}/warning/set")
        await z2m.publish(f"{BASE}/bridge/state", '{"state":"online"}', qos=1, retain=True)
        await z2m.publish(f"{BASE}/door", '{"contact":false}', qos=1, retain=True)
        task = asyncio.create_task(transport.run())
        try:
            async with asyncio.timeout(10):

                async def siren():
                    msg = await anext(aiter(z2m.messages))
                    assert not msg.retain
                    return json.loads(msg.payload)["warning"]

                assert await siren() == {"mode": "emergency", "duration": 50}
                await z2m.publish(f"{BASE}/door", '{"contact":true}', qos=1)
                assert await reports.get() == ("hall", False, None, None, 1000)
                signed = sign_arm(transport.secret, "home", (), "a" * 32, 1020)
                await z2m.publish(COMMAND, signed, qos=1)
                assert await commands.get() == ("home", (), "a" * 32, 1020)
                assert await links.get() == ("mqtt", True)
                assert await links.get() == ("coordinator", True)
                for stamp, expected in [(1021, ("emergency", 29)), (1051, ("stop", 0))]:
                    await z2m.publish(f"{BASE}/bridge/state", '{"state":"offline"}', qos=1)
                    assert await links.get() == ("coordinator", False)
                    now[0] = stamp
                    await z2m.publish(f"{BASE}/bridge/state", '{"state":"online"}', qos=1)
                    assert await links.get() == ("coordinator", True)
                    assert await siren() == {"mode": expected[0], "duration": expected[1]}
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def test_siren_reconciles_new_incident_and_cutoff_during_publish():
    incident, seconds = ["first"], [12]
    transport = adapter(siren_incident=lambda: incident[0], siren_seconds=lambda: seconds[0])
    transport.links["coordinator"] = True
    transport.client = AsyncMock()
    warnings = []

    async def publish(_topic, payload, **_kwargs):
        warnings.append(json.loads(payload)["warning"])
        if len(warnings) == 2:
            seconds[0] = 0

    transport.client.publish.side_effect = publish
    await transport.sync_siren()
    incident[0], seconds[0] = "second", 30
    await transport.sync_siren()
    assert warnings == [
        {"mode": "emergency", "duration": 12},
        {"mode": "emergency", "duration": 30},
        {"mode": "stop", "duration": 0},
    ]
