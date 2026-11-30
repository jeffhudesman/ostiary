"""Commission a simulated household through the installed CLI, daemon and real Mosquitto."""

import asyncio
import os
import secrets
from urllib.parse import urlsplit

import aiohttp
import aiomqtt
import pytest
import yaml
from aiohttp import web
from aiohttp.test_utils import TestServer
from daemon_helpers import BIN, cli, daemon, wait_status


async def labeled_setup(template, output, label):
    # Edit the template's one sensor label; accept the remaining deployment settings.
    answers = [
        "yes",
        "",
        "",
        label,
        "",
        "",
        "",
        "",
        "",
        "",  # edit sensor
        "no",
        "",
        "",
        "",
        "",  # finish devices and retain both ntfy destinations
        "no",
        "yes",  # no hardware keypad on this bench; accept preview
    ]
    proc = await asyncio.create_subprocess_exec(
        str(BIN / "ostiary"),
        "setup",
        "--from-config",
        str(template),
        "--output",
        str(output),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(
        proc.communicate(("\n".join(answers) + "\n").encode()), 10
    )
    assert proc.returncode == 0, (stdout + stderr).decode()
    assert yaml.safe_load(output.read_text())["sensors"][0]["label"] == label


async def wait_contacts(sock, expected):
    async with asyncio.timeout(15):
        while True:
            result = await cli(sock, "--json", "contacts", "status")
            if result["contacts"] == expected:
                return result
            await asyncio.sleep(0.1)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_household_commissioning(tmp_path, mqtt_broker, unused_tcp_port):
    if os.getuid() == 0:
        pytest.skip("run service integration as an unprivileged account")
    host, port, username, password = mqtt_broker
    template, config, env_file, sock = (
        tmp_path / name for name in ("kit.yaml", "house.yaml", "env", "ctl")
    )
    token = secrets.token_hex(16)
    env_file.touch(mode=0o600)
    env_file.write_text(
        f"MQTT_PASSWORD={password}\nNTFY_TOKEN={token}\n"
        f"ACK_HMAC_KEY={secrets.token_hex(32)}\nMQTT_HMAC_KEY={secrets.token_hex(32)}\n"
    )
    deliveries = asyncio.Queue()

    async def receive(request):
        assert request.headers["Authorization"] == "Bearer " + token
        body = await request.json()
        if body["title"] == "Ostiary contact test":
            deliveries.put_nowait(body)
        return web.json_response(
            {"id": secrets.token_hex(8), "topic": body["topic"], "event": "message"}
        )

    app = web.Application()
    app.router.add_post("/", receive)
    async with (
        TestServer(app) as ntfy,
        aiomqtt.Client(host, port, username=username, password=password) as bridge,
        aiohttp.ClientSession() as phone,
    ):
        template.write_text(
            yaml.safe_dump(
                {
                    "mqtt": {"host": host, "port": port, "username": username},
                    "notify": {
                        "base_url": str(ntfy.make_url("/")),
                        "topic": "parents",
                        "escalation_topic": "neighbor",
                        "ack_url": "https://pi.example.ts.net/ack",
                        "ack_port": unused_tcp_port,
                    },
                    "sensors": [
                        {
                            "name": "entrance",
                            "device": "radio_1",
                            "model": "test contact",
                            "kind": "entry",
                            "property": "contact",
                            "report_interval": 60,
                            "margin": 30,
                        }
                    ],
                    "socket": str(sock),
                    "database": str(tmp_path / "alarm.db"),
                }
            )
        )
        label = "Mudroom door"
        await labeled_setup(template, config, label)
        await bridge.publish("zigbee2mqtt/bridge/state", '{"state":"online"}', qos=1, retain=True)
        async with daemon(config, env_file) as proc:
            await wait_status(proc, sock, lambda s: s["links"]["coordinator"])
            doctor = await cli(sock, "--json", "doctor")
            assert doctor["ok"] and any(label in message for message in doctor["actions"])
            topic = "zigbee2mqtt/radio_1"
            await bridge.publish(topic, '{"contact":true}', qos=1)
            await wait_status(proc, sock, lambda s: s["zones"]["entrance"] == "closed")
            start = await cli(sock, "--json", "walk", "start")
            assert start["active"] and start["steps"][0]["step"] == "activate"
            assert start["steps"][0]["label"] == label
            denied = await cli(sock, "--json", "arm", "away")
            assert not denied["ok"] and denied["phase"] == "disarmed"
            await bridge.publish(topic, '{"contact":false}', qos=1)
            await wait_status(proc, sock, lambda s: s["zones"]["entrance"] == "open")
            assert (await cli(sock, "--json", "walk", "status"))["steps"][0]["step"] == "clear"
            await bridge.publish(topic, '{"contact":true,"battery":8}', qos=1)
            await wait_status(proc, sock, lambda s: s["zones"]["entrance"] == "closed")
            walk = await cli(sock, "--json", "walk", "status")
            assert walk["state"] == "passed" and not walk["active"]
            doctor = await cli(sock, "--json", "doctor")
            assert any(label in action and "battery" in action for action in doctor["actions"])

            test = await cli(sock, "--json", "contacts", "start")
            assert test["state"] == "pending" and test["run_id"]
            pushes = [await asyncio.wait_for(deliveries.get(), 15) for _ in range(2)]
            assert {push["topic"] for push in pushes} == {"parents", "neighbor"}
            await wait_contacts(sock, dict.fromkeys(("primary", "secondary"), "received_by_ntfy"))
            for push in pushes:
                who = "primary" if push["topic"] == "parents" else "secondary"
                (button,) = push["actions"]
                path = urlsplit(button["url"]).path
                assert path == f"/contact-test/{test['run_id']}/{who}"
                async with phone.post(
                    f"http://127.0.0.1:{unused_tcp_port}{path}", headers=button["headers"]
                ) as response:
                    assert response.status == 204
            confirmed = await wait_contacts(
                sock, dict.fromkeys(("primary", "secondary"), "confirmed")
            )
            assert confirmed["state"] == "confirmed"
            assert (await cli(sock, "status"))["phase"] == "disarmed"
