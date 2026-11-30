"""Start the installed daemon and query its Unix socket using the installed CLI."""

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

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
