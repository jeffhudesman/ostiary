import asyncio
import json
import os
import stat
import sys
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ostiary.cli import main
from ostiary.io.local import ack_app, ack_server, disarm_button, local_control
from ostiary.io.notify import sign_ack


async def test_cli_uses_kernel_identity_and_reports_refusals(tmp_path, capsys):
    path = tmp_path / "control.sock"
    calls = []

    async def command(request, source, actor):
        calls.append((request, source, actor))
        return {"ok": request["op"] != "arm", "detail": "front door open"}

    async with local_control(path, command):
        assert stat.S_IMODE(path.stat().st_mode) == 0o660
        arm = ["--socket", str(path), "arm", "home", "--bypass", "garage"]
        assert await asyncio.to_thread(main, arm) == 1
        assert "front door open" in capsys.readouterr().out
        assert await asyncio.to_thread(main, ["--socket", str(path), "disarm"]) == 0
        assert calls == [
            ({"op": "arm", "mode": "home", "bypass": ["garage"]}, "cli", f"uid:{os.getuid()}"),
            ({"op": "disarm"}, "cli", f"uid:{os.getuid()}"),
        ]
        reader, writer = await asyncio.open_unix_connection(path)
        writer.write(b'{"op":"disarm","actor":"someone else"}\n')
        await writer.drain()
        assert json.loads(await reader.readline())["ok"] is False
        writer.close()
        await writer.wait_closed()
        assert len(calls) == 2
        with pytest.raises(BlockingIOError):
            async with local_control(path, command):
                pytest.fail("second daemon stole live socket")
    assert not path.exists()


async def test_unsafe_runtime_directory_refused(tmp_path):
    tmp_path.chmod(0o770)
    with pytest.raises(PermissionError):
        async with local_control(tmp_path / "control.sock", None):
            pytest.fail("socket in a writable shared directory")


async def test_ack_routes_and_replay():
    key = b"test only"
    acknowledged = []
    rejected = []

    async def ack(incident):
        if incident != "alarm-1" or incident in acknowledged:
            return False
        acknowledged.append(incident)
        return True

    async def deny(reason):
        rejected.append(reason)

    async with TestClient(TestServer(ack_app(key, ack, deny, lambda: 123))) as client:

        def headers(incident, until=150):
            return {
                "Authorization": "Bearer " + sign_ack(key, incident, until),
                "X-Ostiary-Expiry": str(until),
            }

        assert (await client.get("/ack/alarm-1")).status == 405
        assert (await client.post("/disarm", headers=headers("alarm-1"))).status == 404
        assert (await client.post("/ack/alarm-1")).status == 403
        assert (await client.post("/ack/alarm-1", headers=headers("alarm-2"))).status == 403
        assert (await client.post("/ack/alarm-1", headers=headers("alarm-1", 123))).status == 403
        assert (await client.post("/ack/alarm-0", headers=headers("alarm-0"))).status == 409
        assert (await client.post("/ack/alarm-1", headers=headers("alarm-1"))).status == 204
        assert (await client.post("/ack/alarm-1", headers=headers("alarm-1"))).status == 409
        assert acknowledged == ["alarm-1"]
        assert len(rejected) == 5
    with pytest.raises(ValueError, match="loopback"):
        async with ack_server("0.0.0.0", 0, key, ack, deny):
            pytest.fail("wildcard ack listener")


async def test_gpio_press_delivers_local_disarm_from_pin_thread(monkeypatch):
    called = asyncio.Event()
    events = []
    buttons = []

    class TestButton:
        def __init__(self, pin, *, pull_up, bounce_time):
            assert (pin, pull_up, bounce_time) == (17, True, 0.1)
            buttons.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            assert self.when_pressed is None

    async def command(request, source, actor):
        events.append((request, source, actor))
        called.set()
        return {"ok": True}

    monkeypatch.setitem(sys.modules, "gpiozero", SimpleNamespace(Button=TestButton))
    async with disarm_button(17, command):
        await asyncio.to_thread(buttons[0].when_pressed)
        await asyncio.wait_for(called.wait(), timeout=1)
    assert events == [({"op": "disarm"}, "gpio", "bcm:17")]
