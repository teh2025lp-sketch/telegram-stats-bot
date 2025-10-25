# bot.py
# -*- coding: utf-8 -*-
# Telegram-бот: ежедневная статистика по запускам/остановкам
# Библиотека: python-telegram-bot v21+
import asyncio
import os
import sqlite3
from datetime import datetime, timedelta, time

from dotenv import load_dotenv
import pytz

from telegram import Update, ChatMemberUpdated
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ChatMemberHandler,
    ContextTypes,
    filters,
)

DB_PATH = "users.db"


# =========================
# Инициализация БД
# =========================
def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER UNIQUE,
            username TEXT,
            first_name TEXT,
            start_date TEXT,   -- ISO (с таймзоной в текст)
            left_date TEXT,    -- ISO
            is_active INTEGER  -- 1 активен, 0 ушел/заблокировал
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            event TEXT,       -- 'start' | 'left' | 'resume'
            ts TEXT           -- ISO с таймзоной
        )
        """
    )
    conn.commit()
    conn.close()


def now_iso(tz_str: str) -> str:
    tz = pytz.timezone(tz_str)
    return datetime.now(tz).isoformat()


def upsert_user_start(user_id: int, username: str, first_name: str, tz_str: str):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT user_id, is_active FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    ts = now_iso(tz_str)
    if row is None:
        cur.execute(
            """
            INSERT INTO users (user_id, username, first_name, start_date, left_date, is_active)
            VALUES (?, ?, ?, ?, NULL, 1)
            """,
            (user_id, username, first_name, ts),
        )
        cur.execute(
            "INSERT INTO audit (user_id, event, ts) VALUES (?, 'start', ?)",
            (user_id, ts),
        )
    else:
        # Если пользователь возвращается — отмечаем как активного и пишем audit 'resume'
        cur.execute(
            "UPDATE users SET username = ?, first_name = ?, is_active = 1 WHERE user_id = ?",
            (username, first_name, user_id),
        )
        cur.execute(
            "INSERT INTO audit (user_id, event, ts) VALUES (?, 'resume', ?)",
            (user_id, ts),
        )
    conn.commit()
    conn.close()


def mark_user_left(user_id: int, tz_str: str):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT is_active FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    ts = now_iso(tz_str)
    if row is None:
        # если в БД не было — создадим запись, чтобы аудит не потерять
        cur.execute(
            """
            INSERT INTO users (user_id, username, first_name, start_date, left_date, is_active)
            VALUES (?, NULL, NULL, NULL, ?, 0)
            """,
            (user_id, ts),
        )
    else:
        cur.execute(
            "UPDATE users SET left_date = ?, is_active = 0 WHERE user_id = ?",
            (ts, user_id),
        )
    cur.execute(
        "INSERT INTO audit (user_id, event, ts) VALUES (?, 'left', ?)", (user_id, ts)
    )
    conn.commit()
    conn.close()


def get_yesterday_stats(tz_str: str):
    tz = pytz.timezone(tz_str)
    now = datetime.now(tz)
    # вчера 00:00:00 до сегодня 00:00:00
    start = tz.localize(datetime.combine((now - timedelta(days=1)).date(), time(0, 0)))
    end = tz.localize(datetime.combine(now.date(), time(0, 0)))

    start_iso = start.isoformat()
    end_iso = end.isoformat()

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    # Новые — события 'start' в аудит-логе за вчера
    cur.execute(
        """
        SELECT COUNT(*) FROM audit
        WHERE event = 'start' AND ts >= ? AND ts < ?
        """,
        (start_iso, end_iso),
    )
    new_cnt = cur.fetchone()[0]

    # Ушедшие — события 'left' в аудит-логе за вчера
    cur.execute(
        """
        SELECT COUNT(*) FROM audit
        WHERE event = 'left' AND ts >= ? AND ts < ?
        """,
        (start_iso, end_iso),
    )
    left_cnt = cur.fetchone()[0]

    conn.close()
    return new_cnt, left_cnt, start.date()


def get_totals():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM users")
    total = cur.fetchone()[0]

    cur.execute("SELECT COUNT(*) FROM users WHERE is_active = 1")
    active = cur.fetchone()[0]

    cur.execute("SELECT COUNT(*) FROM users WHERE is_active = 0")
    left = cur.fetchone()[0]
    conn.close()
    return total, active, left


# =========================
# Handlers
# =========================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    tz_str = context.bot_data.get("REPORT_TZ", "Europe/Moscow")
    upsert_user_start(
        user_id=user.id,
        username=user.username or "",
        first_name=user.first_name or "",
        tz_str=tz_str,
    )
    await update.message.reply_text(
        "👋 Привет! Я считаю статистику запусков и остановок. "
        "Можешь в любой момент отправить /stats для сводки, или /stop чтобы остановить."
    )


async def stop_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    tz_str = context.bot_data.get("REPORT_TZ", "Europe/Moscow")
    mark_user_left(user_id=user.id, tz_str=tz_str)
    await update.message.reply_text("🛑 Остановил для тебя уведомления. Буду рад видеть снова с /start.")


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    total, active, left = get_totals()
    label = context.bot_data.get("REPORT_LABEL", "Старт/Стоп")
    await update.message.reply_text(
        f"🧾 Отчёт: {label}\n"
        f"📊 Текущая сводка\n"
        f"👥 Всего: {total}\n"
        f"✅ Активные: {active}\n"
        f"🚪 Ушли: {left}"
    )


async def echo_fallback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Не засоряем — просто подскажем команды
    await update.message.reply_text("Доступные команды: /start, /stop, /stats")


async def my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Отслеживание изменений статуса бота в приватном чате с пользователем.
    Когда пользователь блокирует бота — статус bot'а становится 'kicked'.
    Когда разблокирует и жмёт Start — снова активный.
    """
    tz_str = context.bot_data.get("REPORT_TZ", "Europe/Moscow")
    chat_member_update: ChatMemberUpdated = update.my_chat_member
    if chat_member_update is None:
        return

    # Только приватные чаты интересуют для запуска/остановки
    if chat_member_update.chat.type != "private":
        return

    new_status = chat_member_update.new_chat_member.status
    user_id = chat_member_update.from_user.id

    if new_status in ("kicked", "left"):
        mark_user_left(user_id, tz_str)
    elif new_status in ("member", "administrator"):
        # Иногда будет событие, когда бот снова «доступен» — зафиксируем как возвращение при реальном /start
        pass


# =========================
# Ежедневный отчёт
# =========================
async def send_daily_report(context: ContextTypes.DEFAULT_TYPE):
    admin_ids = context.bot_data["ADMIN_IDS"]
    tz_str = context.bot_data.get("REPORT_TZ", "Europe/Moscow")
    label = context.bot_data.get("REPORT_LABEL", "Старт/Стоп")
    new_cnt, left_cnt, y_date = get_yesterday_stats(tz_str)

    msg = (
        f"🧾 Отчёт: {label}\n"
        "📊 Ежедневная статистика\n"
        f"👤 Новые пользователи: {new_cnt}\n"
        f"🚪 Ушли: {left_cnt}\n"
        f"📅 Дата: {y_date.strftime('%d.%m.%Y')}"
    )
    for admin_id in admin_ids:
        try:
            await context.bot.send_message(chat_id=admin_id, text=msg)
        except Exception as e:
            print(f"Ошибка отправки отчёта админу {admin_id}:", e)


def schedule_daily_job(application):
    tz_str = application.bot_data.get("REPORT_TZ", "Europe/Moscow")
    hour = int(application.bot_data.get("REPORT_HOUR", 9))
    minute = int(application.bot_data.get("REPORT_MINUTE", 0))
    tz = pytz.timezone(tz_str)

    # Планируем ежедневную задачу
    application.job_queue.run_daily(
        send_daily_report,
        time=time(hour=hour, minute=minute, second=0, tzinfo=tz),
        name="daily_report",
    )


def parse_admin_ids(raw: str):
    ids = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.append(int(part))
        except ValueError:
            print(f"⚠️ Пропускаю неверный ADMIN_ID: {part}")
    if not ids:
        raise RuntimeError("ADMIN_ID(ы) не заданы. Укажите хотя бы один ID.")
    return ids


# =========================
# Bootstrap
# =========================
async def main():
    load_dotenv()
    token = os.getenv("BOT_TOKEN")
    admin_raw = os.getenv("ADMIN_ID")  # можно несколько через запятую
    report_tz = os.getenv("REPORT_TZ", "Europe/Moscow")
    report_hour = os.getenv("REPORT_HOUR", "9")
    report_minute = os.getenv("REPORT_MINUTE", "0")
    report_label = os.getenv("REPORT_LABEL", "Старт/Стоп")

    if not token or not admin_raw:
        raise RuntimeError("Укажите BOT_TOKEN и ADMIN_ID в переменных окружения")

    init_db()

    app = (
        ApplicationBuilder()
        .token(token)
        .build()
    )

    # Сохраняем конфигурацию в bot_data
    app.bot_data["ADMIN_IDS"] = parse_admin_ids(admin_raw)
    app.bot_data["REPORT_TZ"] = report_tz
    app.bot_data["REPORT_HOUR"] = report_hour
    app.bot_data["REPORT_MINUTE"] = report_minute
    app.bot_data["REPORT_LABEL"] = report_label

    # Handlers
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("stop", stop_cmd))
    app.add_handler(CommandHandler("stats", stats_cmd))
    app.add_handler(ChatMemberHandler(my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, echo_fallback))

    # Планировщик отчёта
    schedule_daily_job(app)

    print("Bot is running...")
    await app.run_polling(close_loop=False)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        print("Bot stopped")
