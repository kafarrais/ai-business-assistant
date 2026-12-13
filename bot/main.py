"""Точка входа: py -m bot.main  (Mac/Linux: python3 -m bot.main)"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

import anthropic
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand

from .assistant import Assistant
from .config import SERVICES_BY_CODE, Settings, load_settings
from .db import Database
from .handlers import router


def make_notifier(bot: Bot, settings: Settings):
    async def notify_admins(text: str) -> None:
        for admin_id in settings.admin_ids:
            try:
                await bot.send_message(admin_id, text, parse_mode=None)
            except Exception:
                logging.exception("Could not notify admin %s", admin_id)
    return notify_admins


async def reminder_loop(bot: Bot, db: Database, settings: Settings) -> None:
    """Раз в минуту проверяет, кому пора напомнить о визите."""
    while True:
        try:
            now = datetime.now(settings.tz).replace(tzinfo=None, second=0, microsecond=0)
            for b in await db.due_reminders(now, settings.remind_before_min):
                try:
                    await bot.send_message(
                        b.user_id,
                        f"Напоминаем: сегодня в {b.start_at:%H:%M} у вас «{SERVICES_BY_CODE[b.service_code].name}». "
                        f"Ждём вас! 💈\nReminder: your appointment is today at {b.start_at:%H:%M}.",
                        parse_mode=None,
                    )
                finally:
                    await db.mark_reminded(b.id)
        except Exception:
            logging.exception("Reminder loop error")
        await asyncio.sleep(60)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = load_settings()
    db = Database(settings.db_path)
    await db.init()

    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    assistant = Assistant(anthropic.AsyncAnthropic(), db, settings, make_notifier(bot, settings))

    dp = Dispatcher(db=db, settings=settings, assistant=assistant)
    dp.include_router(router)
    await bot.set_my_commands([
        BotCommand(command="start", description="Начать / Start"),
        BotCommand(command="reset", description="Начать диалог заново"),
    ])

    logging.info("Assistant model: %s, effort: %s", settings.claude_model, settings.claude_effort)
    reminders = asyncio.create_task(reminder_loop(bot, db, settings))
    try:
        await dp.start_polling(bot)
    finally:
        reminders.cancel()


if __name__ == "__main__":
    asyncio.run(main())
