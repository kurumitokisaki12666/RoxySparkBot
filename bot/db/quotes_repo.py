from __future__ import annotations

from dataclasses import dataclass

from .database import Database


@dataclass(frozen=True)
class ArchivedQuote:
    id: int
    chat_id: int
    author_id: int
    author_name: str
    creator_id: int
    quote_text: str
    reply_author: str
    reply_text: str
    sticker_file_id: str | None
    score: int
    up_count: int
    down_count: int
    created_at: str


def _row_to_quote(row) -> ArchivedQuote:
    return ArchivedQuote(
        id=int(row["id"]),
        chat_id=int(row["chat_id"]),
        author_id=int(row["author_id"]),
        author_name=str(row["author_name"] or "匿名群友"),
        creator_id=int(row["creator_id"]),
        quote_text=str(row["quote_text"] or ""),
        reply_author=str(row["reply_author"] or ""),
        reply_text=str(row["reply_text"] or ""),
        sticker_file_id=str(row["sticker_file_id"]) if row["sticker_file_id"] else None,
        score=int(row["score"] or 0),
        up_count=int(row["up_count"] or 0),
        down_count=int(row["down_count"] or 0),
        created_at=str(row["created_at"] or ""),
    )


class QuotesRepo:
    """可选群语录库数据访问层（群管理员显式开启后才写入，默认关闭，支持作者自行删除）。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def save_quote(
        self,
        *,
        chat_id: int,
        author_id: int,
        author_name: str,
        creator_id: int,
        quote_text: str,
        reply_author: str = "",
        reply_text: str = "",
        sticker_file_id: str | None = None,
    ) -> ArchivedQuote:
        async with self.db.write_lock:
            cur = await self.db.conn.execute(
                """
                INSERT INTO archived_quotes (
                    chat_id, author_id, author_name, creator_id,
                    quote_text, reply_author, reply_text, sticker_file_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    author_id,
                    author_name[:64],
                    creator_id,
                    quote_text[:1000],
                    reply_author[:64],
                    reply_text[:200],
                    sticker_file_id,
                ),
            )
            qid = int(cur.lastrowid)
            await self.db.conn.commit()
        rec = await self.get_quote(qid)
        assert rec is not None
        return rec

    async def get_quote(self, quote_id: int) -> ArchivedQuote | None:
        async with self.db.conn.execute(
            "SELECT * FROM archived_quotes WHERE id = ?", (quote_id,)
        ) as cur:
            row = await cur.fetchone()
        return _row_to_quote(row) if row else None

    async def vote_quote(
        self, *, quote_id: int, user_id: int, vote: int
    ) -> tuple[ArchivedQuote | None, str]:
        """对语录点赞(+1)或点踩(-1)；同票取消，异票切换。返回 (最新记录, 提示语)。"""
        if vote not in (1, -1):
            raise ValueError("vote must be 1 or -1")
        async with self.db.transaction():
            async with self.db.conn.execute(
                "SELECT id FROM archived_quotes WHERE id = ?", (quote_id,)
            ) as cur:
                if not await cur.fetchone():
                    return None, "该语录已被删除或不存在。"

            async with self.db.conn.execute(
                "SELECT vote FROM quote_votes WHERE quote_id = ? AND user_id = ?",
                (quote_id, user_id),
            ) as cur:
                existing = await cur.fetchone()

            if existing and int(existing["vote"]) == vote:
                await self.db.conn.execute(
                    "DELETE FROM quote_votes WHERE quote_id = ? AND user_id = ?",
                    (quote_id, user_id),
                )
                status = "已取消评分"
            else:
                await self.db.conn.execute(
                    """
                    INSERT INTO quote_votes (quote_id, user_id, vote)
                    VALUES (?, ?, ?)
                    ON CONFLICT(quote_id, user_id) DO UPDATE SET vote = excluded.vote
                    """,
                    (quote_id, user_id, vote),
                )
                status = "已点赞 👍" if vote == 1 else "已点踩 👎"

            await self.db.conn.execute(
                """
                UPDATE archived_quotes
                SET up_count = (SELECT COUNT(*) FROM quote_votes WHERE quote_id = ? AND vote = 1),
                    down_count = (SELECT COUNT(*) FROM quote_votes WHERE quote_id = ? AND vote = -1),
                    score = (SELECT COALESCE(SUM(vote), 0) FROM quote_votes WHERE quote_id = ?)
                WHERE id = ?
                """,
                (quote_id, quote_id, quote_id, quote_id),
            )
        return await self.get_quote(quote_id), status

    async def list_top_quotes(
        self, chat_id: int, limit: int = 10
    ) -> list[ArchivedQuote]:
        async with self.db.conn.execute(
            """
            SELECT * FROM archived_quotes
            WHERE chat_id = ?
            ORDER BY score DESC, up_count DESC, id DESC
            LIMIT ?
            """,
            (chat_id, limit),
        ) as cur:
            rows = await cur.fetchall()
        return [_row_to_quote(r) for r in rows]

    async def get_random_quote(self, chat_id: int) -> ArchivedQuote | None:
        async with self.db.conn.execute(
            "SELECT * FROM archived_quotes WHERE chat_id = ? ORDER BY RANDOM() LIMIT 1",
            (chat_id,),
        ) as cur:
            row = await cur.fetchone()
        return _row_to_quote(row) if row else None

    async def delete_by_author(
        self, chat_id: int, author_id: int, quote_id: int | None = None
    ) -> int:
        """作者删除自己在本群的存档语录文本（指定 quote_id 仅删该条，否则删除全部）。"""
        async with self.db.write_lock:
            if quote_id is not None:
                cur = await self.db.conn.execute(
                    "DELETE FROM archived_quotes WHERE chat_id = ? AND author_id = ? AND id = ?",
                    (chat_id, author_id, quote_id),
                )
            else:
                cur = await self.db.conn.execute(
                    "DELETE FROM archived_quotes WHERE chat_id = ? AND author_id = ?",
                    (chat_id, author_id),
                )
            await self.db.conn.commit()
            return cur.rowcount or 0
