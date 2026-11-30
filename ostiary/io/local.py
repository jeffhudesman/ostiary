"""Local operator controls and the incident-scoped ntfy acknowledgement route."""

import asyncio
import contextlib
import fcntl
import ipaddress
import json
import os
import socket
import stat
import struct
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from aiohttp import web

from .. import contact_test
from ..store import HISTORY_DEFAULT, HISTORY_MAX
from .notify import verify_ack

Command = Callable[[dict, str, str], Awaitable[dict]]
DEFAULT_SOCKET = Path("/run/ostiary/control.sock")
MAX_REQUEST = 4096


def _operator_request(line: bytes) -> dict:
    value = json.loads(line)
    if isinstance(value, dict):
        op = value.get("op")
        if not isinstance(op, str):
            raise TypeError("unknown command")
        if op == "history" and set(value) <= {"op", "limit"}:
            limit = value.get("limit", HISTORY_DEFAULT)
            if type(limit) is int and 1 <= limit <= HISTORY_MAX:
                return {"op": "history", "limit": limit}
        if set(value) == {"op"} and op in {
            "status",
            "disarm",
            "doctor",
            "walk_start",
            "walk_status",
            "walk_stop",
            "contacts_start",
            "contacts_status",
        }:
            return value
        if op == "set_pin" and set(value) == {"op", "pin"} and isinstance(value["pin"], str):
            return value
        if op == "commission_record" and (
            value == {"op": op, "action": "show"}
            or (
                set(value) == {"op", "action", "check", "result", "evidence"}
                and value["action"] == "set"
                and all(isinstance(v, str) for v in value.values())
            )
        ):
            return value
        if value.get("op") == "arm" and value.get("mode") in ("home", "away"):
            zones = value.get("bypass", [])
            if (
                set(value) <= {"op", "mode", "bypass"}
                and isinstance(zones, list)
                and all(isinstance(zone, str) and zone for zone in zones)
            ):
                return {"op": "arm", "mode": value["mode"], "bypass": zones}
    raise ValueError("invalid command")


async def _serve_operator(reader, writer, command: Command) -> None:
    try:
        # The kernel restricts connect() by socket permissions and supplies the
        # peer UID. Never accept a caller's own claim about its identity.
        peer = writer.get_extra_info("socket").getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        _, uid, _ = struct.unpack("3i", peer)
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=5)
            if not line.endswith(b"\n"):
                raise ValueError("incomplete request")
            request = _operator_request(line)
        except (ValueError, TypeError, RecursionError, TimeoutError):
            response = {"ok": False, "error": "invalid operator request"}
        else:
            response = await command(request, "cli", f"uid:{uid}")
        writer.write(json.dumps(response, allow_nan=False).encode() + b"\n")
        await asyncio.wait_for(writer.drain(), timeout=5)
    except (ConnectionError, TimeoutError):
        pass
    finally:
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()


@asynccontextmanager
async def local_control(path: Path, command: Command) -> AsyncIterator[None]:
    """Serve a Unix socket in the daemon's private runtime directory (Linux)."""
    path = Path(path)
    directory = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parent = os.fstat(directory)
        if parent.st_uid != os.getuid() or parent.st_mode & 0o022:
            raise PermissionError(
                "socket directory must be service-owned and not group/world writable"
            )
        # Serialize stale-socket cleanup, including after an unclean exit.
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(path):
            if not stat.S_ISSOCK(path.lstat().st_mode):
                raise FileExistsError(f"occupied control socket path: {path}")
            path.unlink()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(path))
            try:
                path.chmod(0o660)
                listener.setblocking(False)
                server = await asyncio.start_unix_server(
                    lambda r, w: _serve_operator(r, w, command), sock=listener, limit=MAX_REQUEST
                )
                async with server:
                    yield
            finally:
                path.unlink(missing_ok=True)
    finally:
        os.close(directory)


def ack_app(
    secret, acknowledge, rejected, clock=time.time, *, confirm_contact=None
) -> web.Application:
    """Incident and contact-test callbacks each require a separately scoped token."""

    async def handle(request: web.Request) -> web.Response:
        testing = "contact" in request.match_info
        raw_expiry = request.headers.get("X-Ostiary-Expiry", "")
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        valid = False
        if (
            len(raw_expiry) <= 12
            and raw_expiry.isascii()
            and raw_expiry.isdecimal()
            and scheme == "Bearer"
        ):
            expiry = int(raw_expiry)
            if testing:
                run_id, contact = request.match_info["run"], request.match_info["contact"]
                valid = contact_test.verify(secret, run_id, contact, expiry, token, clock())
            else:
                incident = request.match_info["incident"]
                valid = verify_ack(secret, incident, expiry, token, clock())
        label = "contact test" if testing else "acknowledgement"
        if not valid:
            await rejected(f"invalid or expired {label}")
            raise web.HTTPForbidden()
        accepted = (
            await confirm_contact(run_id, contact) if testing else await acknowledge(incident)
        )
        if not accepted:
            await rejected(f"stale or replayed {label}")
            raise web.HTTPConflict()
        return web.Response(status=204)

    app = web.Application(client_max_size=1024)
    app.router.add_post("/ack/{incident:[A-Za-z0-9_-]{1,128}}", handle)
    if confirm_contact is not None:
        app.router.add_post("/contact-test/{run:[0-9a-f]{32}}/{contact:primary|secondary}", handle)
    return app


@asynccontextmanager
async def ack_server(
    host: str,
    port: int,
    secret: bytes,
    acknowledge,
    rejected,
    clock=time.time,
    *,
    confirm_contact=None,
) -> AsyncIterator[None]:
    if not ipaddress.ip_address(host).is_loopback:
        raise ValueError("bind acknowledgements to loopback behind Tailscale Serve")
    runner = web.AppRunner(
        ack_app(secret, acknowledge, rejected, clock, confirm_contact=confirm_contact),
        access_log=None,
    )
    await runner.setup()
    try:
        await web.TCPSite(runner, host, port).start()
        yield
    finally:
        await runner.cleanup()


@asynccontextmanager
async def disarm_button(pin: int, command: Command) -> AsyncIterator[None]:
    from gpiozero import Button

    loop = asyncio.get_running_loop()
    pressed = asyncio.Event()

    async def monitor() -> None:
        while True:
            await pressed.wait()
            pressed.clear()
            await command({"op": "disarm"}, "gpio", f"bcm:{pin}")

    # Normally open momentary contact from BCM pin to ground.
    with Button(pin, pull_up=True, bounce_time=0.1) as button:
        button.when_pressed = lambda: loop.call_soon_threadsafe(pressed.set)
        async with asyncio.TaskGroup() as tasks:
            monitor_task = tasks.create_task(monitor())
            try:
                yield
            finally:
                button.when_pressed = None
                monitor_task.cancel()
