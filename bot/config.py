"""Настройки: секреты — из .env, всё о бизнесе — здесь и в knowledge.md."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv


@dataclass(frozen=True)
class Service:
    code: str
    name: str
    minutes: int
    price: int  # грн


# Каталог услуг. ИИ берёт цены и длительность отсюда, а не придумывает их.
SERVICES: list[Service] = [
    Service("haircut", "Мужская стрижка", 60, 500),
    Service("beard", "Оформление бороды", 30, 300),
    Service("combo", "Стрижка + борода", 90, 700),
    Service("kids", "Детская стрижка (до 12 лет)", 30, 350),
    Service("buzz", "Стрижка машинкой", 30, 250),
]
SERVICES_BY_CODE = {s.code: s for s in SERVICES}

KNOWLEDGE_FILE = Path(__file__).with_name("knowledge.md")


@dataclass(frozen=True)
class Settings:
    bot_token: str
    admin_ids: frozenset[int]
    claude_model: str = "claude-opus-5-5"
    claude_effort: str = "low"  # для чата хватает low; medium/high — дольше и дороже
    db_path: str = "bookings.db"
    tz: ZoneInfo = field(default_factory=lambda: ZoneInfo("Europe/Kyiv"))
    open_time: time = time(10, 0)
    close_time: time = time(20, 0)
    slot_step_min: int = 30
    days_ahead: int = 14
    days_off: frozenset[int] = frozenset({6})  # 6 = воскресенье
    remind_before_min: int = 120
    business_name: str = "Barbershop «Lezvie»"


def _ask_and_save(name: str, prompt: str, check, env_path: str = ".env") -> str:
    """Первый запуск: спросить значение в консоли и дописать в .env."""
    print(prompt)
    value = input("> ").strip()
    if not check(value):
        raise RuntimeError(f"Похоже, это не {name}. Запустите бота ещё раз и вставьте правильное значение.")
    with open(env_path, "a", encoding="utf-8") as f:
        f.write(f"{name}={value}\n")
    print(f"Сохранено в .env.\n")
    os.environ[name] = value
    return value


def load_settings() -> Settings:
    load_dotenv()
    interactive = sys.stdin.isatty()

    token = os.getenv("BOT_TOKEN", "").strip()
    if not token and interactive:
        token = _ask_and_save("BOT_TOKEN", "Вставьте токен бота от @BotFather и нажмите Enter:", lambda v: ":" in v)
    if not token:
        raise RuntimeError("Не задан BOT_TOKEN (токен от @BotFather) в файле .env.")

    # Ключ Claude: либо ANTHROPIC_API_KEY, либо вход через `ant auth login` — SDK найдёт его сам.
    has_ant_profile = (Path.home() / ".config" / "anthropic").exists()
    if not os.getenv("ANTHROPIC_API_KEY") and not has_ant_profile and interactive:
        _ask_and_save("ANTHROPIC_API_KEY", "Вставьте API-ключ Claude (console.anthropic.com → API Keys) и нажмите Enter:",
                      lambda v: v.startswith("sk-ant-"))

    admins = frozenset(int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x)
    return Settings(
        bot_token=token,
        admin_ids=admins,
        claude_model=os.getenv("CLAUDE_MODEL", "claude-opus-5-5"),
        claude_effort=os.getenv("CLAUDE_EFFORT", "low"),
        db_path=os.getenv("DB_PATH", "bookings.db"),
        tz=ZoneInfo(os.getenv("TIMEZONE", "Europe/Kyiv")),
    )
