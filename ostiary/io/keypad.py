"""Wired homeowner controls. Hardware imports are optional on development machines."""

import asyncio
import logging
import math
import re
import time
from collections.abc import Callable
from contextlib import closing

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .local import Command

LOG = logging.getLogger(__name__)


class KeypadConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    enabled: bool = False
    device: str = "/dev/input/ostiary-keypad"
    i2c_bus: int = Field(default=1, ge=0, le=255)
    oled_address: int = Field(default=0x3C, ge=0x3C, le=0x3D)
    buzzer_pin: int = Field(default=18, ge=0, le=27)
    input_timeout: int = Field(default=15, ge=5, le=120)
    reconnect_delay: int = Field(default=3, ge=1, le=60)

    @field_validator("device")
    @classmethod
    def dedicated_device(cls, value: str) -> str:
        if value != "/dev/input/ostiary-keypad" and not re.fullmatch(
            r"/dev/input/by-id/[^/]+-event-kbd", value
        ):
            raise ValueError("use a stable dedicated keypad device link")
        return value

    @field_validator("buzzer_pin")
    @classmethod
    def available_pin(cls, value: int) -> int:
        if value in (2, 3):
            raise ValueError("BCM2 and BCM3 are reserved for the OLED I2C bus")
        return value


class Panel:
    def __init__(self, settings: KeypadConfig, command: Command, on_connection=None):
        self.settings = settings
        self.command = command
        self.on_connection = on_connection
        self.parts: set[str] = set()
        self.clear()
        self.feedback = ""
        self.feedback_until = 0.0
        self.feedback_phase = None
        self.status: dict = {}

    def connection(self, name: str, up: bool) -> None:
        previous = len(self.parts) == 3
        if up:
            self.parts.add(name)
        else:
            self.parts.discard(name)
        ready = len(self.parts) == 3
        if ready != previous and self.on_connection:
            self.on_connection(ready)

    def clear(self):
        self._digits = ""
        self._overflow = False
        self._expires = 0.0

    def expire(self, now: float):
        if now >= self._expires:
            self.clear()

    async def key(self, key: str, now: float):
        self.expire(now)
        if key == "clear":
            self.clear()
            self.feedback = ""
            return
        if key == "back":
            if self._overflow:
                self.clear()
            else:
                self._digits = self._digits[:-1]
        elif len(key) == 1 and key in "0123456789":
            if len(self._digits) >= 8:
                self._overflow = True
            else:
                self._digits += key
        elif key in ("home", "away", "enter"):
            if key == "enter":
                request = {"op": "keypad_disarm", "pin": self._digits}
                valid = len(self._digits) >= 4 and not self._overflow
            else:
                request = {"op": "arm", "mode": key, "bypass": []}
                valid = True
            self.clear()
            if valid:
                reply = await self.command(request, "keypad", "door-keypad")
                if reply.get("ok"):
                    self.feedback = ""
                else:
                    self.feedback = reply.get("message") or reply.get("error") or "Request refused."
            else:
                self.feedback = "Enter a 4 to 8 digit PIN, then press Enter."
            self.feedback_phase = self.status.get("phase", "starting")
            self.feedback_until = now + max(8, len(self.feedback) // 10 + 5)
            return
        else:
            return
        self.feedback = ""
        self._expires = now + self.settings.input_timeout

    def screen(self, now: float, wall_time: float) -> tuple[str, str, str]:
        self.expire(now)
        phase = self.status.get("phase", "starting")
        title = {
            "disarmed": "Disarmed",
            "exit_delay": "Exit delay",
            "entry_delay": "Entry delay",
            "armed_home": "Armed - Home",
            "armed_away": "Armed - Away",
            "triggered": "ALARM ACTIVE",
        }.get(phase, "Starting...")
        if phase in ("entry_delay", "exit_delay") and self.status.get("deadline") is not None:
            title += f" {max(0, math.ceil(self.status['deadline'] - wall_time))}s"
        cause = self.status.get("alarm_cause") if phase == "triggered" else None
        last_cause = self.status.get("last_alarm_cause") if phase == "disarmed" else None
        if "keyboard" not in self.parts:
            body = "Keypad offline. Use the authorized local console."
        elif self.status.get("pin_configured") is False:
            body = "PIN not set. Ask your installer to set your keypad PIN."
        elif self._digits or self._overflow:
            body = (
                "PIN entered. Press Enter to disarm."
                if not self._overflow
                else "Too long. Press decimal to clear."
            )
        elif self.feedback and self.feedback_phase == phase and now < self.feedback_until:
            body = self.feedback
        else:
            body = cause or self.status.get("homeowner_message") or "PIN then Enter to disarm."
            if last_cause:
                body = f"Last alarm: {last_cause}\n{body}"
        if last_cause and not body.startswith("Last alarm: "):
            body += f"\nLast alarm: {last_cause}"
        if cause and body != cause:
            body += "\n" + cause
        bypassed = self.status.get("bypass_labels") or []
        if bypassed:
            # Keep the warning visible on every page, even during PIN entry or refusal.
            footer = f"PIN + Enter: disarm\nBypassed: {len(bypassed)}"
            exclusions = "Bypassed: " + ", ".join(bypassed) + "."
            if not body.endswith(exclusions):
                body += " " + exclusions
        elif phase == "disarmed":
            footer = "+ Home   - Away"
        else:
            footer = "PIN + Enter: disarm"
        return title, body, footer


# evdev reports physical keypad codes independently of the desktop's Num Lock.
KEYS = {
    **{f"KEY_KP{n}": str(n) for n in range(10)},
    **{f"KEY_{n}": str(n) for n in range(10)},
    "KEY_KPPLUS": "home",
    "KEY_KPMINUS": "away",
    "KEY_ENTER": "enter",
    "KEY_KPENTER": "enter",
    "KEY_BACKSPACE": "back",
    "KEY_KPDOT": "clear",
    "KEY_ESC": "clear",
    "KEY_DELETE": "clear",
}


async def _keyboard(panel: Panel):
    from evdev import InputDevice, ecodes

    keymap = {ecodes.ecodes[code]: label for code, label in KEYS.items()}
    with closing(InputDevice(panel.settings.device)) as keyboard:
        keyboard.grab()
        panel.connection("keyboard", True)
        dropped = False
        try:
            async for event in keyboard.async_read_loop():
                if event.type == ecodes.EV_SYN:
                    if event.code == ecodes.SYN_DROPPED:
                        dropped = True
                        panel.clear()
                    elif event.code == ecodes.SYN_REPORT:
                        dropped = False
                elif not dropped and event.type == ecodes.EV_KEY and event.value == 1:
                    key = keymap.get(event.code)
                    if key:
                        await panel.key(key, time.monotonic())
        finally:
            panel.connection("keyboard", False)
            panel.clear()


class OLED:
    """SSD1306 128x64, horizontal addressing and 32-byte SMBus transfers."""

    def __init__(self, bus, address):
        self.bus = bus
        self.address = address

    def init(self):
        self.bus.write_i2c_block_data(
            self.address,
            0,
            [
                0xAE,
                0xD5,
                0x80,
                0xA8,
                0x3F,
                0xD3,
                0x00,
                0x40,
                0x8D,
                0x14,
                0x20,
                0x00,
                0xA1,
                0xC8,
                0xDA,
                0x12,
                0x81,
                0x7F,
                0xD9,
                0xF1,
                0xDB,
                0x40,
                0xA4,
                0xA6,
                0xAF,
            ],
        )

    def show(self, view, page):
        from PIL import Image, ImageDraw, ImageFont

        image = Image.new("1", (128, 64))
        draw = ImageDraw.Draw(image)
        font = ImageFont.load_default()
        title, body, footer = view
        # Fit actual glyph widths: wide names and long words wrap without truncation.
        lines = []
        for paragraph in body.splitlines() or [""]:
            line = ""
            for word in paragraph.split():
                if line and draw.textlength(line + " " + word, font=font) > 126:
                    lines.append(line)
                    line = ""
                for char in (" " if line else "") + word:
                    if draw.textlength(line + char, font=font) > 126:
                        lines.append(line)
                        line = ""
                    line += char
            lines.append(line)
        footer_lines = footer.splitlines()
        body_rows = 4 - len(footer_lines)
        count = max(1, math.ceil(len(lines) / body_rows))
        i = page % count
        draw.text((0, 0), title, font=font, fill=1)
        for row, line in enumerate(lines[i * body_rows : (i + 1) * body_rows], 1):
            draw.text((0, row * 12), line, font=font, fill=1)
        for index, footer_line in enumerate(footer_lines):
            y = 51 - (len(footer_lines) - 1 - index) * 12
            draw.text((0, y), footer_line, font=font, fill=1)
        if count > 1:
            indicator = f"{i + 1}/{count}"
            right = 127 - draw.textlength(indicator, font=font)
            if draw.textlength(footer_lines[-1], font=font) + 3 < right:
                draw.text((right, 51), indicator, font=font, fill=1)
        pixels = image.load()
        data = [
            sum(bool(pixels[x, p * 8 + bit]) << bit for bit in range(8))
            for p in range(8)
            for x in range(128)
        ]
        self.bus.write_i2c_block_data(self.address, 0, [0x21, 0, 127, 0x22, 0, 7])
        for start in range(0, len(data), 32):
            self.bus.write_i2c_block_data(self.address, 0x40, data[start : start + 32])


async def _screen(panel: Panel):
    from smbus2 import SMBus

    with SMBus(panel.settings.i2c_bus) as bus:
        display = OLED(bus, panel.settings.oled_address)
        await asyncio.to_thread(display.init)
        previous = None
        previous_text = None
        since = time.monotonic()
        try:
            while True:
                now = time.monotonic()
                view = panel.screen(now, time.time())
                if view[1] != previous_text:
                    since = now
                    previous_text = view[1]
                page = int((now - since) // 3)
                if (view, page) != previous:
                    await asyncio.to_thread(display.show, view, page)
                    panel.connection("screen", True)
                    previous = view, page
                await asyncio.sleep(0.2)
        finally:
            panel.connection("screen", False)


async def _sound(panel: Panel):
    from gpiozero import Buzzer

    with Buzzer(panel.settings.buzzer_pin, initial_value=False) as buzzer:
        panel.connection("buzzer", True)
        last = None
        previous_phase = None
        try:
            while True:
                phase = panel.status.get("phase")
                deadline = panel.status.get("deadline")
                if previous_phase == "exit_delay" and phase in ("armed_home", "armed_away"):
                    buzzer.beep(on_time=0.08, off_time=0.08, n=3)
                    last = None
                elif (
                    previous_phase == "exit_delay"
                    and phase == "disarmed"
                    and panel.status.get("arm_failure")
                ):
                    buzzer.beep(on_time=0.6, off_time=0.08, n=1)
                    last = None
                elif phase in ("exit_delay", "entry_delay") and deadline is not None:
                    remaining = math.ceil(deadline - time.time())
                    if remaining > 0 and last != (phase, remaining):
                        last = phase, remaining
                        buzzer.beep(
                            on_time=0.08, off_time=0.08, n=2 if phase == "entry_delay" else 1
                        )
                elif last:
                    buzzer.off()
                    last = None
                previous_phase = phase
                await asyncio.sleep(0.1)
        finally:
            panel.connection("buzzer", False)
            buzzer.off()


async def run_keypad(
    settings: KeypadConfig,
    command: Command,
    on_connection: Callable[[bool], None] | None = None,
) -> None:
    if not settings.enabled:
        return
    panel = Panel(settings, command, on_connection)
    if on_connection:
        on_connection(False)

    async def supervise(name, worker):
        warned = False
        while True:
            try:
                await worker(panel)
            except Exception as exc:  # noqa: BLE001 - isolate optional driver failures
                # Optional hardware may disappear. Report only its type, never input.
                if not warned:
                    LOG.warning("Keypad %s unavailable (%s); retrying", name, type(exc).__name__)
                    warned = True
            await asyncio.sleep(settings.reconnect_delay)

    async def refresh():
        while True:
            panel.status = await command({"op": "status"}, "keypad", "door-keypad")
            await asyncio.sleep(0.25)

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(refresh())
        for name, worker in (("keyboard", _keyboard), ("display", _screen), ("buzzer", _sound)):
            tasks.create_task(supervise(name, worker))
