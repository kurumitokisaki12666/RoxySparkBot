from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from .database import Database

CHECKIN_BASE_POINTS = 10
CHECKIN_STREAK_STEP = 2
CHECKIN_MAX_STREAK_BONUS = 20
DAILY_MSG_POINTS_CAP = 20


@dataclass(frozen=True)
class UserPointsRecord:
    chat_id: int
    user_id: int
    display_name: str
    username: str
    points: int
    total_earned: int
    checkin_streak: int
    last_checkin_date: str | None
    daily_msg_points_date: str | None
    daily_msg_points: int


@dataclass(frozen=True)
class CheckinResult:
    ok: bool
    already_checked_in: bool
    earned: int
    streak: int
    balance: int
    bonus: int


class PointsRepo:
    """群签到、积分与连续打卡数据访问层（按群隔离，轻量化无商城冗余）。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def get_user_points(self, chat_id: int, user_id: int) -> UserPointsRecord | None:
        async with self.db.conn.execute(
            """
            SELECT chat_id, user_id, display_name, username, points, total_earned,
                   checkin_streak, last_checkin_date, daily_msg_points_date, daily_msg_points
            FROM user_points
            WHERE chat_id = ? AND user_id = ?
            """,
            (chat_id, user_id),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return None
        return UserPointsRecord(
            chat_id=int(row["chat_id"]),
            user_id=int(row["user_id"]),
            display_name=str(row["display_name"] or f"User {row['user_id']}"),
            username=str(row["username"] or ""),
            points=int(row["points"] or 0),
            total_earned=int(row["total_earned"] or 0),
            checkin_streak=int(row["checkin_streak"] or 0),
            last_checkin_date=str(row["last_checkin_date"]) if row["last_checkin_date"] else None,
            daily_msg_points_date=(
                str(row["daily_msg_points_date"]) if row["daily_msg_points_date"] else None
            ),
            daily_msg_points=int(row["daily_msg_points"] or 0),
        )

    async def checkin(
        self,
        *,
        chat_id: int,
        user_id: int,
        display_name: str,
        username: str,
        today_str: str,
    ) -> CheckinResult:
        """每日签到：基础 +10 分，连续签到每日额外 +2 分（上限 +20 分）。"""
        today_date = date.fromisoformat(today_str)
        yesterday_str = (today_date - timedelta(days=1)).isoformat()

        async with self.db.transaction():
            async with self.db.conn.execute(
                """
                SELECT points, total_earned, checkin_streak, last_checkin_date
                FROM user_points
                WHERE chat_id = ? AND user_id = ?
                """,
                (chat_id, user_id),
            ) as cur:
                row = await cur.fetchone()

            if row and row["last_checkin_date"] == today_str:
                return CheckinResult(
                    ok=False,
                    already_checked_in=True,
                    earned=0,
                    streak=int(row["checkin_streak"] or 0),
                    balance=int(row["points"] or 0),
                    bonus=0,
                )

            if row and row["last_checkin_date"] == yesterday_str:
                new_streak = int(row["checkin_streak"] or 0) + 1
            else:
                new_streak = 1

            bonus = min(CHECKIN_MAX_STREAK_BONUS, max(0, new_streak - 1) * CHECKIN_STREAK_STEP)
            earned = CHECKIN_BASE_POINTS + bonus
            cur_pts = int(row["points"] or 0) if row else 0
            cur_total = int(row["total_earned"] or 0) if row else 0
            new_pts = cur_pts + earned
            new_total = cur_total + earned

            await self.db.conn.execute(
                """
                INSERT INTO user_points (
                    chat_id, user_id, display_name, username, points, total_earned,
                    checkin_streak, last_checkin_date, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(chat_id, user_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    username = excluded.username,
                    points = excluded.points,
                    total_earned = excluded.total_earned,
                    checkin_streak = excluded.checkin_streak,
                    last_checkin_date = excluded.last_checkin_date,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    chat_id,
                    user_id,
                    display_name[:64],
                    username[:64],
                    new_pts,
                    new_total,
                    new_streak,
                    today_str,
                ),
            )

        return CheckinResult(
            ok=True,
            already_checked_in=False,
            earned=earned,
            streak=new_streak,
            balance=new_pts,
            bonus=bonus,
        )

    async def award_message_point(
        self,
        *,
        chat_id: int,
        user_id: int,
        display_name: str,
        username: str,
        today_str: str,
        daily_cap: int = DAILY_MSG_POINTS_CAP,
    ) -> bool:
        """发言奖励 +1 积分（每日上限防刷），返回本次是否实际发放。"""
        async with self.db.transaction():
            async with self.db.conn.execute(
                """
                SELECT daily_msg_points_date, daily_msg_points
                FROM user_points
                WHERE chat_id = ? AND user_id = ?
                """,
                (chat_id, user_id),
            ) as cur:
                row = await cur.fetchone()

            if row and row["daily_msg_points_date"] == today_str:
                if int(row["daily_msg_points"] or 0) >= daily_cap:
                    return False
                next_daily = int(row["daily_msg_points"] or 0) + 1
            else:
                next_daily = 1

            await self.db.conn.execute(
                """
                INSERT INTO user_points (
                    chat_id, user_id, display_name, username, points, total_earned,
                    daily_msg_points_date, daily_msg_points, updated_at
                )
                VALUES (?, ?, ?, ?, 1, 1, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(chat_id, user_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    username = excluded.username,
                    points = points + 1,
                    total_earned = total_earned + 1,
                    daily_msg_points_date = excluded.daily_msg_points_date,
                    daily_msg_points = excluded.daily_msg_points,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (chat_id, user_id, display_name[:64], username[:64], today_str, next_daily),
            )
        return True

    async def get_leaderboard(
        self, chat_id: int, limit: int = 15
    ) -> list[UserPointsRecord]:
        async with self.db.conn.execute(
            """
            SELECT chat_id, user_id, display_name, username, points, total_earned,
                   checkin_streak, last_checkin_date, daily_msg_points_date, daily_msg_points
            FROM user_points
            WHERE chat_id = ? AND points > 0
            ORDER BY points DESC, total_earned DESC, user_id ASC
            LIMIT ?
            """,
            (chat_id, limit),
        ) as cur:
            rows = await cur.fetchall()
        return [
            UserPointsRecord(
                chat_id=int(r["chat_id"]),
                user_id=int(r["user_id"]),
                display_name=str(r["display_name"] or f"User {r['user_id']}"),
                username=str(r["username"] or ""),
                points=int(r["points"] or 0),
                total_earned=int(r["total_earned"] or 0),
                checkin_streak=int(r["checkin_streak"] or 0),
                last_checkin_date=str(r["last_checkin_date"]) if r["last_checkin_date"] else None,
                daily_msg_points_date=(
                    str(r["daily_msg_points_date"]) if r["daily_msg_points_date"] else None
                ),
                daily_msg_points=int(r["daily_msg_points"] or 0),
            )
            for r in rows
        ]

    async def get_user_rank(self, chat_id: int, user_id: int) -> int | None:
        rec = await self.get_user_points(chat_id, user_id)
        if not rec or rec.points <= 0:
            return None
        async with self.db.conn.execute(
            """
            SELECT COUNT(*) + 1 AS rank
            FROM user_points
            WHERE chat_id = ?
              AND (points > ? OR (points = ? AND total_earned > ?)
                   OR (points = ? AND total_earned = ? AND user_id < ?))
            """,
            (chat_id, rec.points, rec.points, rec.total_earned, rec.points, rec.total_earned, user_id),
        ) as cur:
            row = await cur.fetchone()
        return int(row["rank"]) if row else None
