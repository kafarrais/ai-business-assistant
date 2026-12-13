"""Telegram: любой текст клиента уходит ИИ-ассистенту, плюс команды владельца."""

from __future__ import annotations

import asyncio
import html
from datetime import datetime, timedelta

from aiogram import Bot, F, Router
from aiogram.enums import ChatAction
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from .assistant import WEEKDAYS, Assistant, Client
from .config import SERVICES_BY_CODE, Settings
from .db import Database

router = Router()

WELCOME = (
    "Здравствуйте! Я онлайн-администратор {business} 💈\n\n"
    "Пишите как обычному человеку, например:\n"
    "• «Сколько стоит стрижка с бородой?»\n"
    "• «Запишите меня на завтра после 18:00»\n"
    "• «Какие у меня записи?»\n\n"
    "Hello! You can also write to me in English."
)


@router.message(CommandStart())
async def start(message: Message, assistant: Assistant, settings: Settings):
    assistant.reset(message.from_user.id)
    await message.answer(WELCOME.format(business=settings.business_name), parse_mode=None)


@router.message(Command("reset"))
async def reset(message: Message, assistant: Assistant):
    assistant.reset(message.from_user.id)
    await message.answer("Начнём заново 🙂 Чем помочь?", parse_mode=None)


@router.message(Command("myid"))
async def my_id(message: Message):
    await message.answer(f"Ваш Telegram ID: <code>{message.from_user.id}</code>")


@router.message(Command("today", "tomorrow"))
async def admin_schedule(message: Message, db: Database, settings: Settings):
    if message.from_user.id not in settings.admin_ids:
        return
    offset = 1 if message.text.startswith("/tomorrow") else 0
    day = datetime.now(settings.tz).date() + timedelta(days=offset)
    day_start = datetime.combine(day, datetime.min.time())
    bookings = await db.day_schedule(day_start, day_start + timedelta(days=1))
    lines = [f"📋 Записи на {day:%d.%m} ({WEEKDAYS[day.weekday()]}):"]
    for b in bookings:
        lines.append(f"{b.start_at:%H:%M}–{b.end_at:%H:%M} {SERVICES_BY_CODE[b.service_code].name} — "
                     f"{html.escape(b.client_name)}, {html.escape(b.phone)} (#{b.id})")
    if not bookings:
        lines.append("Записей нет.")
    await message.answer("\n".join(lines))


@router.message(F.text)
async def chat(message: Message, assistant: Assistant, bot: Bot):
    user = message.from_user
    who = Client(user_id=user.id, username=user.username, first_name=user.first_name)

    # «печатает…», пока ИИ думает
    async def typing():
        while True:
            await bot.send_chat_action(message.chat.id, ChatAction.TYPING)
            await asyncio.sleep(4)

    typing_task = asyncio.create_task(typing())
    try:
        answer = await assistant.reply(who, message.text[:2000])
    finally:
        typing_task.cancel()
    # parse_mode=None: ответ ИИ показываем как обычный текст
    for i in range(0, len(answer), 4000):
        await message.answer(answer[i:i + 4000], parse_mode=None)


@router.message()
async def other(message: Message):
    await message.answer("Я понимаю только текстовые сообщения 🙂", parse_mode=None)
