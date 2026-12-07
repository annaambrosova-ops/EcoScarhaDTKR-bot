import asyncio
import csv
from html import escape
import io
import logging
import os
import re
from urllib.parse import urlparse

import aiohttp
from aiogram import Bot, Dispatcher, F, types
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)
from aiohttp import web

# ==========================================
# 🔑 НАЛАШТУВАННЯ ТА ЗМІННІ ОТОЧЕННЯ
# ==========================================

# Токен береться виключно із налаштувань Render (Environment Variables)
BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = 1218438551

# 🔗 Публічне CSV-посилання на Google Таблицю Дайджесту
GOOGLE_SHEET_CSV_URL = "https://docs.google.com/spreadsheets/d/e/2PACX-1vQX4VVekM7ZCLhwk1HRuUXPVCK0L5uQgmulQd60j3skRWuZe43cICCCJy-nw8uRREW4X-IecsWZ2APN/pub?gid=0&single=true&output=csv"

# 🔗 Публічне CSV-посилання на аркуш зі статистикою / користувачами (для перманентної розсилки)
USERS_SHEET_CSV_URL = "https://docs.google.com/spreadsheets/d/e/2PACX-1vQX4VVekM7ZCLhwk1HRuUXPVCK0L5uQgmulQd60j3skRWuZe43cICCCJy-nw8uRREW4X-IecsWZ2APN/pub?gid=1278979840&single=true&output=csv"

# 🔗 Посилання на Політику конфіденційності (замініть на посилання на файл після затвердження)
PRIVACY_POLICY_URL = "https://dtkr.com.ua"

# 📝 Google Form URL для фонової фіксації метрик
FORM_RESPONSE_URL = "https://docs.google.com/forms/d/e/1FAIpQLSfYWUz4EUQ5MaidbSJ5Ia68htaKmLuM0wgsC1untD5AWSrtmA/formResponse"
ENTRY_USER_ID = "entry.1958461916"
ENTRY_USER_NAME = "entry.419983157"
ENTRY_BUTTON_NAME = "entry.1993283542"

# 📌 Опис бота (для /start та кнопки "ℹ️ Про бота")
ABOUT_TEXT = (
    "🤖 <b>Ласкаво просимо до бота «ЕкоСкарга ДТКР»!</b>\n\n"
    "Цей цифровий сервіс створено Громадською спілкою «Досить труїти Кривий Ріг» "
    "за підтримки ПРООН у межах проєкту «Зелена демократія та громадський контроль».\n\n"
    "<b>Чим корисний бот:</b>\n"
    "• 📋 <b>Подати скаргу / звернення:</b> покрокові алгоритми та завантаження готових шаблонів звернень (.docx).\n"
    "• 📢 <b>Дайджест дозвільних процедур:</b> щотижневий моніторинг ОВД, СЕО, дозволів на викиди та громадських слухань.\n"
    "• 📞 <b>Довідник інстанцій:</b> контакти та гарячі лінії контролюючих органів.\n"
    "• 📚 <b>База знань:</b> роз'яснення екологічних прав та норм законодавства.\n\n"
    "💡 Обирайте потрібний розділ у меню нижче, щоб розпочати роботу!"
)

# База користувачів у оперативній пам'яті
users_db = set()
# Захищене сховище фонових задач, щоб Python не видаляв їх завчасно
background_tasks = set()

logging.basicConfig(level=logging.INFO)
bot = Bot(
    token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML)
)
dp = Dispatcher()


# ==========================================
# 🛡️ ДОПОМІЖНІ ФУНКЦІЇ БЕЗПЕКИ ТА ФОНУ
# ==========================================


def run_in_background(coro):
    """Запускає фонову задачу із захистом від передчасного видалення з пам'яті."""
    task = asyncio.create_task(coro)
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)


BLOCKED_HOSTS = ("t.me", "telegram.me", "telegram.dog")


def is_safe_link(url: str) -> bool:
    """Перевіряє, чи є посилання безпечним (лише http/https і без сторонніх Telegram-каналів)."""
    if not url:
        return False
    try:
        parsed = urlparse(url.strip())
        host = (parsed.hostname or "").lower()
        return (
            parsed.scheme in ("http", "https")
            and host not in BLOCKED_HOSTS
            and not any(host.endswith("." + b) for b in BLOCKED_HOSTS)
        )
    except Exception:
        return False


def sanitize_text(text: str) -> str:
    """Очищає текст від можливих згадок сторонніх Telegram-посилань та екранує HTML-символи."""
    if not text:
        return ""
    cleaned = re.sub(
        r"(https?://|tg://)?(t\.me|telegram\.me|telegram\.dog)/\S+",
        "[посилання приховано]",
        text,
        flags=re.IGNORECASE,
    )
    return escape(cleaned)


async def send_long_message(
    target_message: types.Message, text: str, edit_first: bool = True
):
    """Розбиває довгий текст на частини до 4000 символів, щоб уникнути ліміту Telegram."""
    max_len = 4000
    if len(text) <= max_len:
        if edit_first:
            await target_message.edit_text(
                text, disable_web_page_preview=True
            )
        else:
            await target_message.answer(text, disable_web_page_preview=True)
        return

    parts = []
    current_part = ""
    for block in text.split("\n\n"):
        if len(current_part) + len(block) + 2 <= max_len:
            current_part += block + "\n\n"
        else:
            if current_part:
                parts.append(current_part.strip())
            current_part = block + "\n\n"
    if current_part:
        parts.append(current_part.strip())

    for i, part in enumerate(parts):
        if i == 0 and edit_first:
            await target_message.edit_text(
                part, disable_web_page_preview=True
            )
        else:
            await target_message.answer(part, disable_web_page_preview=True)
            await asyncio.sleep(0.2)


async def fetch_all_user_ids() -> set[int]:
    """Збирає унікальні user_id із поточної пам'яті та опублікованого CSV-аркуша статистики."""
    all_ids = set(users_db)

    if not USERS_SHEET_CSV_URL:
        return all_ids

    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(USERS_SHEET_CSV_URL) as response:
                if response.status != 200:
                    logging.warning(
                        f"Не вдалося завантажити CSV користувачів: HTTP {response.status}"
                    )
                    return all_ids
                content = await response.text(encoding="utf-8")

        reader = csv.DictReader(io.StringIO(content))
        for row in reader:
            raw_id = (row.get("user_id") or "").strip()
            if raw_id.isdigit():
                all_ids.add(int(raw_id))
    except Exception as e:
        logging.error(f"Помилка читання user_id з Google Таблиці: {e}")

    return all_ids


# ==========================================
# 📊 ФОНОВА РЕЄСТРАЦІЯ ТА МЕТРИКИ В GOOGLE FORM
# ==========================================


async def log_user_to_google_form(user: types.User, button_name: str = "/start"):
    """Фоново відправляє ID, username та назву натиснутої кнопки у Google Form."""
    users_db.add(user.id)

    user_name = user.username or f"{user.first_name} {user.last_name or ''}".strip()
    data = {
        ENTRY_USER_ID: str(user.id),
        ENTRY_USER_NAME: user_name,
        ENTRY_BUTTON_NAME: button_name,
    }

    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(FORM_RESPONSE_URL, data=data) as resp:
                logging.info(f"Google Form HTTP Status: {resp.status}")
                if resp.status != 200:
                    body = await resp.text()
                    logging.error(f"Google Form Response Body: {body[:200]}")
    except Exception as e:
        logging.error(f"Помилка фонового запису в Google Form: {e}")


# ==========================================
# ⌨️ КЛАВІАТУРИ
# ==========================================

main_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📋 Подати скаргу / звернення")],
        [
            KeyboardButton(text="📢 Дайджест дозвільних процедур"),
            KeyboardButton(text="📞 Довідник інстанцій"),
        ],
        [
            KeyboardButton(text="📚 База знань"),
            KeyboardButton(text="🎓 Школа зеленої демократії"),
        ],
        [
            KeyboardButton(text="ℹ️ Контакти ГС «ДТКР»"),
            KeyboardButton(text="ℹ️ Про бота"),
        ],
    ],
    resize_keyboard=True,
)

privacy_keyboard = InlineKeyboardMarkup(
    inline_keyboard=[
        [
            InlineKeyboardButton(
                text="📄 Політика конфіденційності", url=PRIVACY_POLICY_URL
            )
        ]
    ]
)

digest_categories_keyboard = InlineKeyboardMarkup(
    inline_keyboard=[
        [
            InlineKeyboardButton(text="🌿 ОВД", callback_data="digest_cat:овд"),
            InlineKeyboardButton(text="🗺 СЕО", callback_data="digest_cat:сео"),
        ],
        [
            InlineKeyboardButton(
                text="🏭 Дозвіл на викиди", callback_data="digest_cat:викиди"
            ),
            InlineKeyboardButton(
                text="⚙️ Інтегрований дозвіл",
                callback_data="digest_cat:інтегрований",
            ),
        ],
        [
            InlineKeyboardButton(
                text="⚖️ Законодавство",
                callback_data="digest_cat:законодавство",
            ),
            InlineKeyboardButton(
                text="📋 Усі активні процедури",
                callback_data="digest_cat:all",
            ),
        ],
    ]
)

CATEGORY_TITLES = {
    "овд": "Оцінка впливу на довкілля (ОВД)",
    "сео": "Стратегічна екологічна оцінка (СЕО)",
    "викиди": "Дозволи на викиди",
    "інтегрований": "Інтегровані дозволи",
    "законодавство": "Зміни у законодавстві",
    "all": "Усі активні процедури",
}


# ==========================================
# 🌐 ВЕБ-СЕРВЕР ДЛЯ RENDER (Keep-Alive)
# ==========================================


async def handle_healthcheck(request):
    return web.Response(
        text="EcoScarha DTKR Bot is running 24/7!", status=200
    )


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", handle_healthcheck)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    return runner


# ==========================================
# 🤖 ОБРОБНИКИ КОМАНД ТА КНОПОК
# ==========================================


# /start
@dp.message(CommandStart())
async def start_handler(message: types.Message):
    run_in_background(log_user_to_google_form(message.from_user, "/start"))
    await message.answer(ABOUT_TEXT, reply_markup=main_keyboard)
    await message.answer(
        "🔒 Ознайомитися з умовами обробки знеособленої статистики можна нижче:",
        reply_markup=privacy_keyboard,
    )


# ℹ️ Про бота
@dp.message(F.text == "ℹ️ Про бота")
async def about_handler(message: types.Message):
    run_in_background(log_user_to_google_form(message.from_user, "ℹ️ Про бота"))
    await message.answer(ABOUT_TEXT, reply_markup=privacy_keyboard)


# 📊 /stats (Адміністративна статистика)
@dp.message(Command("stats"))
async def stats_handler(message: types.Message):
    if message.from_user.id == ADMIN_ID:
        all_users = await fetch_all_user_ids()
        await message.answer(
            f"📊 <b>Статистика користувачів:</b>\n\n"
            f"Унікальних користувачів у базі (таблиця + сесія): <b>{len(all_users)}</b>\n"
            f"Активних у поточній сесії пам'яті: <b>{len(users_db)}</b>\n\n"
            f"💡 <i>Детальну аналітику по кнопках та датах дивіться у вашій Google Таблиці.</i>"
        )
    else:
        await message.answer("⚠️ Ця команда доступна лише адміністратору.")


# 📢 /broadcast (Масова розсилка від адміна)
@dp.message(Command("broadcast"))
async def broadcast_handler(message: types.Message, command: CommandObject):
    if message.from_user.id != ADMIN_ID:
        await message.answer("⚠️ Ця команда доступна лише адміністратору.")
        return

    text_to_send = (command.args or "").strip()

    if not text_to_send:
        await message.answer(
            "⚠️ <b>Як користуватися розсилкою:</b>\n\n"
            "Введіть команду та через пробіл напишіть текст повідомлення.\n\n"
            "Приклад:\n<code>/broadcast Шановні підписники! Оновлено дайджест процедур ОВД.</code>"
        )
        return

    recipients = await fetch_all_user_ids()

    if not recipients:
        await message.answer("⚠️ База отримувачів наразі порожня.")
        return

    status_msg = await message.answer(
        f"🚀 Розпочинаю розсилку для {len(recipients)} користувачів..."
    )

    successful = 0
    failed = 0

    for user_id in recipients:
        try:
            await bot.send_message(
                user_id, escape(text_to_send), disable_web_page_preview=True
            )
            successful += 1
            await asyncio.sleep(0.05)
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 0.5)
            try:
                await bot.send_message(
                    user_id,
                    escape(text_to_send),
                    disable_web_page_preview=True,
                )
                successful += 1
            except Exception as retry_err:
                logging.error(f"Повторна спроба для {user_id} не вдалася: {retry_err}")
                failed += 1
        except TelegramForbiddenError:
            logging.info(f"Користувач {user_id} заблокував бота.")
            failed += 1
        except Exception as e:
            logging.error(f"Не вдалося надіслати {user_id}: {e}")
            failed += 1

    await status_msg.edit_text(
        f"✅ <b>Розсилку завершено!</b>\n\n"
        f"Успішно доставлено: <b>{successful}</b>\n"
        f"Не доставлено: <b>{failed}</b>"
    )


# 📢 Дайджест дозвільних процедур — вибір категорії
@dp.message(F.text == "📢 Дайджест дозвільних процедур")
async def digest_menu_handler(message: types.Message):
    run_in_background(
        log_user_to_google_form(
            message.from_user, "📢 Дайджест дозвільних процедур"
        )
    )
    await message.answer(
        "📢 <b>Дайджест дозвільних процедур та змін законодавства</b>\n\n"
        "Оберіть категорію, яка вас цікавить, щоб переглянути актуальні справи та дедлайни:",
        reply_markup=digest_categories_keyboard,
    )


# 📢 Обробка натискання на категорію Дайджесту
@dp.callback_query(F.data.startswith("digest_cat:"))
async def digest_category_callback(callback: types.CallbackQuery):
    cat_key = callback.data.split(":", 1)[1]
    cat_title = CATEGORY_TITLES.get(cat_key, "Обрана категорія")

    run_in_background(
        log_user_to_google_form(callback.from_user, f"Дайджест: {cat_title}")
    )
    await callback.answer()
    msg = await callback.message.answer(
        f"🔄 Завантажую дані для розділу «{escape(cat_title)}»..."
    )

    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(GOOGLE_SHEET_CSV_URL) as response:
                if response.status != 200:
                    await msg.edit_text(
                        "⚠️ Тимчасово не вдалося завантажити дані. Спробуйте, будь ласка, трохи пізніше."
                    )
                    return
                content = await response.text(encoding="utf-8")

        f = io.StringIO(content)
        reader = csv.DictReader(f)

        text_lines = [f"📢 <b>Дайджест: {escape(cat_title)}</b>\n"]
        has_cases = False

        for row in reader:
            tp = row.get("Тип дозвільної процедури", "").strip()
            company = row.get("Підприємство/Замовник", "").strip()
            case_num = row.get("Номер справи", "").strip()
            desc = row.get("Короткий опис діяльності", "").strip()
            stage = row.get("Стадія", "").strip()
            deadline = row.get("Дедлайн для подання зауважень", "").strip()
            hearings = row.get("Дата та час слухань", "").strip()
            link = row.get("Посилання на справу в Реєстрі", "").strip()
            hearings_link = row.get(
                "Посилання на громадські слухання", ""
            ).strip()

            if not company and not case_num and not desc:
                continue

            # Фільтрація за обраною категорією
            if cat_key != "all" and cat_key not in tp.lower():
                continue

            has_cases = True
            title_parts = [sanitize_text(tp), sanitize_text(company)]
            header = f"🔹 <b>{' '.join(p for p in title_parts if p)}</b>"
            if case_num:
                header += f" (Справа №<code>{sanitize_text(case_num)}</code>)"

            card_lines = [header]
            if desc:
                card_lines.append(f"• <b>Опис:</b> {sanitize_text(desc)}")
            if stage:
                card_lines.append(f"• <b>Стадія:</b> {sanitize_text(stage)}")
            if hearings:
                card_lines.append(
                    f"• <b>Слухання:</b> {sanitize_text(hearings)}"
                )
            if deadline:
                card_lines.append(
                    f"• <b>Дедлайн зауважень:</b> {sanitize_text(deadline)}"
                )

            if is_safe_link(link):
                card_lines.append(
                    f'🌐 <a href="{escape(link, quote=True)}">Переглянути у Реєстрі</a>'
                )
            if is_safe_link(hearings_link):
                card_lines.append(
                    f'🎧 <a href="{escape(hearings_link, quote=True)}">Долучитися / Інфо про слухання</a>'
                )

            text_lines.append("\n".join(card_lines) + "\n")

        if not has_cases:
            await msg.edit_text(
                f"📢 <b>Дайджест: {escape(cat_title)}</b>\n\nНаразі немає активних записів у цій категорії."
            )
            return

        text_lines.append(
            "📌 <i>Для завантаження шаблонів зауважень скористайтеся розділом «📋 Подати скаргу / звернення».</i>"
        )
        final_text = "\n".join(text_lines)

        await send_long_message(msg, final_text, edit_first=True)

    except Exception as e:
        logging.error(f"Помилка дайджесту: {e}")
        await msg.edit_text(
            "⚠️ Виникла тимчасова помилка під час оновлення даних. Спробуйте, будь ласка, через хвилину."
        )


# ℹ️ Контакти ГС «ДТКР»
@dp.message(F.text == "ℹ️ Контакти ГС «ДТКР»")
async def contacts_handler(message: types.Message):
    run_in_background(
        log_user_to_google_form(message.from_user, "ℹ️ Контакти ГС «ДТКР»")
    )

    text = (
        "🌿 <b>Громадська спілка «Досить труїти Кривий Ріг» (ГС ДТКР)</b>\n\n"
        "Ми об'єднуємо містян, експертів та активістів задля екологічної безпеки та сталого розвитку України.\n"
        "Обирайте зручний майданчик та стежте за нашими новинами, анонсами та екологічними моніторингами!"
    )

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🌐 Офіційний сайт", url="https://dtkr.com.ua"
                )
            ],
            [
                InlineKeyboardButton(
                    text="📸 Instagram",
                    url="https://www.instagram.com/stop_poisoning_kryvyi_rih/",
                ),
                InlineKeyboardButton(
                    text="🎵 TikTok",
                    url="https://www.tiktok.com/@stop_poisoning_kr?_t=ZM-90v9ja7KDf6&_r=1",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📘 Facebook",
                    url="https://www.facebook.com/dosytKR/",
                ),
                InlineKeyboardButton(
                    text="✈️ Telegram-канал", url="https://t.me/stoppoisonKR"
                ),
            ],
        ]
    )

    await message.answer(text, reply_markup=keyboard)


# Заглушки для інших кнопок
@dp.message(F.text == "📋 Подати скаргу / звернення")
async def complaints_handler(message: types.Message):
    run_in_background(
        log_user_to_google_form(
            message.from_user, "📋 Подати скаргу / звернення"
        )
    )
    await message.answer(
        "📋 Розділ <b>«Подати скаргу / звернення»</b> наразі наповнюється матеріалами."
    )


@dp.message(F.text == "📞 Довідник інстанцій")
async def directory_handler(message: types.Message):
    run_in_background(
        log_user_to_google_form(message.from_user, "📞 Довідник інстанцій")
    )
    await message.answer(
        "📞 Розділ <b>«Довідник інстанцій»</b> наразі наповнюється контактами."
    )


@dp.message(F.text == "📚 База знань")
async def kb_handler(message: types.Message):
    run_in_background(
        log_user_to_google_form(message.from_user, "📚 База знань")
    )
    await message.answer(
        "📚 Розділ <b>«База знань»</b> наразі наповнюється статтями."
    )


@dp.message(F.text == "🎓 Школа зеленої демократії")
async def school_handler(message: types.Message):
    run_in_background(
        log_user_to_google_form(
            message.from_user, "🎓 Школа зеленої демократії"
        )
    )
    await message.answer(
        "🎓 Розділ <b>«Школа зеленої демократії»</b> готує анонси нових тренінгів."
    )


# Відповідь на будь-який довільний текст поза кнопками меню
@dp.message()
async def fallback_handler(message: types.Message):
    await message.answer(
        "💡 Будь ласка, оберіть потрібний розділ у меню нижче:",
        reply_markup=main_keyboard,
    )


# ==========================================
# 🚀 ЗАПУСК СЕРВЕРУ ТА БОТА
# ==========================================


async def main():
    runner = await start_web_server()
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot)
    finally:
        await bot.session.close()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
