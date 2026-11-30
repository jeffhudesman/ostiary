"""Local keypad credential. Callers authenticate the operator before allowing enrollment."""

import asyncio
import hashlib
import hmac
import math
import secrets
import time
from collections.abc import Callable

from .store import Store

MAX_FAILURES = 5
LOCK_SECONDS = 300


def _valid(pin: str) -> bool:
    return isinstance(pin, str) and 4 <= len(pin) <= 8 and pin.isascii() and pin.isdigit()


def _digest(pin: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        pin.encode("ascii"), salt=salt, n=1 << 15, r=8, p=3, dklen=32, maxmem=64 << 20
    )


class PinService:
    def __init__(
        self,
        store: Store,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self._store = store
        self._clock = clock
        self._monotonic = monotonic
        self._lock = asyncio.Lock()
        self._locked_until = 0.0
        record = self._store.pin_record()
        if record is not None and record.locked_until is not None:
            # A Pi without an RTC can reboot in the past. Start at most one complete
            # lockout, then measure time locally so subsequent wall jumps cannot unlock it.
            remaining = min(LOCK_SECONDS, max(0, record.locked_until - self._now()))
            self._locked_until = self._monotonic() + remaining

    def _now(self) -> float:
        now = self._clock()
        if not math.isfinite(now):
            raise ValueError("invalid system time")
        return now

    def configured(self) -> bool:
        return self._store.pin_record() is not None

    def retry_after(self) -> int:
        """Whole seconds until another keypad attempt is allowed."""
        return max(0, math.ceil(self._locked_until - self._monotonic()))

    async def set(self, pin: str, *, actor: str, source: str = "cli") -> None:
        if not _valid(pin):
            raise ValueError("PIN must contain 4 to 8 ASCII digits")
        async with self._lock:
            salt = secrets.token_bytes(16)
            digest = await asyncio.to_thread(_digest, pin, salt)
            self._store.set_pin_hash(salt, digest, self._now(), source, actor)
            self._locked_until = 0.0

    async def verify(self, pin: str, *, actor: str, source: str = "keypad") -> bool:
        async with self._lock:
            if self.retry_after():
                return False
            record = self._store.pin_record()
            if record is None:
                self._store.audit(self._now(), source, actor, "pin_unconfigured")
                return False
            accepted = _valid(pin) and hmac.compare_digest(
                await asyncio.to_thread(_digest, pin, record.salt), record.digest
            )
            failures = 0 if accepted else record.failures + 1
            now = self._now()
            lock_at = None
            event = "pin_accepted" if accepted else "pin_rejected"
            if failures >= MAX_FAILURES:
                lock_at = now + LOCK_SECONDS
                event = "pin_locked"
                failures = 0
            self._store.pin_attempt(failures, lock_at, now, source, actor, event)
            if lock_at is not None:
                self._locked_until = self._monotonic() + LOCK_SECONDS
            return accepted
