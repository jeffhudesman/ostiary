import asyncio
import sqlite3

import pytest

from ostiary.pin import LOCK_SECONDS, MAX_FAILURES, PinService
from ostiary.store import Store


@pytest.mark.asyncio
async def test_no_default_pin_and_change_with_fresh_salt(tmp_path):
    path = tmp_path / "alarm.db"
    store = Store(path)
    pins = PinService(store)
    assert not pins.configured()
    assert not await pins.verify("0000", actor="entry")
    initial = "00482137"
    await pins.set(initial, actor="uid:1000")
    assert pins.configured()
    assert await pins.verify(initial, actor="entry")
    previous = store.pin_record()
    await pins.set(initial, actor="uid:1000")
    replacement = store.pin_record()
    assert previous.salt != replacement.salt and previous.digest != replacement.digest
    await pins.set("18376492", actor="uid:1000")
    assert not await pins.verify(initial, actor="entry")
    assert await pins.verify("18376492", actor="entry")
    store.close()
    with sqlite3.connect(path) as db:
        audit = list(db.execute("SELECT source,actor,event,detail FROM audit ORDER BY id"))
        assert audit[-2] == ("keypad", "entry", "pin_rejected", "")
        assert audit[-1] == ("keypad", "entry", "pin_accepted", "")
        dump = "\n".join(db.iterdump())
        assert initial not in dump and "18376492" not in dump


@pytest.mark.parametrize("invalid", ["123", "１２３４", "+1234", "12 34", "123456789", "0123\n"])
@pytest.mark.asyncio
async def test_format_validation_hides_input(invalid):
    store = Store(":memory:")
    pins = PinService(store)
    with pytest.raises(ValueError, match="PIN must contain") as error:
        await pins.set(invalid, actor="uid:1000")
    assert invalid not in str(error.value)
    assert not pins.configured()
    store.close()


@pytest.mark.asyncio
async def test_fifth_failure_after_restart_locks_all_keypads_even_after_clock_jump(tmp_path):
    path = tmp_path / "alarm.db"
    wall = 1_000
    mono = 10
    store = Store(path)
    pins = PinService(store, lambda: wall, lambda: mono)
    await pins.set("0123", actor="uid:1000")
    # Survive a restart before reaching the fifth failed attempt.
    for _ in range(MAX_FAILURES - 1):
        assert not await pins.verify("abcd", actor="entry")
    store.close()
    store = Store(path)
    pins = PinService(store, lambda: wall, lambda: mono)
    results = await asyncio.gather(
        pins.verify("9999", actor="entry"), pins.verify("0123", actor="garage")
    )
    assert results == [False, False]
    assert pins.retry_after() == LOCK_SECONDS
    wall += 86400
    assert not await pins.verify("0123", actor="garage")
    store.close()
    # Restart with an erroneous wall clock (e.g. Pi without an RTC and no WAN).
    wall = 30
    store = Store(path)
    pins = PinService(store, lambda: wall, lambda: mono)
    mono += LOCK_SECONDS - 0.25
    assert pins.retry_after() == 1
    assert not await pins.verify("0123", actor="garage")
    mono += 1
    assert pins.retry_after() == 0
    assert await pins.verify("0123", actor="garage")
    store.close()


@pytest.mark.asyncio
async def test_lock_remaining_after_ordinary_restart(tmp_path):
    path = tmp_path / "alarm.db"
    wall = 1_000
    mono = 4_000
    store = Store(path)
    pins = PinService(store, lambda: wall, lambda: mono)
    await pins.set("0123", actor="admin")
    for _ in range(MAX_FAILURES):
        assert not await pins.verify("!", actor="keypad")
    store.close()
    wall += LOCK_SECONDS - 1
    store = Store(path)
    pins = PinService(store, lambda: wall, lambda: mono)
    assert not await pins.verify("0123", actor="keypad")
    mono += 1
    assert await pins.verify("0123", actor="keypad")
    store.close()
