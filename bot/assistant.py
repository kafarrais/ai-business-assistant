"""ИИ-ассистент на Claude: понимает обычный текст и пользуется инструментами бота.

Как это работает:
1. Сообщение клиента + история диалога отправляются в Claude.
2. Claude либо отвечает текстом, либо просит вызвать инструмент
   (найти свободное время, записать, отменить, позвать менеджера).
3. Мы выполняем инструмент у себя (в нашей базе) и отправляем результат обратно.
4. Повторяем, пока Claude не ответит клиенту текстом.

Важно для безопасности: Telegram ID клиента подставляет код, а не ИИ —
поэтому ИИ физически не может посмотреть или отменить чужую запись.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time as time_module
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable

import anthropic

from .config import KNOWLEDGE_FILE, SERVICES, SERVICES_BY_CODE, Settings
from .db import Database, SlotTakenError
from .slots import free_slots, working_days

log = logging.getLogger(__name__)

MAX_TOOL_STEPS = 8          # защита от бесконечного цикла инструментов
MAX_HISTORY_MESSAGES = 80   # после этого начинаем диалог заново
IDLE_RESET_SECONDS = 3 * 3600
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
PHONE_RE = re.compile(r"^\+?[\d\s\-()]{9,20}$")

# Модели, у которых есть серверный «запасной вариант» при отказе (fallbacks)
MODELS_WITH_FALLBACKS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1"}

FALLBACK_TEXT = ("Извините, сейчас не получается ответить. Попробуйте ещё раз через минуту "
                 "или позвоните администратору: +380 00 000 00 00.")


# --- описание инструментов для Claude ------------------------------------------
TOOLS: list[dict[str, Any]] = [
    {
        "name": "find_free_slots",
        "description": (
            "Find free start times for a service. Always call this before offering times to the client — "
            "never guess availability. Returns free times grouped by date."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "service_code": {"type": "string", "enum": [s.code for s in SERVICES]},
                "date_from": {"type": "string", "description": "First date to check, YYYY-MM-DD."},
                "date_to": {"type": "string", "description": "Last date to check, YYYY-MM-DD (max 7 days after date_from). Same as date_from for one day."},
                "earliest_time": {"type": "string", "description": "Optional. Only times at or after HH:MM, e.g. '18:00' for 'after 6 pm'."},
                "latest_time": {"type": "string", "description": "Optional. Only times at or before HH:MM."},
            },
            "required": ["service_code", "date_from", "date_to"],
        },
    },
    {
        "name": "book_appointment",
        "description": (
            "Book the client. Call ONLY after the client explicitly confirmed service, date, time, name and phone. "
            "The start time must come from find_free_slots."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "service_code": {"type": "string", "enum": [s.code for s in SERVICES]},
                "start": {"type": "string", "description": "Start, YYYY-MM-DDTHH:MM in local time."},
                "client_name": {"type": "string"},
                "phone": {"type": "string", "description": "Client phone number, e.g. +380671234567."},
            },
            "required": ["service_code", "start", "client_name", "phone"],
        },
    },
    {
        "name": "list_my_bookings",
        "description": "List this client's upcoming bookings (with ids).",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "cancel_booking",
        "description": "Cancel one of this client's bookings by id. Ask the client to confirm first.",
        "input_schema": {
            "type": "object",
            "properties": {"booking_id": {"type": "integer"}},
            "required": ["booking_id"],
        },
    },
    {
        "name": "call_manager",
        "description": (
            "Hand the conversation to a human manager: when the answer is not in your information, "
            "the client is unhappy, asks for a specific barber, or asks to talk to a person."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"summary": {"type": "string", "description": "Short summary of what the client needs, in Russian."}},
            "required": ["summary"],
        },
    },
]


def build_system_prompt(settings: Settings) -> str:
    services = "\n".join(f"- {s.code}: {s.name} — {s.minutes} мин, {s.price} грн" for s in SERVICES)
    knowledge = KNOWLEDGE_FILE.read_text(encoding="utf-8")
    return f"""You are the online administrator of {settings.business_name}, chatting with clients in Telegram.

Your job: answer questions about the barbershop and book, show or cancel appointments using your tools.

How to work:
- Reply in the language the client writes in (Russian, Ukrainian, English, ...).
- Keep replies short and friendly, like a good administrator in a messenger. Plain text only: no Markdown, no headings, no **bold**. Emoji are fine in moderation.
- Prices, durations and facts come only from the information below. If something is not there, say you will ask a manager and call call_manager. Never invent facts.
- Times: always check with find_free_slots before offering a time, and offer at most 3–5 options. Resolve words like "tomorrow" or "on Friday" using the current date given in the conversation.
- Booking: you need the service, a free time, the client's name and phone. Before calling book_appointment, repeat all details and get an explicit "yes".
- Cancelling: show the booking and ask for confirmation before cancel_booking. To reschedule, book the new time first, then cancel the old one.
- If the client wants a human, is unhappy, or asks for a specific barber, use call_manager and tell them a manager will reply soon.
- Politely decline topics unrelated to the barbershop.

Services (code: name — duration, price):
{services}

Opening hours: Mon–Sat {settings.open_time:%H:%M}–{settings.close_time:%H:%M}, Sunday closed. Bookings up to {settings.days_ahead} days ahead.

Information about the business:
{knowledge}"""


# --- история диалога ---------------------------------------------------------------
@dataclass
class Conversation:
    messages: list[dict[str, Any]] = field(default_factory=list)
    last_active: float = field(default_factory=time_module.monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass(frozen=True)
class Client:
    """Кто пишет боту. Заполняется кодом из Telegram, а не ИИ."""
    user_id: int
    username: str | None = None
    first_name: str | None = None

    @property
    def label(self) -> str:
        return f"@{self.username}" if self.username else f"id {self.user_id}"


def _history_content(content: list) -> list:
    """Что сохранить в историю из ответа Claude.

    Если сработал запасной вариант (fallback), блоки размышлений и вызовов
    инструментов, которые идут ДО последнего блока fallback, в историю не
    передаются — так требует API. Всё остальное сохраняем без изменений.
    """
    fallback_positions = [i for i, b in enumerate(content) if getattr(b, "type", None) == "fallback"]
    if not fallback_positions:
        return list(content)
    boundary = fallback_positions[-1]
    skip = {"thinking", "redacted_thinking", "tool_use"}
    return [b for i, b in enumerate(content) if i >= boundary or getattr(b, "type", None) not in skip]


def _text_of(content: list) -> str:
    return "\n".join(b.text for b in content if getattr(b, "type", None) == "text" and b.text.strip()).strip()


class Assistant:
    def __init__(self, client: anthropic.AsyncAnthropic, db: Database, settings: Settings,
                 notify_admins: Callable[[str], Awaitable[None]]):
        self.client = client
        self.db = db
        self.settings = settings
        self.notify_admins = notify_admins
        self.system = build_system_prompt(settings)
        self.conversations: dict[int, Conversation] = {}

    # --- публичный метод: сообщение клиента -> ответ -----------------------------------
    async def reply(self, who: Client, text: str) -> str:
        conv = self._conversation(who.user_id)
        async with conv.lock:  # сообщения одного клиента обрабатываем по очереди
            conv.last_active = time_module.monotonic()
            conv.messages.append({"role": "user", "content": text})
            # Текущее время — отдельным системным сообщением после реплики клиента,
            # чтобы не менять системный промпт (он кэшируется).
            conv.messages.append({"role": "system", "content": f"Current local time: {self._now_text()}."})
            try:
                return await self._run(who, conv)
            except anthropic.APIError:
                log.exception("Claude API error")
                self.reset(who.user_id)
                return FALLBACK_TEXT

    def reset(self, user_id: int) -> None:
        self.conversations.pop(user_id, None)

    # --- цикл «Claude ↔ инструменты» ---------------------------------------------------
    async def _run(self, who: Client, conv: Conversation) -> str:
        for _ in range(MAX_TOOL_STEPS):
            response = await self._call_claude(conv.messages)

            if response.stop_reason == "refusal":
                self.reset(who.user_id)
                return FALLBACK_TEXT

            conv.messages.append({"role": "assistant", "content": _history_content(response.content)})

            if response.stop_reason != "tool_use":
                return _text_of(response.content) or FALLBACK_TEXT

            results = []
            for block in response.content:
                if getattr(block, "type", None) != "tool_use":
                    continue
                try:
                    output = await self._execute(who, block.name, block.input)
                    results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})
                except ToolError as e:
                    results.append({"type": "tool_result", "tool_use_id": block.id,
                                    "content": f"Error: {e}", "is_error": True})
            conv.messages.append({"role": "user", "content": results})

        log.warning("Too many tool steps for user %s", who.user_id)
        self.reset(who.user_id)
        return FALLBACK_TEXT

    async def _call_claude(self, messages: list):
        params: dict[str, Any] = dict(
            model=self.settings.claude_model,
            max_tokens=16000,
            system=[{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
            tools=TOOLS,
            messages=messages,
            output_config={"effort": self.settings.claude_effort},
        )
        if self.settings.claude_model in MODELS_WITH_FALLBACKS:
            # если модель откажется отвечать, API само повторит запрос на запасной модели
            params.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        return await self.client.beta.messages.create(**params)

    # --- инструменты -------------------------------------------------------------------
    async def _execute(self, who: Client, name: str, args: dict) -> str:
        handler = {
            "find_free_slots": self._find_free_slots,
            "book_appointment": self._book,
            "list_my_bookings": self._list_bookings,
            "cancel_booking": self._cancel,
            "call_manager": self._call_manager,
        }.get(name)
        if handler is None:
            raise ToolError(f"unknown tool {name}")
        if not isinstance(args, dict):
            raise ToolError("tool input must be an object")
        try:
            result = await handler(who, **args)
        except TypeError as e:  # лишние или пропущенные параметры
            raise ToolError(f"bad arguments: {e}")
        return json.dumps(result, ensure_ascii=False)

    async def _find_free_slots(self, who: Client, service_code: str, date_from: str, date_to: str,
                               earliest_time: str | None = None, latest_time: str | None = None) -> dict:
        service = _service(service_code)
        start, end = _parse_date(date_from), _parse_date(date_to)
        if end < start:
            start, end = end, start
        end = min(end, start + timedelta(days=6))
        after, before = _parse_time(earliest_time), _parse_time(latest_time)

        allowed = set(working_days(self._now().date(), self.settings.days_ahead, self.settings.days_off))
        result: dict[str, list[str]] = {}
        day = start
        while day <= end:
            if day in allowed:
                times = [s for s in await self._slots(day, service.minutes)
                         if (after is None or s.time() >= after) and (before is None or s.time() <= before)]
                result[f"{day:%Y-%m-%d} ({WEEKDAYS[day.weekday()]})"] = [f"{s:%H:%M}" for s in times]
            else:
                result[f"{day:%Y-%m-%d} ({WEEKDAYS[day.weekday()]})"] = ["closed or not bookable yet"]
            day += timedelta(days=1)
        return {"service": service.name, "minutes": service.minutes, "free_times": result}

    async def _book(self, who: Client, service_code: str, start: str, client_name: str, phone: str) -> dict:
        service = _service(service_code)
        try:
            start_at = datetime.strptime(start.strip(), "%Y-%m-%dT%H:%M")
        except ValueError:
            raise ToolError("start must look like 2026-12-15T14:30")
        if not PHONE_RE.match(phone.strip()):
            raise ToolError("invalid phone number, ask the client again")
        name = client_name.strip()[:60]
        if not name:
            raise ToolError("client name is empty")
        if start_at.date() not in working_days(self._now().date(), self.settings.days_ahead, self.settings.days_off) \
                or start_at not in await self._slots(start_at.date(), service.minutes):
            raise ToolError("this time is not free, call find_free_slots and offer other times")
        try:
            booking = await self.db.create_booking(who.user_id, name, _normalize_phone(phone), service.code,
                                                   start_at, service.minutes)
        except SlotTakenError:
            raise ToolError("this time was just taken by someone else, offer other times")

        await self.notify_admins(
            f"🆕 Новая запись #{booking.id} (через ИИ-ассистента)\n💈 {service.name}\n"
            f"📅 {start_at:%d.%m} {WEEKDAYS[start_at.weekday()]}, {start_at:%H:%M}\n"
            f"👤 {name} ({who.label})\n📱 {booking.phone}"
        )
        return {"ok": True, "booking_id": booking.id, "service": service.name,
                "start": f"{start_at:%Y-%m-%d %H:%M}", "reminder": "client gets a reminder 2 hours before"}

    async def _list_bookings(self, who: Client) -> dict:
        items = await self.db.user_upcoming(who.user_id, self._now())
        return {"bookings": [
            {"booking_id": b.id, "service": SERVICES_BY_CODE[b.service_code].name,
             "start": f"{b.start_at:%Y-%m-%d %H:%M} ({WEEKDAYS[b.start_at.weekday()]})"}
            for b in items
        ]}

    async def _cancel(self, who: Client, booking_id: int) -> dict:
        booking = await self.db.cancel(int(booking_id), user_id=who.user_id)  # только свои записи
        if booking is None:
            raise ToolError("no active booking with this id for this client")
        await self.notify_admins(
            f"❌ Отмена записи #{booking.id} (через ИИ-ассистента)\n"
            f"📅 {booking.start_at:%d.%m %H:%M}\n👤 {booking.client_name}, 📱 {booking.phone}"
        )
        return {"ok": True, "cancelled_booking_id": booking.id}

    async def _call_manager(self, who: Client, summary: str) -> dict:
        await self.notify_admins(f"🙋 Клиенту нужен менеджер\n👤 {who.first_name or ''} ({who.label})\n💬 {summary}")
        return {"ok": True, "note": "manager notified, they will write to the client in Telegram soon"}

    # --- вспомогательное -----------------------------------------------------------------
    def _conversation(self, user_id: int) -> Conversation:
        conv = self.conversations.get(user_id)
        stale = conv and (time_module.monotonic() - conv.last_active > IDLE_RESET_SECONDS
                          or len(conv.messages) > MAX_HISTORY_MESSAGES)
        if conv is None or stale:
            # Начинаем диалог заново, а не обрезаем старые сообщения:
            # API требует, чтобы история только дополнялась.
            conv = self.conversations[user_id] = Conversation()
        return conv

    def _now(self) -> datetime:
        return datetime.now(self.settings.tz).replace(tzinfo=None, second=0, microsecond=0)

    def _now_text(self) -> str:
        now = self._now()
        return f"{now:%Y-%m-%d} ({WEEKDAYS[now.weekday()]}) {now:%H:%M}"

    async def _slots(self, day: date, minutes: int) -> list[datetime]:
        day_start = datetime.combine(day, datetime.min.time())
        busy = await self.db.busy_intervals(day_start, day_start + timedelta(days=1))
        s = self.settings
        return free_slots(day, minutes, busy, s.open_time, s.close_time, s.slot_step_min, self._now())


class ToolError(Exception):
    """Ошибка, которую мы показываем Claude, чтобы он исправился."""


def _service(code: str):
    service = SERVICES_BY_CODE.get(code)
    if service is None:
        raise ToolError(f"unknown service_code {code!r}")
    return service


def _parse_date(text: str) -> date:
    try:
        return datetime.strptime(text.strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ToolError(f"bad date {text!r}, use YYYY-MM-DD")


def _parse_time(text: str | None):
    if not text:
        return None
    try:
        return datetime.strptime(text.strip(), "%H:%M").time()
    except ValueError:
        raise ToolError(f"bad time {text!r}, use HH:MM")


def _normalize_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    return f"+{digits}" if phone.strip().startswith("+") or len(digits) >= 11 else digits
