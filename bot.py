"""OTC Rank Bot — система уровней и геймификации для OTC-чата.

Начисление XP:
  +1  за каждое сообщение в чат
  +3  за использование /up в OTC-чате (засчитывается автоматически)
  +5  за первое сообщение дня
  +10 за ежедневный стрик 7 дней подряд
  +20 за ежедневный стрик 30 дней подряд
  +5  за команду /daily (раз в 24 часа)
  +50 бонус при повышении уровня

Уровни: Новичок → Торговец → Дилер → Брокер → Инвестор → Кит → Легенда OTC
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import os
from typing import Optional

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatType, ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import Message
from dotenv import load_dotenv

from database import Database, LEVELS, get_level_info


# ---------- конфиг ----------

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
DB_PATH = os.getenv("DB_PATH", "rank.db").strip() or "rank.db"
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
ADMIN_IDS: set[int] = set()

for part in (os.getenv("ADMIN_IDS") or "").split(","):
    part = part.strip()
    if part.isdigit():
        ADMIN_IDS.add(int(part))


# ---------- инициализация ----------

logging.basicConfig(
    level=LOG_LEVEL,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
log = logging.getLogger("otc-rank-bot")

if not BOT_TOKEN:
    raise SystemExit("BOT_TOKEN не задан. Скопируй .env.example в .env и добавь токен.")

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()
db = Database(DB_PATH)

GROUP_TYPES = {ChatType.GROUP, ChatType.SUPERGROUP}

# XP за действия
XP_MESSAGE   = 1
XP_UP        = 3
XP_FIRST_DAY = 5
XP_DAILY     = 5
XP_STREAK_7  = 10
XP_STREAK_30 = 20
XP_LEVELUP   = 50


# ---------- утилиты ----------

def _today() -> str:
    return datetime.date.today().isoformat()


def _format_cooldown(seconds: int) -> str:
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    parts = []
    if h:
        parts.append(f"{h} ч.")
    if m:
        parts.append(f"{m} мин.")
    if s and not h:
        parts.append(f"{s} сек.")
    return " ".join(parts) or "меньше минуты"


def _progress_bar(xp: int, from_xp: int, to_xp: Optional[int], length: int = 10) -> str:
    if to_xp is None:
        return "▓" * length + "  MAX"
    total = to_xp - from_xp
    done = xp - from_xp
    filled = int(length * done / total) if total > 0 else length
    filled = max(0, min(filled, length))
    bar = "▓" * filled + "░" * (length - filled)
    return f"{bar}  {done}/{total}"


def _is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


async def _notify_levelup(chat_id: int, user_id: int, level_num: int, name: str, icon: str) -> None:
    """Публикует поздравление в чат и пытается написать в личку."""
    text_chat = (
        f"🎉 <b>{icon} Новый уровень!</b>\n\n"
        f'<a href="tg://user?id={user_id}">Участник</a> достиг уровня '
        f"<b>{icon} {name}</b> (уровень {level_num})!\n\n"
        f"Продолжай в том же духе! 🚀"
    )
    try:
        await bot.send_message(chat_id, text_chat)
    except TelegramBadRequest:
        pass

    text_private = (
        f"🎊 Поздравляем!\n\n"
        f"Ты достиг нового уровня: <b>{icon} {name}</b> (уровень {level_num})!\n\n"
    )
    if level_num == 2:
        text_private += "Плюшка: скидка <b>10%</b> на /up в OTC-чате 🪙"
    elif level_num == 3:
        text_private += "Плюшка: доступна команда <b>/mystats</b> + значок 💼 в объявлениях"
    elif level_num == 4:
        text_private += "Плюшка: скидка <b>20%</b> на /up + значок 📈"
    elif level_num == 5:
        text_private += "Плюшка: <b>1 бесплатный /up</b> в день + значок 💎"
    elif level_num == 6:
        text_private += "Плюшка: <b>3 бесплатных /up</b> в день + значок 🐋"
    elif level_num == 7:
        text_private += "Плюшка: <b>безлимитные /up</b> + значок 👑 + место в постоянном топе!"

    try:
        await bot.send_message(user_id, text_private)
    except TelegramBadRequest:
        pass  # пользователь не запускал бота в личке — не страшно


async def _award_xp(
    message: Message,
    amount: int,
    *,
    add_message: bool = False,
    add_up: bool = False,
) -> None:
    """Начисляет XP и обрабатывает повышение уровня."""
    user = message.from_user
    if user is None:
        return
    chat_id = message.chat.id

    user_stats, leveled_up = await db.add_xp(
        chat_id, user.id, amount,
        add_message=add_message,
        add_up=add_up,
    )
    if user_stats is None:
        return

    if leveled_up:
        num, name, icon, _, _ = user_stats.level_info
        await _notify_levelup(chat_id, user.id, num, name, icon)


# ---------- команды ----------

@dp.message(CommandStart())
async def on_start(message: Message) -> None:
    if message.chat.type == ChatType.PRIVATE:
        await message.answer(
            "Привет! Я Rank-бот для OTC-чата.\n\n"
            "Добавь меня в чат — и участники будут получать XP за каждое сообщение, "
            "расти в уровнях и участвовать в розыгрышах.\n\n"
            "Команды: /rank, /top, /daily, /help"
        )
    else:
        await message.reply(
            "Я Rank-бот! Пиши в чат — зарабатывай XP и расти в уровнях. "
            "Попробуй /rank или /daily."
        )


@dp.message(Command("help"))
async def on_help(message: Message) -> None:
    text = (
        "<b>Команды участника</b>\n"
        "• /rank — мой уровень и прогресс\n"
        "• /top — топ-10 активных участников чата\n"
        "• /daily — ежедневный бонус +5 XP (раз в 24 часа)\n"
        "• /levels — таблица всех уровней и плюшек\n\n"
        "<b>Как зарабатывать XP</b>\n"
        f"• Сообщение в чат — <b>+{XP_MESSAGE} XP</b>\n"
        f"• Первое сообщение дня — <b>+{XP_FIRST_DAY} XP</b> доп.\n"
        f"• Стрик 7 дней подряд — <b>+{XP_STREAK_7} XP</b>\n"
        f"• Стрик 30 дней подряд — <b>+{XP_STREAK_30} XP</b>\n"
        f"• Команда /up — <b>+{XP_UP} XP</b>\n"
        f"• /daily бонус — <b>+{XP_DAILY} XP</b>\n"
        f"• Повышение уровня — <b>+{XP_LEVELUP} XP</b> бонус\n\n"
        "<b>Уровней 7</b> — от 🌱 Новичка до 👑 Легенды OTC.\n"
        "Смотри /levels для подробностей."
    )
    await message.reply(text)


@dp.message(Command("levels"))
async def on_levels(message: Message) -> None:
    lines = ["<b>Уровни OTC Rank</b>\n"]
    perks = {
        1: "—",
        2: "скидка 10% на /up",
        3: "/mystats + значок 💼 в объявлениях",
        4: "скидка 20% на /up + значок 📈",
        5: "1 бесплатный /up в день + значок 💎",
        6: "3 бесплатных /up в день + значок 🐋",
        7: "безлимит /up + 👑 в топе чата",
    }
    for num, name, icon, xp_req, *_ in LEVELS:
        lines.append(
            f"{icon} <b>Уровень {num} — {name}</b>\n"
            f"   XP: от {xp_req}  |  {perks.get(num, '—')}"
        )
    await message.reply("\n".join(lines))


@dp.message(Command("rank"))
async def on_rank(message: Message) -> None:
    if message.from_user is None:
        return

    user = message.from_user
    chat_id = message.chat.id if message.chat.type in GROUP_TYPES else None

    # /rank в личке — показываем без чата
    if chat_id is None:
        await message.reply("Команда работает в группах.")
        return

    stats = await db.get_user(chat_id, user.id)
    if stats is None:
        await message.reply(
            "Ты ещё не участвовал в чате. Напиши любое сообщение — и получишь первый XP!"
        )
        return

    num, name, icon, threshold, next_threshold = stats.level_info
    bar = _progress_bar(stats.xp, threshold, next_threshold)
    to_next = f"{next_threshold - stats.xp} XP до следующего уровня" if next_threshold else "Максимальный уровень!"

    text = (
        f"{icon} <b>{name}</b> (уровень {num})\n\n"
        f"XP: <b>{stats.xp}</b>\n"
        f"{bar}\n"
        f"{to_next}\n\n"
        f"🔥 Стрик: <b>{stats.streak} дн.</b>\n"
        f"💬 Сообщений: <b>{stats.total_messages}</b>\n"
        f"⬆️ Поднятий /up: <b>{stats.total_ups}</b>"
    )
    await message.reply(text)


@dp.message(Command("top"))
async def on_top(message: Message) -> None:
    if message.chat.type not in GROUP_TYPES:
        await message.reply("Команда работает только в группах.")
        return

    users = await db.top_users(message.chat.id, limit=10)
    if not users:
        await message.reply("В чате пока нет участников с XP.")
        return

    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    lines = ["<b>🏆 Топ участников чата</b>\n"]
    for i, u in enumerate(users, 1):
        _, _, icon, _, _ = u.level_info
        medal = medals.get(i, f"{i}.")
        lines.append(f"{medal} {icon} {u.display_name} — <b>{u.xp} XP</b>")

    await message.reply("\n".join(lines))


@dp.message(Command("daily"))
async def on_daily(message: Message) -> None:
    if message.from_user is None:
        return
    if message.chat.type not in GROUP_TYPES:
        await message.reply("Команда работает только в группах.")
        return

    user = message.from_user
    chat_id = message.chat.id

    await db.ensure_user(chat_id, user.id, user.username, user.full_name)
    ok, wait = await db.claim_daily(chat_id, user.id)

    if not ok:
        await message.reply(
            f"Ты уже получил дневной бонус. Следующий через {_format_cooldown(wait)}."
        )
        return

    stats, leveled_up = await db.add_xp(chat_id, user.id, XP_DAILY)
    num, name, icon, _, _ = stats.level_info

    text = (
        f"✅ Дневной бонус получен! <b>+{XP_DAILY} XP</b>\n\n"
        f"Твой уровень: {icon} <b>{name}</b>\n"
        f"Всего XP: <b>{stats.xp}</b>\n"
        f"🔥 Стрик: <b>{stats.streak} дн.</b>"
    )
    await message.reply(text)

    if leveled_up:
        await _notify_levelup(chat_id, user.id, num, name, icon)


# ---------- админ-команды ----------

@dp.message(Command("givexp"))
async def on_givexp(message: Message) -> None:
    if message.from_user is None or not _is_admin(message.from_user.id):
        return
    if message.chat.type not in GROUP_TYPES:
        return

    # формат: /givexp @username 50  или reply + /givexp 50
    target_user = None
    amount = 0

    args = (message.text or "").split()[1:]  # убираем "/givexp"

    if message.reply_to_message and message.reply_to_message.from_user:
        target_user = message.reply_to_message.from_user
        if args:
            try:
                amount = int(args[0])
            except ValueError:
                pass
    elif len(args) == 2:
        # /givexp @user 50 — ищем пользователя в чате
        try:
            amount = int(args[1])
        except ValueError:
            pass

    if target_user is None or amount <= 0:
        await message.reply(
            "Использование:\n"
            "• Реплай на сообщение + /givexp 50\n"
            "Количество XP должно быть > 0."
        )
        return

    await db.ensure_user(
        message.chat.id, target_user.id,
        target_user.username, target_user.full_name,
    )
    stats, leveled_up = await db.add_xp(message.chat.id, target_user.id, amount)
    num, name, icon, _, _ = stats.level_info

    await message.reply(
        f"✅ Выдано <b>+{amount} XP</b> для {stats.display_name}\n"
        f"Теперь: {icon} {name}, <b>{stats.xp} XP</b>"
    )
    if leveled_up:
        await _notify_levelup(message.chat.id, target_user.id, num, name, icon)


@dp.message(Command("setrank"))
async def on_setrank(message: Message) -> None:
    if message.from_user is None or not _is_admin(message.from_user.id):
        return
    if message.chat.type not in GROUP_TYPES:
        return

    args = (message.text or "").split()[1:]
    target_user = None
    level = 0

    if message.reply_to_message and message.reply_to_message.from_user:
        target_user = message.reply_to_message.from_user
        if args:
            try:
                level = int(args[0])
            except ValueError:
                pass

    if target_user is None or not (1 <= level <= 7):
        await message.reply(
            "Использование: реплай на сообщение + /setrank 3\n"
            "Уровень от 1 до 7."
        )
        return

    await db.ensure_user(
        message.chat.id, target_user.id,
        target_user.username, target_user.full_name,
    )
    stats = await db.set_level(message.chat.id, target_user.id, level)
    _, name, icon, _, _ = stats.level_info

    await message.reply(
        f"✅ Уровень {stats.display_name} установлен: {icon} <b>{name}</b> (уровень {level})"
    )


@dp.message(Command("raffle"))
async def on_raffle(message: Message) -> None:
    if message.from_user is None or not _is_admin(message.from_user.id):
        return
    if message.chat.type not in GROUP_TYPES:
        return

    args = (message.text or "").split()[1:]

    # /raffle enter — пользователи вводятся сами, /raffle draw — выбрать победителя
    if not args:
        await message.reply(
            "<b>Команды розыгрыша</b>\n"
            "/raffle open — открыть приём заявок\n"
            "/raffle draw — выбрать победителя и объявить\n"
            "/raffle info — сколько участников"
        )
        return

    sub = args[0].lower()

    if sub == "open":
        participants, tickets = await db.raffle_count(message.chat.id)
        await message.reply(
            "🎰 <b>Розыгрыш открыт!</b>\n\n"
            "Каждые 100 XP = 1 билет. Чем больше XP — тем выше шанс.\n\n"
            "Участвовать: /raffleenter\n"
            f"Текущих участников: <b>{participants}</b>"
        )

    elif sub == "info":
        participants, tickets = await db.raffle_count(message.chat.id)
        await message.reply(
            f"🎰 Розыгрыш: <b>{participants}</b> участников, <b>{tickets}</b> билетов."
        )

    elif sub == "draw":
        winner = await db.raffle_pick_winner(message.chat.id)
        if winner is None:
            await message.reply("Нет участников розыгрыша.")
            return
        name = f"@{winner['username']}" if winner.get("username") else winner.get("full_name", "Участник")
        await message.reply(
            f"🎉 <b>Победитель розыгрыша:</b>\n\n"
            f"🏆 <a href=\"tg://user?id={winner['user_id']}\">{name}</a> "
            f"(билетов было: {winner['tickets']})\n\n"
            "Поздравляем! 🥳"
        )


@dp.message(Command("raffleenter"))
async def on_raffleenter(message: Message) -> None:
    if message.from_user is None:
        return
    if message.chat.type not in GROUP_TYPES:
        return

    user = message.from_user
    chat_id = message.chat.id

    stats = await db.get_user(chat_id, user.id)
    if stats is None or stats.xp == 0:
        await message.reply("Нужно иметь хотя бы немного XP для участия. Пиши в чат!")
        return

    tickets = max(1, stats.xp // 100)
    await db.raffle_add(chat_id, user.id, user.username, user.full_name, tickets)
    await message.reply(
        f"✅ Ты в розыгрыше!\n"
        f"Твоих билетов: <b>{tickets}</b> (XP: {stats.xp})"
    )


# ---------- трекинг XP за сообщения ----------

@dp.message(F.chat.type.in_(GROUP_TYPES))
async def track_message(message: Message) -> None:
    user = message.from_user
    if user is None or user.is_bot:
        return
    if message.text and message.text.startswith("/"):
        return

    chat_id = message.chat.id
    today = _today()

    await db.ensure_user(chat_id, user.id, user.username, user.full_name)

    # Стрик и бонус за первое сообщение дня
    streak = await db.update_streak_and_daily(chat_id, user.id, today)

    stats = await db.get_user(chat_id, user.id)
    first_today = stats and stats.last_active_day != today

    xp = XP_MESSAGE
    if first_today:
        xp += XP_FIRST_DAY
    if streak == 7:
        xp += XP_STREAK_7
    elif streak == 30:
        xp += XP_STREAK_30

    stats, leveled_up = await db.add_xp(
        chat_id, user.id, xp, add_message=True
    )
    if stats and leveled_up:
        num, name, icon, _, _ = stats.level_info
        await _notify_levelup(chat_id, user.id, num, name, icon)


# ---------- запуск ----------

async def main() -> None:
    await db.init()
    me = await bot.get_me()
    log.info("Стартую как @%s (id=%s)", me.username, me.id)
    if ADMIN_IDS:
        log.info("Администраторы: %s", sorted(ADMIN_IDS))
    else:
        log.warning("ADMIN_IDS пуст — команды /givexp, /setrank, /raffle недоступны!")

    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        log.info("Остановлен.")
