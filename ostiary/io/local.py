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

from .notify import verify_ack

Command = Callable[[dict, str, str], Awaitable[dict]]
DEFAULT_SOCKET = Path("/run/ostiary/control.sock")
MAX_REQUEST = 4096


def _operator_request(line: bytes) -> dict:
    value = json.loads(line)
    if isinstance(value, dict):
        if value == {"op": "status"} or value == {"op": "disarm"}:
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
        except (ValueError, RecursionError, TimeoutError):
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


def ack_app(secret, acknowledge, rejected, clock=time.time) -> web.Application:
    """Accept only incident-scoped POSTs. Disarm has no HTTP route."""

    async def handle(request: web.Request) -> web.Response:
        incident = request.match_info["incident"]
        raw_expiry = request.headers.get("X-Ostiary-Expiry", "")
        authorization = request.headers.get("Authorization", "")
        scheme, _, token = authorization.partition(" ")
        if (
            len(raw_expiry) > 12
            or not raw_expiry.isascii()
            or not raw_expiry.isdecimal()
            or scheme != "Bearer"
            or not verify_ack(secret, incident, int(raw_expiry), token, clock())
        ):
            await rejected("invalid or expired acknowledgement")
            raise web.HTTPForbidden()
        if not await acknowledge(incident):
            await rejected("stale or replayed acknowledgement")
            raise web.HTTPConflict()
        return web.Response(status=204)

    app = web.Application(client_max_size=1024)
    app.router.add_post("/ack/{incident:[A-Za-z0-9_-]{1,128}}", handle)
    return app


@asynccontextmanager
async def ack_server(
    host: str, port: int, secret: bytes, acknowledge, rejected, clock=time.time
) -> AsyncIterator[None]:
    if not ipaddress.ip_address(host).is_loopback:
        raise ValueError("bind acknowledgements to loopback behind Tailscale Serve")
    runner = web.AppRunner(ack_app(secret, acknowledge, rejected, clock), access_log=None)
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
