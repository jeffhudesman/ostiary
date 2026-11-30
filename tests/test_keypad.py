import asyncio
import contextlib
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from ostiary.io import keypad


async def test_household_actions_use_exclusive_actor_and_hide_digits():
    command = AsyncMock(return_value={"ok": True})
    panel = keypad.Panel(keypad.KeypadConfig(), command)
    panel.connection("keyboard", True)
    panel.status = {"phase": "entry_delay", "deadline": 125, "pin_configured": True}
    for key in "3145":
        await panel.key(key, 1)
    await panel.key("back", 2)
    await panel.key("1", 2)
    title, body, _ = panel.screen(2, 120)
    assert "5s" in title and "Enter" in body and not any(c.isdigit() for c in body)
    await panel.key("enter", 3)
    command.assert_awaited_once_with(
        {"op": "keypad_disarm", "pin": "3141"}, "keypad", "door-keypad"
    )
    await panel.key("home", 3)
    command.assert_awaited_with(
        {"op": "arm", "mode": "home", "bypass": []}, "keypad", "door-keypad"
    )
    command.return_value = {"ok": False, "message": "Close the Kitchen window and try again."}
    await panel.key("away", 4)
    assert "Kitchen window" in panel.screen(5, 120)[1]


async def test_expired_cleared_or_overlong_pin_is_never_submitted():
    command = AsyncMock()
    panel = keypad.Panel(keypad.KeypadConfig(input_timeout=5), command)
    for key in "2345":
        await panel.key(key, 1)
    await panel.key("enter", 6)
    for key in "123456789":
        await panel.key(key, 8)
    await panel.key("enter", 8)
    for key in "9876":
        await panel.key(key, 12)
    await panel.key("clear", 12)
    await panel.key("enter", 13)
    command.assert_not_awaited()
    assert "offline" in panel.screen(14, 100)[1]
    panel.connection("keyboard", True)
    panel.status["pin_configured"] = False
    assert "PIN not set" in panel.screen(14, 100)[1]


async def test_usb_grab_key_events_and_hotplug_clear_partial_pin(monkeypatch):
    events = []
    calls = []
    physical_codes = {name: index for index, name in enumerate(keypad.KEYS)}
    codes = SimpleNamespace(ecodes=physical_codes, EV_KEY=1, EV_SYN=0, SYN_DROPPED=3, SYN_REPORT=0)

    def event(name, value=1):
        return SimpleNamespace(type=1, code=physical_codes[name], value=value)

    class Device:
        def __init__(self, path):
            assert path == "/dev/input/ostiary-keypad"

        def grab(self):
            calls.append("grab")

        async def async_read_loop(self):
            assert calls[-1] == "grab"
            for e in events:
                yield e
            raise OSError("unplugged")

        def close(self):
            calls.append("close")

    monkeypatch.setitem(sys.modules, "evdev", SimpleNamespace(InputDevice=Device, ecodes=codes))
    ready = []
    command = AsyncMock(return_value={"ok": True})
    panel = keypad.Panel(keypad.KeypadConfig(), command, ready.append)
    panel.connection("screen", True)
    panel.connection("buzzer", True)
    events.extend([event("KEY_KP3"), event("KEY_KP5")])
    with pytest.raises(OSError):
        await keypad._keyboard(panel)
    events[:] = [event("KEY_KP1"), event("KEY_KP2"), event("KEY_KPENTER")]
    with pytest.raises(OSError):
        await keypad._keyboard(panel)
    command.assert_not_awaited()
    events[:] = [event("KEY_KPPLUS", 2), event("KEY_KPMINUS", 0), event("KEY_KPPLUS")]
    with pytest.raises(OSError):
        await keypad._keyboard(panel)
    command.assert_awaited_once_with(
        {"op": "arm", "mode": "home", "bypass": []}, "keypad", "door-keypad"
    )
    assert calls == ["grab", "close"] * 3
    assert ready == [True, False] * 3


async def test_disabled_panel_never_touches_hardware():
    await keypad.run_keypad(keypad.KeypadConfig(), None, None)
    with pytest.raises(ValidationError):
        keypad.KeypadConfig(device="/dev/input/event0")
    with pytest.raises(ValidationError):
        keypad.KeypadConfig(buzzer_pin=2)


async def test_unplugged_pad_retries_without_stopping_status_or_buzzer(monkeypatch):
    recovered = asyncio.Event()
    attempts = []
    statuses = []

    async def keyboard(panel):
        attempts.append(1)
        if len(attempts) == 1:
            raise FileNotFoundError()
        panel.connection("keyboard", True)
        await asyncio.Future()

    def component(name):
        async def serve(panel):
            panel.connection(name, True)
            await asyncio.Future()

        return serve

    async def command(request, source, actor):
        assert request["op"] == "status"
        statuses.append(request)
        return {"phase": "disarmed"}

    monkeypatch.setattr(keypad, "_keyboard", keyboard)
    monkeypatch.setattr(keypad, "_screen", component("screen"))
    monkeypatch.setattr(keypad, "_sound", component("buzzer"))
    task = asyncio.create_task(
        keypad.run_keypad(
            keypad.KeypadConfig(enabled=True, reconnect_delay=1),
            command,
            lambda ready: recovered.set() if ready else None,
        )
    )
    try:
        await asyncio.wait_for(recovered.wait(), 3)
        assert len(statuses) > 1 and len(attempts) == 2
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_entry_and_exit_get_different_tones_even_without_usb(monkeypatch):
    import time

    sounds = asyncio.Queue()

    class Buzzer:
        def __init__(self, pin, initial_value):
            assert pin == 18 and not initial_value

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def beep(self, *, n, on_time, off_time):
            sounds.put_nowait((n, on_time))

        def off(self):
            sounds.put_nowait((0, 0))

    monkeypatch.setitem(sys.modules, "gpiozero", SimpleNamespace(Buzzer=Buzzer))
    panel = keypad.Panel(keypad.KeypadConfig(), None)
    panel.status = {"phase": "exit_delay", "deadline": time.time() + 30}
    task = asyncio.create_task(keypad._sound(panel))
    try:
        assert await asyncio.wait_for(sounds.get(), 1) == (1, 0.08)
        panel.status["phase"] = "armed_away"
        assert await asyncio.wait_for(sounds.get(), 1) == (3, 0.08)
        panel.status["phase"] = "entry_delay"
        assert await asyncio.wait_for(sounds.get(), 1) == (2, 0.08)
        panel.status["phase"] = "disarmed"
        assert await asyncio.wait_for(sounds.get(), 1) == (0, 0)
        panel.status["phase"] = "exit_delay"
        assert await asyncio.wait_for(sounds.get(), 1) == (1, 0.08)
        panel.status.update(phase="disarmed", arm_failure="Close the front door")
        assert await asyncio.wait_for(sounds.get(), 1) == (1, 0.6)
        panel.status.update(phase="exit_delay", arm_failure=None)
        assert await asyncio.wait_for(sounds.get(), 1) == (1, 0.08)
        panel.status["phase"] = "disarmed"
        assert await asyncio.wait_for(sounds.get(), 1) == (0, 0)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def test_ssd1306_receives_pixels_and_rotates_long_zone_messages():
    pytest.importorskip("PIL")
    writes = []

    class Bus:
        def write_i2c_block_data(self, addr, cmd, data):
            assert addr == 0x3C and len(data) <= 32
            writes.append((cmd, bytes(data)))

    display = keypad.OLED(Bus(), 0x3C)
    display.init()
    assert writes[0][1][-1] == 0xAF
    view = (
        "Disarmed",
        "Close the kitchen window, the garage door, the laundry room window and the upstairs bathroom window to arm.",
        "+ Home - Away",
    )
    display.show(view, 0)
    first = b"".join(data for cmd, data in writes if cmd == 0x40)
    writes.clear()
    display.show(view, 1)
    second = b"".join(data for cmd, data in writes if cmd == 0x40)
    assert len(first) == len(second) == 1024 and first != second and any(first)


async def test_live_cause_feedback_and_disarm_recap_follow_daemon_status():
    panel = keypad.Panel(
        keypad.KeypadConfig(), AsyncMock(return_value={"ok": False, "message": "PIN incorrect."})
    )
    panel.connection("keyboard", True)
    cause = "Garage side window opened."
    panel.status = {
        "phase": "triggered",
        "alarm_cause": cause,
        "homeowner_message": cause + " Enter PIN.",
    }
    title, body, prompt = panel.screen(1, 100)
    assert title == "ALARM ACTIVE" and body == cause and "PIN + Enter" in prompt

    for digit in "1248":
        await panel.key(digit, 2)
    assert "1248" not in str(panel.screen(2, 100))
    assert panel.screen(2, 100)[1].endswith(cause)
    await panel.key("enter", 3)
    assert panel.screen(3, 100)[1] == "PIN incorrect.\n" + cause

    panel.status = {
        "phase": "disarmed",
        "last_alarm_cause": cause,
        "homeowner_message": "Home ready. Away blocked. Close Kitchen door.",
    }
    title, body, prompt = panel.screen(4, 110)
    assert title == "Disarmed" and body.startswith("Last alarm: " + cause)
    assert "Home ready" in body and prompt == "+ Home   - Away"
    panel.status["last_alarm_cause"] = None
    assert panel.screen(5, 111)[1] == panel.status["homeowner_message"]


def test_oled_keeps_disarm_and_bypass_warning_on_every_long_cause_page(monkeypatch):
    image_draw = pytest.importorskip("PIL.ImageDraw")
    writes = []
    draw_text = image_draw.ImageDraw.text

    def record(draw, xy, text, **kwargs):
        # Observe the actual text sent to Pillow and the glyph extent, not just the view model.
        x0, y0, x1, y1 = draw.textbbox(xy, text, font=kwargs["font"])
        assert 0 <= x0 <= x1 <= 128 and 0 <= y0 <= y1 <= 64
        writes.append((xy, text))
        return draw_text(draw, xy, text, **kwargs)

    monkeypatch.setattr(image_draw.ImageDraw, "text", record)
    panel = keypad.Panel(keypad.KeypadConfig(), None)
    panel.connection("keyboard", True)
    label = "North wing upstairs emergency egress corridor"
    panel.status = {
        "phase": "triggered",
        "alarm_cause": label + " opened.",
        "bypass_labels": ["Laundry room", "Basement window"],
    }
    display = keypad.OLED(SimpleNamespace(write_i2c_block_data=lambda *_: None), 0x3C)
    view = panel.screen(1, 100)
    display.show(view, 0)
    pages = int(writes[-1][1].split("/")[1])
    assert pages >= 2
    text = []
    for page in range(pages):
        writes.clear()
        display.show(view, page)
        assert ((0, 39), "PIN + Enter: disarm") in writes
        assert ((0, 51), "Bypassed: 2") in writes
        text.extend(t for ((_, y), t) in writes if y in (12, 24))
    assert label + " opened." in " ".join(text)
    assert "Bypassed: Laundry room, Basement window." in " ".join(text)
