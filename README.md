# AI Business Assistant for Telegram

**An AI administrator for a service business. It understands normal messages ("can I get a haircut and beard trim tomorrow after 6?"), answers questions from the business's price list and FAQ, books and cancels appointments, and hands the chat to a human manager when needed.**

Built on Claude (Anthropic API) with tool use: the AI decides what to do, and the bot's own code does the actual work (checking free time, writing to the database).

🇷🇺 [На русском ниже](#на-русском)

## Example conversation

![Real conversation with the assistant](docs/dialog.png)

The same flow in English:

```
Client:    How much is a haircut with beard? Do you have anything tomorrow after 6?
Assistant: Haircut + beard is 700 UAH and takes 90 minutes. Tomorrow I have 18:00 or 18:30.
           Which one suits you? I'll also need your name and phone number.
Client:    18:00, Ivan, +380 67 123 45 67
Assistant: Booking: haircut + beard, tomorrow (Tue) at 18:00, Ivan, +380671234567. Confirm?
Client:    yes
Assistant: Done! See you tomorrow at 18:00. I'll send a reminder 2 hours before. ✂️
```

The owner gets a Telegram notification for each booking, each cancellation and each "client needs a manager" request.

## Features

- **Natural language** in any language the client writes in (Russian, Ukrainian, English, ...)
- **Answers from the business's own information** (`bot/knowledge.md` + service list). It does not invent prices or facts, and asks a manager when it does not know
- **Real availability**: free time is calculated from working hours, service length and existing bookings, never guessed by the AI
- **Booking, viewing and cancelling** appointments, with explicit confirmation before each action
- **Handoff to a human**: the manager gets a summary of what the client needs
- **Reminders** 2 hours before the visit; `/today` and `/tomorrow` for the owner
- **Safe by design**: the client's Telegram ID is set by the code, not by the AI, so a client cannot see or cancel other people's bookings even by tricking the AI
- **Robust**: API errors, refusals and invalid AI tool calls are handled, and the client always gets a polite answer

## How it works

```
Client message ──► Claude (system prompt: role, rules, price list, FAQ)
                      │
                      ├─► text answer ───────────────────────────► client
                      │
                      └─► tool call, e.g. find_free_slots(...)
                             │
                             ▼
                      bot code checks the database ──► result back to Claude ──► ...
```

Tools: `find_free_slots`, `book_appointment`, `list_my_bookings`, `cancel_booking`, `call_manager`.

## Quick start

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy the token.
2. Get access to Claude: run `ant auth login` (Anthropic CLI), or create an API key at [console.anthropic.com](https://console.anthropic.com).
3. Run:

```bash
pip install -r requirements.txt
python -m bot.main
```

On first start the bot asks for the token and the API key and saves them to `.env`.

4. Send `/myid` to the bot and put the number into `ADMIN_IDS` in `.env` to receive notifications.

## Adapting it for a client

- `bot/config.py`: services, prices, durations, working hours
- `bot/knowledge.md`: everything else the assistant should know (address, payment, parking, rules, FAQ)
- `.env`: the model (`CLAUDE_MODEL`) and the reasoning effort (`CLAUDE_EFFORT`)

## Tests

```bash
python -m pytest -q
```

`tests/test_assistant.py` replaces Claude with a scripted fake and checks the whole loop: tool execution, database writes, owner notifications, conversation history, isolation between clients, error and refusal handling.

**Tech:** Python, Anthropic API (Claude, tool use, server-side fallbacks, prompt caching), aiogram 3, SQLite, pytest

---

## На русском

**ИИ-администратор для бизнеса в сфере услуг. Понимает обычные сообщения («можно на стрижку с бородой завтра после 18?»), отвечает на вопросы по прайсу и FAQ, записывает и отменяет визиты, а при необходимости передаёт разговор живому менеджеру.**

Работает на Claude (Anthropic API) с инструментами: ИИ решает, что сделать, а код бота выполняет само действие (проверяет свободное время, пишет в базу).

### Пример диалога

На скриншоте выше реальный диалог: клиент пишет «есть окно на завтра на обед, времени около часа», ассистент сам подбирает подходящие услуги, свободное время и записывает.

### Возможности

- **Понимает обычную речь** на языке клиента (русский, украинский, английский и другие)
- **Отвечает только по информации бизнеса** (`bot/knowledge.md` и список услуг). Цены и факты не выдумывает, а если не знает ответа, зовёт менеджера
- **Реальное свободное время**: рассчитывается по часам работы, длительности услуги и существующим записям, а не угадывается ИИ
- **Запись, просмотр и отмена** визитов, перед каждым действием ИИ просит подтверждение
- **Передача человеку**: менеджер получает краткое описание того, что нужно клиенту
- **Напоминания** за 2 часа до визита; команды `/today` и `/tomorrow` для владельца
- **Безопасность**: Telegram ID клиента подставляет код, а не ИИ, поэтому клиент не может увидеть или отменить чужие записи, даже если попытается обмануть ИИ
- **Надёжность**: ошибки API, отказы модели и неверные вызовы инструментов обрабатываются, и клиент всегда получает вежливый ответ

### Запуск

1. Создайте бота у [@BotFather](https://t.me/BotFather) и скопируйте токен.
2. Получите доступ к Claude: выполните `ant auth login` (Anthropic CLI) или создайте API-ключ на [console.anthropic.com](https://console.anthropic.com).
3. Установите зависимости и запустите:

```bash
pip install -r requirements.txt
python -m bot.main
```

При первом запуске бот спросит токен и API-ключ и сохранит их в `.env`.

4. Отправьте боту `/myid` и впишите полученное число в `ADMIN_IDS` в файле `.env`, чтобы получать уведомления.

### Настройка под клиента

- `bot/config.py`: услуги, цены, длительность, часы работы
- `bot/knowledge.md`: всё остальное, что должен знать ассистент (адрес, оплата, парковка, правила, частые вопросы)
- `.env`: модель (`CLAUDE_MODEL`) и глубина размышлений (`CLAUDE_EFFORT`)

Название, адрес и телефон в примере вымышленные.
