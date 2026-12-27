from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS chat_settings (
    chat_id INTEGER PRIMARY KEY,
    chat_title TEXT NOT NULL DEFAULT '',
    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    wc_schedule_type TEXT NOT NULL DEFAULT 'off',
    wc_schedule_hour INTEGER NOT NULL DEFAULT 22,
    wc_schedule_minute INTEGER NOT NULL DEFAULT 0,
    wc_schedule_weekday INTEGER NOT NULL DEFAULT 6,
    points_enabled INTEGER NOT NULL DEFAULT 1,
    quote_archive_enabled INTEGER NOT NULL DEFAULT 0,
    badges_enabled INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS user_daily_stats (
    chat_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    stat_date TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    msg_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, user_id, stat_date)
);

CREATE INDEX IF NOT EXISTS idx_user_daily_stats_chat_date
    ON user_daily_stats (chat_id, stat_date);

CREATE TABLE IF NOT EXISTS chat_daily_words (
    chat_id INTEGER NOT NULL,
    stat_date TEXT NOT NULL,
    word TEXT NOT NULL,
    freq INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, stat_date, word)
);

CREATE INDEX IF NOT EXISTS idx_chat_daily_words_chat_date
    ON chat_daily_words (chat_id, stat_date);

CREATE TABLE IF NOT EXISTS chat_hourly_stats (
    chat_id INTEGER NOT NULL,
    stat_hour TEXT NOT NULL,
    msg_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, stat_hour)
);

CREATE INDEX IF NOT EXISTS idx_chat_hourly_stats_chat_hour
    ON chat_hourly_stats (chat_id, stat_hour);

CREATE TABLE IF NOT EXISTS user_hourly_stats (
    chat_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    stat_hour TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    msg_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, user_id, stat_hour)
);

CREATE INDEX IF NOT EXISTS idx_user_hourly_stats_chat_hour
    ON user_hourly_stats (chat_id, stat_hour);

CREATE TABLE IF NOT EXISTS chat_hourly_words (
    chat_id INTEGER NOT NULL,
    stat_hour TEXT NOT NULL,
    word TEXT NOT NULL,
    freq INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, stat_hour, word)
);

CREATE INDEX IF NOT EXISTS idx_chat_hourly_words_chat_hour
    ON chat_hourly_words (chat_id, stat_hour);

CREATE TABLE IF NOT EXISTS chat_stopwords (
    chat_id INTEGER NOT NULL,
    word TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (chat_id, word)
);

CREATE TABLE IF NOT EXISTS lotteries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    creator_id INTEGER NOT NULL,
    message_id INTEGER,
    prize_title TEXT NOT NULL,
    prize_desc TEXT NOT NULL DEFAULT '',
    winner_count INTEGER NOT NULL DEFAULT 1,
    draw_mode TEXT NOT NULL DEFAULT 'manual',
    draw_at TEXT,
    target_count INTEGER,
    req_in_chat INTEGER NOT NULL DEFAULT 1,
    req_channel_id TEXT,
    req_min_msgs INTEGER NOT NULL DEFAULT 0,
    req_min_days INTEGER NOT NULL DEFAULT 7,
    roster_only INTEGER NOT NULL DEFAULT 0,
    seed_hash TEXT,
    seed_secret TEXT,
    join_keyword TEXT,
    req_min_points INTEGER NOT NULL DEFAULT 0,
    cost_points INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    drawn_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_lotteries_status_draw_at
    ON lotteries (status, draw_at);

CREATE INDEX IF NOT EXISTS idx_lotteries_chat_status
    ON lotteries (chat_id, status);

CREATE TABLE IF NOT EXISTS lottery_participants (
    lottery_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    joined_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (lottery_id, user_id),
    FOREIGN KEY (lottery_id) REFERENCES lotteries(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS lottery_winners (
    lottery_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    notified INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (lottery_id, user_id),
    FOREIGN KEY (lottery_id) REFERENCES lotteries(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS acg_subscriptions (
    chat_id INTEGER PRIMARY KEY,
    cat_anime INTEGER NOT NULL DEFAULT 1,
    cat_manga INTEGER NOT NULL DEFAULT 1,
    cat_game INTEGER NOT NULL DEFAULT 1,
    schedule_type TEXT NOT NULL DEFAULT 'off',
    hour INTEGER NOT NULL DEFAULT 12,
    minute INTEGER NOT NULL DEFAULT 0,
    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS user_points (
    chat_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    points INTEGER NOT NULL DEFAULT 0,
    total_earned INTEGER NOT NULL DEFAULT 0,
    checkin_streak INTEGER NOT NULL DEFAULT 0,
    last_checkin_date TEXT,
    daily_msg_points_date TEXT,
    daily_msg_points INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (chat_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_user_points_chat_pts
    ON user_points (chat_id, points DESC, user_id ASC);

CREATE TABLE IF NOT EXISTS archived_quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    author_id INTEGER NOT NULL,
    author_name TEXT NOT NULL DEFAULT '',
    creator_id INTEGER NOT NULL,
    quote_text TEXT NOT NULL,
    reply_author TEXT NOT NULL DEFAULT '',
    reply_text TEXT NOT NULL DEFAULT '',
    sticker_file_id TEXT,
    score INTEGER NOT NULL DEFAULT 0,
    up_count INTEGER NOT NULL DEFAULT 0,
    down_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_archived_quotes_chat_score
    ON archived_quotes (chat_id, score DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_archived_quotes_chat_author
    ON archived_quotes (chat_id, author_id);

CREATE TABLE IF NOT EXISTS quote_votes (
    quote_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    vote INTEGER NOT NULL,
    PRIMARY KEY (quote_id, user_id),
    FOREIGN KEY (quote_id) REFERENCES archived_quotes(id) ON DELETE CASCADE
);
"""


class Database:
    """轻量级异步 SQLite WAL 封装，面向低内存 VPS 优化。"""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database 尚未连接，请先调用 await db.connect()。")
        return self._conn

    @property
    def write_lock(self) -> asyncio.Lock:
        return self._write_lock

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        async with self.write_lock:
            try:
                await self.conn.execute("BEGIN IMMEDIATE")
                yield
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise

    async def connect(self) -> None:
        if self._conn is not None:
            return
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self.db_path))
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")
        await self._conn.execute("PRAGMA busy_timeout=5000;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._conn.execute("PRAGMA cache_size=-4000;")
        await self._conn.execute("PRAGMA temp_store=MEMORY;")
        await self._conn.executescript(SCHEMA_SQL)
        await self._ensure_migrations()
        await self._conn.commit()

    async def _ensure_migrations(self) -> None:
        """向后兼容旧库：幂等补齐新增列与索引，避免线上已有 SQLite 升级报错。"""
        async with self.conn.execute("PRAGMA table_info(lotteries);") as cur:
            lot_cols = {str(r["name"]) for r in await cur.fetchall()}
        lottery_migrations = [
            ("roster_only", "ALTER TABLE lotteries ADD COLUMN roster_only INTEGER NOT NULL DEFAULT 0;"),
            ("seed_hash", "ALTER TABLE lotteries ADD COLUMN seed_hash TEXT;"),
            ("seed_secret", "ALTER TABLE lotteries ADD COLUMN seed_secret TEXT;"),
            ("join_keyword", "ALTER TABLE lotteries ADD COLUMN join_keyword TEXT;"),
            ("req_min_points", "ALTER TABLE lotteries ADD COLUMN req_min_points INTEGER NOT NULL DEFAULT 0;"),
            ("cost_points", "ALTER TABLE lotteries ADD COLUMN cost_points INTEGER NOT NULL DEFAULT 0;"),
        ]
        for col, ddl in lottery_migrations:
            if col not in lot_cols:
                await self.conn.execute(ddl)

        async with self.conn.execute("PRAGMA table_info(chat_settings);") as cur:
            cs_cols = {str(r["name"]) for r in await cur.fetchall()}
        chat_migrations = [
            ("chat_title", "ALTER TABLE chat_settings ADD COLUMN chat_title TEXT NOT NULL DEFAULT '';"),
            ("points_enabled", "ALTER TABLE chat_settings ADD COLUMN points_enabled INTEGER NOT NULL DEFAULT 1;"),
            ("quote_archive_enabled", "ALTER TABLE chat_settings ADD COLUMN quote_archive_enabled INTEGER NOT NULL DEFAULT 0;"),
            ("badges_enabled", "ALTER TABLE chat_settings ADD COLUMN badges_enabled INTEGER NOT NULL DEFAULT 1;"),
        ]
        for col, ddl in chat_migrations:
            if col not in cs_cols:
                await self.conn.execute(ddl)

        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_lotteries_chat_keyword "
            "ON lotteries (chat_id, status, join_keyword);"
        )

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def get_journal_mode(self) -> str:
        async with self.conn.execute("PRAGMA journal_mode;") as cursor:
            row = await cursor.fetchone()
            return str(row[0]).lower() if row else ""
