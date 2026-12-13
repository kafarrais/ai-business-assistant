from datetime import date, datetime, time

import pytest

from bot.slots import free_slots, working_days

OPEN, CLOSE = time(10), time(20)
DAY = date(2026, 12, 15)  # вторник
EARLY = datetime(2026, 12, 1, 9, 0)  # «сейчас» — заранее, чтобы прошлое не мешало


def test_empty_day_has_all_slots():
    slots = free_slots(DAY, 60, [], OPEN, CLOSE, 30, EARLY)
    assert slots[0] == datetime(2026, 12, 15, 10, 0)
    assert slots[-1] == datetime(2026, 12, 15, 19, 0)  # 60 мин должны поместиться до 20:00
    assert len(slots) == 19


def test_busy_time_is_excluded():
    busy = [(datetime(2026, 12, 15, 12, 0), datetime(2026, 12, 15, 13, 0))]
    slots = free_slots(DAY, 60, busy, OPEN, CLOSE, 30, EARLY)
    hhmm = [f"{s:%H:%M}" for s in slots]
    assert "11:00" in hhmm and "13:00" in hhmm
    assert "11:30" not in hhmm  # 11:30–12:30 пересекается с занятым
    assert "12:00" not in hhmm and "12:30" not in hhmm


def test_past_slots_are_hidden_today():
    now = datetime(2026, 12, 15, 14, 10)
    slots = free_slots(DAY, 30, [], OPEN, CLOSE, 30, now)
    assert slots[0] == datetime(2026, 12, 15, 14, 30)


def test_working_days_skip_sunday():
    days = working_days(date(2026, 12, 14), 7, frozenset({6}))
    assert len(days) == 6
    assert all(d.weekday() != 6 for d in days)


