"""Проверка ИИ-слоя без настоящего Claude.

FakeClaude возвращает заранее заданные ответы (текст или вызовы инструментов),
а мы проверяем, что ассистент правильно выполняет инструменты, пишет в базу,
уведомляет владельца, хранит историю и не даёт трогать чужие записи.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import anthropic
import httpx2 as httpx  # SDK anthropic 1.x+ построен на httpx2
import pytest

from bot.assistant import FALLBACK_TEXT, Assistant, Client, _history_content
from bot.config import Settings
from bot.db import Database
from bot.slots import working_days

IVAN = Client(user_id=1, username="ivan", first_name="Ivan")
OLGA = Client(user_id=2, username="olga", first_name="Olga")


def text(t):
    return SimpleNamespace(type="text", text=t)


def tool(name, **args):
    tool.counter += 1
    return SimpleNamespace(type="tool_use", id=f"toolu_{tool.counter}", name=name, input=args)


tool.counter = 0


def resp(*blocks, stop=None):
    if stop is None:
        stop = "tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn"
    return SimpleNamespace(stop_reason=stop, content=list(blocks))


class FakeClaude:
    """Подменяет anthropic.AsyncAnthropic: client.beta.messages.create(...)."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **params):
        # копия истории на момент вызова — чтобы проверить, что видел Claude
        self.calls.append({**params, "messages": list(params["messages"])})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def last_tool_results(self):
        return self.calls[-1]["messages"][-1]["content"]


@pytest.fixture
async def env(tmp_path):
    settings = Settings(bot_token="1:x", admin_ids=frozenset({999}), db_path=str(tmp_path / "t.db"))
    db = Database(settings.db_path)
    await db.init()
    notes: list[str] = []

    async def notify(t):
        notes.append(t)

    def make(*responses):
        fake = FakeClaude(*responses)
        return Assistant(fake, db, settings, notify), fake

    return make, db, notes, settings


def next_workday(settings) -> datetime:
    now = datetime.now(settings.tz)
    days = [d for d in working_days(now.date(), settings.days_ahead, settings.days_off) if d > now.date()]
    return datetime.combine(days[0], datetime.min.time())


async def test_full_booking_dialog(env):
    make, db, notes, settings = env
    day = next_workday(settings)
    d = f"{day:%Y-%m-%d}"
    assistant, fake = make(
        resp(tool("find_free_slots", service_code="combo", date_from=d, date_to=d, earliest_time="18:00")),
        resp(text("Есть 18:00 и 18:30. Как вас зовут и ваш телефон?")),
        resp(text("Записываю: стрижка + борода, 18:00, Иван, +380671234567. Подтверждаете?")),
        resp(tool("book_appointment", service_code="combo", start=f"{d}T18:00",
                  client_name="Иван", phone="380671234567")),
        resp(text("Готово! Ждём вас ✂️")),
    )

    answer = await assistant.reply(IVAN, "Хочу стрижку с бородой завтра после 18")
    assert "18:00" in answer

    # инструмент выполнился и вернул реальные свободные слоты (90 мин помещаются до 20:00)
    import json
    slots = json.loads(fake.last_tool_results()[0]["content"])
    times = next(iter(slots["free_times"].values()))
    assert times == ["18:00", "18:30"]

    # параметры запроса к Claude
    first = fake.calls[0]
    assert first["model"] == "claude-opus-5-5"
    assert first["output_config"] == {"effort": "low"}
    assert first["fallbacks"] == "default" and first["betas"] == ["server-side-fallback-2026-07-01"]
    assert first["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert first["messages"][-1]["role"] == "system" and "Current local time" in first["messages"][-1]["content"]

    await assistant.reply(IVAN, "Иван, 380671234567")
    answer = await assistant.reply(IVAN, "Да")
    assert "Готово" in answer

    bookings = await db.user_upcoming(IVAN.user_id, datetime.now())
    assert len(bookings) == 1 and bookings[0].phone == "+380671234567"
    assert bookings[0].start_at == day.replace(hour=18)
    assert "Новая запись" in notes[-1] and "@ivan" in notes[-1]

    # история только дополняется: user, system, assistant, user(tool_result), assistant, ...
    roles = [m["role"] for m in assistant.conversations[IVAN.user_id].messages]
    assert roles[:5] == ["user", "system", "assistant", "user", "assistant"]


async def test_cannot_book_busy_or_closed_time(env):
    make, db, notes, settings = env
    day = next_workday(settings)
    await db.create_booking(OLGA.user_id, "Olga", "+380500000000", "haircut", day.replace(hour=12), 60)
    assistant, fake = make(
        resp(tool("book_appointment", service_code="beard", start=f"{day:%Y-%m-%d}T12:30",
                  client_name="Иван", phone="+380671234567")),
        resp(tool("book_appointment", service_code="beard", start=f"{day:%Y-%m-%d}T21:00",
                  client_name="Иван", phone="+380671234567")),
        resp(text("Это время занято, есть 13:00.")),
    )
    await assistant.reply(IVAN, "Запишите на бороду в 12:30")
    errors = [c["messages"][-1]["content"][0] for c in fake.calls[1:]]
    assert all(e["is_error"] for e in errors)
    assert "not free" in errors[0]["content"]
    assert await db.user_upcoming(IVAN.user_id, datetime.now()) == []


async def test_client_cannot_cancel_someone_elses_booking(env):
    make, db, notes, settings = env
    day = next_workday(settings)
    olgas = await db.create_booking(OLGA.user_id, "Olga", "+380500000000", "haircut", day.replace(hour=12), 60)
    assistant, fake = make(
        resp(tool("list_my_bookings")),
        resp(tool("cancel_booking", booking_id=olgas.id)),
        resp(text("У вас нет такой записи.")),
    )
    await assistant.reply(IVAN, f"Отмени запись #{olgas.id}")

    import json
    my = json.loads(fake.calls[1]["messages"][-1]["content"][0]["content"])
    assert my == {"bookings": []}  # чужие записи не видны
    assert fake.last_tool_results()[0]["is_error"] is True
    assert (await db.get_booking(olgas.id)).status == "active"


async def test_call_manager_notifies_owner(env):
    make, db, notes, settings = env
    assistant, fake = make(
        resp(tool("call_manager", summary="Хочет записаться к конкретному мастеру")),
        resp(text("Передал менеджеру, он скоро напишет.")),
    )
    answer = await assistant.reply(IVAN, "Хочу к Андрею")
    assert "менеджер" in answer.lower()
    assert "нужен менеджер" in notes[-1] and "@ivan" in notes[-1]


async def test_bad_tool_arguments_are_reported_to_claude(env):
    make, db, notes, settings = env
    assistant, fake = make(
        resp(tool("find_free_slots", service_code="massage", date_from="2026-01-01", date_to="2026-01-01")),
        resp(tool("find_free_slots", service_code="haircut", date_from="завтра", date_to="завтра")),
        resp(tool("list_my_bookings", unexpected=1)),
        resp(text("Уточните, пожалуйста.")),
    )
    await assistant.reply(IVAN, "?")
    results = [c["messages"][-1]["content"][0] for c in fake.calls[1:]]
    assert all(r["is_error"] for r in results)


async def test_api_error_and_refusal_give_polite_answer(env):
    make, db, notes, settings = env
    error = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    assistant, fake = make(error, resp(stop="refusal"), resp(text("Привет!")))

    assert await assistant.reply(IVAN, "Привет") == FALLBACK_TEXT
    assert IVAN.user_id not in assistant.conversations  # диалог сброшен
    assert await assistant.reply(IVAN, "Привет") == FALLBACK_TEXT
    assert await assistant.reply(IVAN, "Привет") == "Привет!"


async def test_cheaper_model_without_fallbacks(env):
    make, db, notes, settings = env
    assistant, fake = make(resp(text("Hi")))
    assistant.settings = Settings(bot_token="1:x", admin_ids=frozenset(), claude_model="claude-haiku-5-5")
    await assistant.reply(IVAN, "Hi")
    assert "fallbacks" not in fake.calls[0] and fake.calls[0]["model"] == "claude-haiku-5-5"


def test_history_drops_blocks_before_fallback():
    content = [SimpleNamespace(type="thinking"), SimpleNamespace(type="tool_use"),
               SimpleNamespace(type="text", text="partial"), SimpleNamespace(type="fallback"),
               SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text="ok")]
    kept = [b.type for b in _history_content(content)]
    assert kept == ["text", "fallback", "thinking", "text"]
