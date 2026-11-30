import secrets
import shutil
import socket
import subprocess
import time

import pytest


@pytest.fixture
def mqtt_broker():
    """Isolated real broker for tests. No bind mounts or fixed host ports required."""
    if not shutil.which("docker"):
        pytest.skip("Docker is required for Mosquitto integration tests")
    # A one-use password and loopback-only published port isolate this broker.
    password = secrets.token_hex(16)
    script = """
set -eu
mosquitto_passwd -b -c /tmp/passwords fixture "$TEST_PASSWORD"
chown mosquitto:mosquitto /tmp/passwords
chmod 0600 /tmp/passwords
cat >/tmp/broker.conf <<'EOF'
listener 1883
allow_anonymous false
password_file /tmp/passwords
EOF
exec mosquitto -c /tmp/broker.conf
"""
    container = subprocess.check_output(
        [
            "docker",
            "run",
            "-d",
            "--rm",
            "-p",
            "127.0.0.1::1883",
            "-e",
            f"TEST_PASSWORD={password}",
            "eclipse-mosquitto:2",
            "sh",
            "-ec",
            script,
        ],
        text=True,
    ).strip()
    try:
        address = subprocess.check_output(
            ["docker", "port", container, "1883/tcp"], text=True
        ).strip()
        host, port_text = address.rsplit(":", 1)
        port = int(port_text)
        deadline = time.monotonic() + 10
        while True:
            try:
                with socket.create_connection((host, port), timeout=0.5):
                    break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        yield host, port, "fixture", password
    finally:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True, check=True)
