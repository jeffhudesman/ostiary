"""Run the systemd service. The event loop owns all writes to the alarm database."""

import argparse
import asyncio
import logging
import os
from contextlib import AsyncExitStack
from importlib.metadata import version
from pathlib import Path

from pydantic import ValidationError

from .config import Config, load, read_secrets
from .io.keypad import run_keypad
from .io.local import ack_server, disarm_button, local_control
from .io.mqtt import MqttAdapter
from .io.notify import run_notifier
from .service import Alarm
from .store import Store


async def run(config: Config, secrets: dict[str, str]) -> None:
    async with AsyncExitStack() as stack:
        store = Store(config.database)
        stack.callback(store.close)
        alarm = Alarm(config, store)
        sensors = {s.device: (s.name, s.property) for s in config.sensors}
        if config.presence.enabled:
            sensors.update({d: (f"presence/{d}", "presence") for d in config.presence.devices})
        mqtt = MqttAdapter(
            host=config.mqtt.host,
            port=config.mqtt.port,
            username=config.mqtt.username,
            password=secrets["MQTT_PASSWORD"],
            secret=secrets["MQTT_HMAC_KEY"].encode(),
            sensors=sensors,
            siren=config.siren.device if config.siren.bench_verified else None,
            on_report=alarm.report,
            on_link=alarm.link,
            on_command=alarm.mqtt_arm,
            siren_seconds=alarm.remaining,
            siren_incident=lambda: alarm.state.incident_id,
        )
        key = secrets["ACK_HMAC_KEY"].encode()
        await stack.enter_async_context(local_control(config.socket, alarm.command))
        await stack.enter_async_context(
            ack_server(
                "127.0.0.1",
                config.notify.ack_port,
                key,
                alarm.acknowledge,
                alarm.rejected,
                confirm_contact=alarm.confirm_contact,
            )
        )
        if config.button_pin is not None:
            await stack.enter_async_context(disarm_button(config.button_pin, alarm.command))

        async def timer():
            while True:
                alarm.tick()
                await asyncio.sleep(0.25)

        async def reconcile_siren():
            while True:
                await mqtt.sync_siren()
                await asyncio.sleep(0.1)

        async with asyncio.TaskGroup() as workers:
            if config.keypad.enabled:
                workers.create_task(
                    run_keypad(config.keypad, alarm.command, alarm.keypad_connection)
                )
            workers.create_task(timer())
            workers.create_task(mqtt.run())
            workers.create_task(reconcile_siren())
            workers.create_task(run_notifier(store, config.notify, secrets["NTFY_TOKEN"], key))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="ostiaryd")
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('ostiary')}")
    parser.add_argument("--config", type=Path, default=Path("/etc/ostiary/config.yaml"))
    parser.add_argument("--env-file", type=Path, default=Path("/etc/ostiary/ostiary.env"))
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        parser.exit(1, "ostiaryd: run under the unprivileged service account\n")
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(run(load(args.config), read_secrets(args.env_file)))
    except ValidationError as exc:
        parser.exit(
            1, f"Invalid configuration: {exc.errors(include_input=False, include_context=False)}\n"
        )
    except (OSError, ValueError) as exc:
        parser.exit(1, f"ostiaryd: {exc}\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
