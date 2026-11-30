"""Exercise both installed commands across a real broker and an abrupt daemon restart."""

import asyncio
import json
import os
import secrets
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
import aiomqtt
import pytest
import yaml
from aiohttp import web
from aiohttp.test_utils import TestServer

BIN = Path(sys.executable).parent


@asynccontextmanager
async def daemon(config, env_file):
    proc = await asyncio.create_subprocess_exec(
        str(BIN / "ostiaryd"),
        "--config",
        str(config),
        "--env-file",
        str(env_file),
    )
    try:
        yield proc
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()


async def cli(sock, *args):
    proc = await asyncio.create_subprocess_exec(
        str(BIN / "ostiary"),
        "--socket",
        str(sock),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode == 2:
        raise ConnectionError(stderr.decode())
    assert proc.returncode in (0, 1), stderr.decode()
    return json.loads(stdout)


async def wait_status(proc, sock, match):
    async with asyncio.timeout(15):
        while proc.returncode is None:
            try:
                status = await cli(sock, "status")
            except ConnectionError:
                pass  # The CLI can start before the daemon has created its socket.
            else:
                if match(status):
                    return status
            await asyncio.sleep(0.1)
    pytest.fail(f"daemon exited before readiness, code {proc.returncode}")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_daemon_recovers_alarm_then_accepts_only_current_ack(
    tmp_path,
    mqtt_broker,
    unused_tcp_port,
):
    if os.getuid() == 0:
        pytest.skip("run service integration as an unprivileged account")
    host, port, username, password = mqtt_broker
    config_file, env_file, sock = (tmp_path / name for name in ("alarm.yaml", "alarm.env", "ctl"))
    token = secrets.token_hex(16)
    env_file.touch(mode=0o600)
    env_file.write_text(
        f"MQTT_PASSWORD={password}\nNTFY_TOKEN={token}\n"
        f"ACK_HMAC_KEY={secrets.token_hex(32)}\nMQTT_HMAC_KEY={secrets.token_hex(32)}\n"
    )
    pushes = asyncio.Queue()
    accepting = False

    async def publish(request):
        assert request.headers["Authorization"] == "Bearer " + token
        body = await request.json()
        if body["title"] == "Ostiary · alarm":
            pushes.put_nowait(body)
            if not accepting:
                return web.Response(status=503)
        return web.json_response({"id": "message-id", "event": "message", "topic": body["topic"]})

    receiver = web.Application()
    receiver.router.add_post("/", publish)
    async with (
        TestServer(receiver) as ntfy,
        aiomqtt.Client(host, port, username=username, password=password) as bridge,
    ):
        config_file.write_text(
            yaml.safe_dump(
                {
                    "mqtt": {"host": host, "port": port, "username": username},
                    "notify": {
                        "base_url": str(ntfy.make_url("/")),
                        "topic": "test-home",
                        "escalation_topic": "test-backup",
                        "ack_port": unused_tcp_port,
                        "ack_url": "https://alarm.example.ts.net/ack",
                    },
                    "sensors": [
                        {
                            "name": "door",
                            "device": "contact",
                            "model": "simulated contact",
                            "kind": "entry",
                            "property": "contact",
                            "report_interval": 60,
                            "margin": 30,
                            "entry_delay": 1,
                        }
                    ],
                    "database": str(tmp_path / "alarm.db"),
                    "socket": str(sock),
                    "exit_delay": 1,
                    "escalation_delay": 120,
                }
            )
        )
        await bridge.publish("zigbee2mqtt/bridge/state", '{"state":"online"}', qos=1, retain=True)
        async with daemon(config_file, env_file) as proc:
            await wait_status(proc, sock, lambda s: s["links"].get("coordinator"))
            assert not (await cli(sock, "arm", "away"))["ok"]  # No contact report yet.
            await bridge.publish("zigbee2mqtt/contact", '{"contact":true}', qos=1)
            await wait_status(proc, sock, lambda s: s["zones"]["door"] == "closed")
            assert (await cli(sock, "arm", "away"))["ok"]
            await wait_status(proc, sock, lambda s: s["phase"] == "armed_away")
            await bridge.publish("zigbee2mqtt/contact", '{"contact":false}', qos=1)
            first_push = await asyncio.wait_for(pushes.get(), 15)
            initial = await cli(sock, "status")
            assert initial["phase"] == "triggered"
            assert initial["incident_id"] in first_push["message"]
        # The context killed the daemon while the primary notification was still undelivered.
        accepting = True
        async with daemon(config_file, env_file) as proc, aiohttp.ClientSession() as session:
            recovered = await wait_status(proc, sock, lambda s: s["phase"] == "triggered")
            assert recovered["incident_id"] == initial["incident_id"]
            retried = await asyncio.wait_for(pushes.get(), 15)
            assert retried["message"].split("Ref ")[-1] == first_push["message"].split("Ref ")[-1]
            (action,) = retried["actions"]
            # The phone reaches this callback via Tailscale Serve in deployment.
            target = f"http://127.0.0.1:{unused_tcp_port}" + urlsplit(action["url"]).path
            async with session.post(target, headers=action["headers"]) as response:
                assert response.status == 204
            async with session.post(target, headers=action["headers"]) as replay:
                assert replay.status == 409
            acked = await cli(sock, "status")
            assert acked["acknowledged"] and acked["phase"] == "triggered"
            assert (await cli(sock, "disarm"))["ok"]
            assert (await cli(sock, "status"))["phase"] == "disarmed"
