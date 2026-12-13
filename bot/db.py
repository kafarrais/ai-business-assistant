"""Хранение записей в SQLite (один файл, сервер БД не нужен)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import aiosqlite

from .slots import overlaps

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    lang    TEXT NOT NULL DEFAULT 'ru'
);
CREATE TABLE IF NOT EXISTS bookings (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    client_name  TEXT NOT NULL,
    phone        TEXT NOT NULL,
    service_code TEXT NOT NULL,
    start_at     TEXT NOT NULL,          -- местное время, ISO 'YYYY-MM-DDTHH:MM'
    minutes      INTEGER NOT NULL,
    status       TEXT NOT NULL DEFAULT 'active',  -- active | cancelled
    reminded     INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_bookings_start ON bookings(start_at);
"""


@dataclass
class Booking:
    id: int
    user_id: int
    client_name: str
    phone: str
    service_code: str
    start_at: datetime
    minutes: int
    status: str

    @property
    def end_at(self) -> datetime:
        return self.start_at + timedelta(minutes=self.minutes)


class SlotTakenError(Exception):
    """Время успели занять, пока клиент заполнял данные."""


def _row_to_booking(row) -> Booking:
    return Booking(
        id=row[0], user_id=row[1], client_name=row[2], phone=row[3], service_code=row[4],
        start_at=datetime.fromisoformat(row[5]), minutes=row[6], status=row[7],
    )


_COLUMNS = "id, user_id, client_name, phone, service_code, start_at, minutes, status"


class Database:
    def __init__(self, path: str):
        self.path = path

    async def init(self) -> None:
        async with aiosqlite.connect(self.path) as db:
            await db.executescript(SCHEMA)
            await db.commit()

    # --- язык пользователя ------------------------------------------------
    async def get_lang(self, user_id: int) -> str | None:
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute("SELECT lang FROM users WHERE user_id = ?", (user_id,))
            row = await cur.fetchone()
            return row[0] if row else None

    async def set_lang(self, user_id: int, lang: str) -> None:
        async with aiosqlite.connect(self.path) as db:
            await db.execute(
                "INSERT INTO users(user_id, lang) VALUES(?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET lang = excluded.lang",
                (user_id, lang),
            )
            await db.commit()

    # --- записи -------------------------------------------------------------
    async def busy_intervals(self, day_start: datetime, day_end: datetime) -> list[tuple[datetime, datetime]]:
        bookings = await self._active_between(day_start - timedelta(days=1), day_end)
        return [(b.start_at, b.end_at) for b in bookings]

    async def create_booking(
        self, user_id: int, client_name: str, phone: str, service_code: str, start_at: datetime, minutes: int
    ) -> Booking:
        """Проверка «свободно ли время» и вставка идут в одной транзакции,
        поэтому два клиента не смогут занять одно и то же время."""
        end_at = start_at + timedelta(minutes=minutes)
        async with aiosqlite.connect(self.path) as db:
            await db.execute("BEGIN IMMEDIATE")
            cur = await db.execute(
                f"SELECT {_COLUMNS} FROM bookings WHERE status = 'active' AND start_at >= ? AND start_at < ?",
                ((start_at - timedelta(days=1)).isoformat(timespec="minutes"), end_at.isoformat(timespec="minutes")),
            )
            for row in await cur.fetchall():
                b = _row_to_booking(row)
                if overlaps(start_at, end_at, b.start_at, b.end_at):
                    await db.rollback()
                    raise SlotTakenError
            cur = await db.execute(
                "INSERT INTO bookings(user_id, client_name, phone, service_code, start_at, minutes) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, client_name, phone, service_code, start_at.isoformat(timespec="minutes"), minutes),
            )
            booking_id = cur.lastrowid
            await db.commit()
        return Booking(booking_id, user_id, client_name, phone, service_code, start_at, minutes, "active")

    async def get_booking(self, booking_id: int) -> Booking | None:
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute(f"SELECT {_COLUMNS} FROM bookings WHERE id = ?", (booking_id,))
            row = await cur.fetchone()
            return _row_to_booking(row) if row else None

    async def user_upcoming(self, user_id: int, now: datetime) -> list[Booking]:
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute(
                f"SELECT {_COLUMNS} FROM bookings WHERE user_id = ? AND status = 'active' AND start_at >= ? "
                "ORDER BY start_at",
                (user_id, now.isoformat(timespec="minutes")),
            )
            return [_row_to_booking(r) for r in await cur.fetchall()]

    async def cancel(self, booking_id: int, user_id: int | None = None) -> Booking | None:
        """Отменить запись. Если передан user_id — только свою."""
        booking = await self.get_booking(booking_id)
        if not booking or booking.status != "active" or (user_id is not None and booking.user_id != user_id):
            return None
        async with aiosqlite.connect(self.path) as db:
            await db.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (booking_id,))
            await db.commit()
        booking.status = "cancelled"
        return booking

    async def day_schedule(self, day_start: datetime, day_end: datetime) -> list[Booking]:
        return await self._active_between(day_start, day_end)

    async def due_reminders(self, now: datetime, before_min: int) -> list[Booking]:
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute(
                f"SELECT {_COLUMNS} FROM bookings WHERE status = 'active' AND reminded = 0 "
                "AND start_at > ? AND start_at <= ?",
                (now.isoformat(timespec="minutes"),
                 (now + timedelta(minutes=before_min)).isoformat(timespec="minutes")),
            )
            return [_row_to_booking(r) for r in await cur.fetchall()]

    async def mark_reminded(self, booking_id: int) -> None:
        async with aiosqlite.connect(self.path) as db:
            await db.execute("UPDATE bookings SET reminded = 1 WHERE id = ?", (booking_id,))
            await db.commit()

    async def _active_between(self, start: datetime, end: datetime) -> list[Booking]:
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute(
                f"SELECT {_COLUMNS} FROM bookings WHERE status = 'active' AND start_at >= ? AND start_at < ? "
                "ORDER BY start_at",
                (start.isoformat(timespec="minutes"), end.isoformat(timespec="minutes")),
            )
            return [_row_to_booking(r) for r in await cur.fetchall()]
