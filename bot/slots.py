"""Расчёт свободного времени. Чистые функции без Telegram — их легко тестировать."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta


def working_days(today: date, days_ahead: int, days_off: frozenset[int]) -> list[date]:
    """Рабочие дни, начиная с сегодняшнего."""
    days = (today + timedelta(days=i) for i in range(days_ahead))
    return [d for d in days if d.weekday() not in days_off]


def overlaps(start_a: datetime, end_a: datetime, start_b: datetime, end_b: datetime) -> bool:
    return start_a < end_b and start_b < end_a


def free_slots(
    day: date,
    duration_min: int,
    busy: list[tuple[datetime, datetime]],
    open_time: time,
    close_time: time,
    step_min: int,
    now: datetime,
) -> list[datetime]:
    """Все начала услуги, при которых она помещается в рабочий день
    и не пересекается с уже занятым временем. Прошедшее время не предлагается.

    Все datetime — «наивные» в местном времени заведения.
    """
    duration = timedelta(minutes=duration_min)
    step = timedelta(minutes=step_min)
    start = datetime.combine(day, open_time)
    closing = datetime.combine(day, close_time)

    result = []
    while start + duration <= closing:
        end = start + duration
        if start > now and not any(overlaps(start, end, b_start, b_end) for b_start, b_end in busy):
            result.append(start)
        start += step
    return result
