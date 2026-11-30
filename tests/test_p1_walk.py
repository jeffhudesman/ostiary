"""An Aqara P1 can clear occupancy in the Z2M converter without a new radio report."""

from ostiary.config import Config
from ostiary.io.mqtt import MqttAdapter
from ostiary.service import Alarm
from ostiary.store import Store


async def test_converter_timeout_walk_evidence_keeps_radio_age():
    sensor = "hall_motion"
    cfg = Config.model_validate(
        {
            "sensors": [
                {
                    "device": "p1",
                    "name": sensor,
                    "model": "RTCGQ14LM",
                    "kind": "interior",
                    "property": "occupancy",
                    "report_interval": 60,
                    "margin": 10,
                }
            ],
            "notify": {
                "topic": "primary",
                "escalation_topic": "secondary",
                "ack_url": "https://pi.example.ts.net/ack",
                "base_url": "http://127.0.0.1:2586",
            },
        }
    )
    now = [1000.0]
    store = Store(":memory:")
    try:
        alarm = Alarm(cfg, store, clock=lambda: now[0])
        transport = MqttAdapter(
            host="localhost",
            port=1883,
            username="test",
            password="test",
            secret=b"test",
            sensors={"p1": (sensor, "occupancy")},
            siren=None,
            on_report=alarm.report,
            on_command=alarm.mqtt_arm,
            on_link=alarm.link,
            siren_seconds=alarm.remaining,
            clock=lambda: now[0],
        )
        await alarm.link("mqtt", True)
        await transport.handle("zigbee2mqtt/bridge/state", b'{"state":"online"}', retained=False)
        assert (await alarm.command({"op": "walk_start"}, "cli", "test"))["active"]
        now[0] = 1010
        await transport.handle("zigbee2mqtt/p1", b'{"occupancy":true,"last_seen":1010}', False)
        now[0] = 1050
        clear = b'{"occupancy":false,"last_seen":1010}'
        await transport.handle("zigbee2mqtt/p1", clear, retained=True)
        assert alarm.walk.active
        await transport.handle("zigbee2mqtt/p1", clear, retained=False)
        result = await alarm.command({"op": "walk_status"}, "cli", "test")
        (step,) = result["steps"]
        assert result["state"] == "passed" and step["clear_source"] == "converter_timeout"
        assert step["active_at"] == 1010 and step["cleared_at"] == 1050
        assert alarm.health.last_seen[sensor] == alarm.state.readings[sensor].reported_at == 1010
        now[0] = 1081
        alarm.tick()
        assert sensor in alarm.health.silent and alarm.status()["zones"][sensor] == "unknown"
    finally:
        store.close()
