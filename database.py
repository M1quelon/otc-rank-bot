"""База данных для OTC Rank Bot.

Таблицы:
  users         — XP, уровень, стрик, последняя активность каждого пользователя
  raffle_entries — участники текущего розыгрыша
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

import aiosqlite


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    chat_id         INTEGER NOT NULL,
    user_id         INTEGER NOT NULL,
    username        TEXT,
    full_name       TEXT,
    xp              INTEGER NOT NULL DEFAULT 0,
    level           INTEGER NOT NULL DEFAULT 1,
    streak          INTEGER NOT NULL DEFAULT 0,
    last_active_day TEXT,           -- дата последней активности YYYY-MM-DD
    last_daily      INTEGER NOT NULL DEFAULT 0,  -- unix timestamp последнего /daily
    total_messages  INTEGER NOT NULL DEFAULT 0,
    total_ups       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, user_id)
);

CREATE TABLE IF NOT EXISTS raffle_entries (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id     INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    username    TEXT,
    full_name   TEXT,
    tickets     INTEGER NOT NULL DEFAULT 1,
    entered_at  INTEGER NOT NULL
);
"""


# ---------- уровни ----------

LEVELS = [
    (1,  "Новичок",     "🌱",  0),
    (2,  "Торговец",    "🪙",  100),
    (3,  "Дилер",       "💼",  300),
    (4,  "Брокер",      "📈",  600),
    (5,  "Инвестор",    "💎",  1000),
    (6,  "Кит",         "🐋",  2000),
    (7,  "Легенда OTC", "👑",  5000),
]


def get_level_info(xp: int) -> tuple[int, str, str, int, int]:
    """Возвращает (номер, название, иконка, текущий порог, следующий порог)."""
    current = LEVELS[0]
    for lvl in LEVELS:
        if xp >= lvl[3]:
            current = lvl
        else:
            break
    num, name, icon, threshold = current
    # следующий порог
    next_threshold = None
    for lvl in LEVELS:
        if lvl[3] > threshold:
            next_threshold = lvl[3]
            break
    return num, name, icon, threshold, next_threshold  # type: ignore[return-value]


def xp_for_level(level_num: int) -> int:
    for lvl in LEVELS:
        if lvl[0] == level_num:
            return lvl[3]
    return LEVELS[-1][3]


# ---------- датакласс ----------

@dataclass
class UserStats:
    chat_id: int
    user_id: int
    username: Optional[str]
    full_name: Optional[str]
    xp: int
    level: int
    streak: int
    last_active_day: Optional[str]
    last_daily: int
    total_messages: int
    total_ups: int

    @property
    def display_name(self) -> str:
        if self.username:
            return f"@{self.username}"
        return self.full_name or "Пользователь"

    @property
    def level_info(self):
        return get_level_info(self.xp)


# ---------- база ----------

class Database:
    def __init__(self, path: str) -> None:
        self.path = path

    async def init(self) -> None:
        async with aiosqlite.connect(self.path) as db:
            await db.executescript(SCHEMA)
            await db.commit()

    # ---- пользователи ----

    async def get_user(self, chat_id: int, user_id: int) -> Optional[UserStats]:
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM users WHERE chat_id=? AND user_id=?",
                (chat_id, user_id),
            ) as cur:
                row = await cur.fetchone()
        if row is None:
            return None
        return _row_to_user(row)

    async def ensure_user(
        self,
        chat_id: int,
        user_id: int,
        username: Optional[str],
        full_name: Optional[str],
    ) -> UserStats:
        async with aiosqlite.connect(self.path) as db:
            await db.execute(
                """
                INSERT INTO users (chat_id, user_id, username, full_name)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id, user_id) DO UPDATE SET
                    username  = excluded.username,
                    full_name = excluded.full_name
                """,
                (chat_id, user_id, username, full_name),
            )
            await db.commit()
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM users WHERE chat_id=? AND user_id=?",
                (chat_id, user_id),
            ) as cur:
                row = await cur.fetchone()
        return _row_to_user(row)

    async def add_xp(
        self,
        chat_id: int,
        user_id: int,
        amount: int,
        *,
        add_message: bool = False,
        add_up: bool = False,
    ) -> tuple[UserStats, bool]:
        """Добавляет XP, обновляет уровень.

        Возвращает (обновлённый_пользователь, leveled_up).
        """
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM users WHERE chat_id=? AND user_id=?",
                (chat_id, user_id),
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return None, False  # type: ignore[return-value]

            old_level = row["level"]
            new_xp = row["xp"] + amount
            new_level, _, _, _, _ = get_level_info(new_xp)
            leveled_up = new_level > old_level

            await db.execute(
                """
                UPDATE users SET
                    xp             = ?,
                    level          = ?,
                    total_messages = total_messages + ?,
                    total_ups      = total_ups + ?
                WHERE chat_id=? AND user_id=?
                """,
                (
                    new_xp,
                    new_level,
                    1 if add_message else 0,
                    1 if add_up else 0,
                    chat_id,
                    user_id,
                ),
            )
            await db.commit()

            async with db.execute(
                "SELECT * FROM users WHERE chat_id=? AND user_id=?",
                (chat_id, user_id),
            ) as cur:
                updated = await cur.fetchone()

        return _row_to_user(updated), leveled_up

    async def set_xp(self, chat_id: int, user_id: int, xp: int) -> UserStats:
        new_level, _, _, _, _ = get_level_info(xp)
        async with aiosqlite.connect(self.path) as db:
            await db.execute(
                "UPDATE users SET xp=?, level=? WHERE chat_id=? AND user_id=?",
                (xp, new_level, chat_id, user_id),
            )
            await db.commit()
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM users WHERE chat_id=? AND user_id=?",
                (chat_id, user_id),
            ) as cur:
                row = await cur.fetchone()
        return _row_to_user(row)

    async def set_level(self, chat_id: int, user_id: int, level: int) -> UserStats:
        xp = xp_for_level(level)
        return await self.set_xp(chat_id, user_id, xp)

    async def update_streak_and_daily(
        self,
        chat_id: int,
        user_id: int,
        today: str,
    ) -> int:
        """Обновляет стрик для трекинга ежедневной активности.

        Возвращает новое значение стрика.
        """
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT streak, last_active_day FROM users WHERE chat_id=? AND user_id=?",
                (chat_id, user_id),
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return 0

            last = row["last_active_day"]
            streak = row["streak"]

            if last == today:
                return streak
            elif _is_yesterday(last, today):
                streak += 1
            else:
                streak = 1

            await db.execute(
                "UPDATE users SET streak=?, last_active_day=? WHERE chat_id=? AND user_id=?",
                (streak, today, chat_id, user_id),
            )
            await db.commit()
        return streak

    async def claim_daily(self, chat_id: int, user_id: int) -> tuple[bool, int]:
        """Попытка получить ежедневный бонус.

        Возвращает (успех, секунд_до_следующего).
        """
        now = int(time.time())
        cooldown = 86400  # 24 часа
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT last_daily FROM users WHERE chat_id=? AND user_id=?",
                (chat_id, user_id),
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return False, 0
            elapsed = now - row["last_daily"]
            if elapsed < cooldown:
                return False, cooldown - elapsed
            await db.execute(
                "UPDATE users SET last_daily=? WHERE chat_id=? AND user_id=?",
                (now, chat_id, user_id),
            )
            await db.commit()
        return True, 0

    async def top_users(self, chat_id: int, limit: int = 10) -> list[UserStats]:
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM users WHERE chat_id=? ORDER BY xp DESC LIMIT ?",
                (chat_id, limit),
            ) as cur:
                rows = await cur.fetchall()
        return [_row_to_user(r) for r in rows]

    # ---- розыгрыш ----

    async def raffle_add(
        self,
        chat_id: int,
        user_id: int,
        username: Optional[str],
        full_name: Optional[str],
        tickets: int,
    ) -> None:
        async with aiosqlite.connect(self.path) as db:
            # удаляем старую запись этого пользователя если есть
            await db.execute(
                "DELETE FROM raffle_entries WHERE chat_id=? AND user_id=?",
                (chat_id, user_id),
            )
            await db.execute(
                """
                INSERT INTO raffle_entries (chat_id, user_id, username, full_name, tickets, entered_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (chat_id, user_id, username, full_name, tickets, int(time.time())),
            )
            await db.commit()

    async def raffle_count(self, chat_id: int) -> tuple[int, int]:
        """Возвращает (кол-во участников, суммарное кол-во билетов)."""
        async with aiosqlite.connect(self.path) as db:
            async with db.execute(
                "SELECT COUNT(*), SUM(tickets) FROM raffle_entries WHERE chat_id=?",
                (chat_id,),
            ) as cur:
                row = await cur.fetchone()
        participants = row[0] or 0
        total_tickets = row[1] or 0
        return participants, total_tickets

    async def raffle_pick_winner(self, chat_id: int) -> Optional[dict]:
        """Выбирает победителя взвешенно (по кол-ву билетов) и очищает пул."""
        import random
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM raffle_entries WHERE chat_id=?",
                (chat_id,),
            ) as cur:
                entries = await cur.fetchall()
            if not entries:
                return None
            pool = []
            for e in entries:
                pool.extend([dict(e)] * e["tickets"])
            winner = random.choice(pool)
            await db.execute(
                "DELETE FROM raffle_entries WHERE chat_id=?",
                (chat_id,),
            )
            await db.commit()
        return winner


# ---------- внутренние помощники ----------

def _row_to_user(row) -> UserStats:
    return UserStats(
        chat_id=row["chat_id"],
        user_id=row["user_id"],
        username=row["username"],
        full_name=row["full_name"],
        xp=row["xp"],
        level=row["level"],
        streak=row["streak"],
        last_active_day=row["last_active_day"],
        last_daily=row["last_daily"],
        total_messages=row["total_messages"],
        total_ups=row["total_ups"],
    )


def _is_yesterday(last: Optional[str], today: str) -> bool:
    if not last:
        return False
    import datetime
    try:
        d_last = datetime.date.fromisoformat(last)
        d_today = datetime.date.fromisoformat(today)
        return (d_today - d_last).days == 1
    except ValueError:
        return False
