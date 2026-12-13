from datetime import datetime

import pytest

from bot.db import Database, SlotTakenError


@pytest.fixture
async def db(tmp_path):
    database = Database(str(tmp_path / "test.db"))
    await database.init()
    return database


async def test_double_booking_is_rejected(db):
    start = datetime(2026, 12, 15, 12, 0)
    await db.create_booking(1, "Ivan", "+380671234567", "haircut", start, 60)
    with pytest.raises(SlotTakenError):
        await db.create_booking(2, "Petro", "+380671234568", "beard", datetime(2026, 12, 15, 12, 30), 30)
    # сразу после окончания — можно
    await db.create_booking(2, "Petro", "+380671234568", "beard", datetime(2026, 12, 15, 13, 0), 30)


async def test_cancel_only_own_booking(db):
    b = await db.create_booking(1, "Ivan", "+380671234567", "haircut", datetime(2026, 12, 15, 12, 0), 60)
    assert await db.cancel(b.id, user_id=999) is None
    assert (await db.cancel(b.id, user_id=1)).status == "cancelled"
    # после отмены время снова свободно
    await db.create_booking(2, "Petro", "+380671234568", "haircut", datetime(2026, 12, 15, 12, 0), 60)


async def test_due_reminders(db):
    b = await db.create_booking(1, "Ivan", "+380671234567", "haircut", datetime(2026, 12, 15, 12, 0), 60)
    assert await db.due_reminders(datetime(2026, 12, 15, 9, 0), 120) == []
    due = await db.due_reminders(datetime(2026, 12, 15, 10, 30), 120)
    assert [x.id for x in due] == [b.id]
    await db.mark_reminded(b.id)
    assert await db.due_reminders(datetime(2026, 12, 15, 10, 30), 120) == []


async def test_language_is_saved(db):
    assert await db.get_lang(5) is None
    await db.set_lang(5, "en")
    await db.set_lang(5, "ru")
    assert await db.get_lang(5) == "ru"
