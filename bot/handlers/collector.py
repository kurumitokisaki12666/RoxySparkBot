from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware, F, Router
from aiogram.enums import ChatType
from aiogram.types import Message

from bot.services.quote_buffer import (
    MAX_QUOTE_TEXT_LEN,
    MAX_REPLY_PREVIEW_LEN,
    BufferedMessage,
    QuoteMessageBuffer,
)
from bot.services.stats_service import StatsService

logger = logging.getLogger(__name__)

# Telegram 的入群、置顶等服务消息也走 message 事件，只统计用户发送的内容。
USER_CONTENT_TYPES = frozenset({
    "animation", "audio", "checklist", "contact", "dice", "document", "game",
    "live_photo", "location", "paid_media", "photo", "poll", "rich_message",
    "sticker", "story", "text", "venue", "video", "video_note", "voice", "widget",
})


from datetime import datetime
from zoneinfo import ZoneInfo

from bot.db.points_repo import PointsRepo


class GroupActivityMiddleware(BaseMiddleware):
    """在命令或向导处理消息前记录群活跃度（并按群开关发放每日上限内发言积分）。"""

    def __init__(
        self,
        stats_service: StatsService,
        points_repo: PointsRepo | None = None,
    ) -> None:
        self.stats_service = stats_service
        self.points_repo = points_repo

    async def __call__(
        self,
        handler: Callable[[Message, dict[str, Any]], Awaitable[Any]],
        message: Message,
        data: dict[str, Any],
    ) -> Any:
        try:
            await self._record_activity(message)
        except Exception:
            logger.exception(
                "采集发言统计失败（群 %s，消息 %s）",
                message.chat.id,
                message.message_id,
            )
        return await handler(message, data)

    async def _record_activity(self, message: Message) -> None:
        user = message.from_user
        if (
            message.chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}
            or user is None
            or user.is_bot
            or message.sender_chat is not None
        ):
            return

        text = (message.text or message.caption or "").strip()
        if not text and message.content_type not in USER_CONTENT_TYPES:
            return
        recorded = await self.stats_service.record_group_activity(
            chat_id=message.chat.id,
            user_id=user.id,
            display_name=user.full_name,
            username=user.username or "",
            text=text,
            now=message.date,
        )
        if recorded:
            await self.stats_service.repo.upsert_chat_info(
                message.chat.id, message.chat.title or ""
            )
            if self.points_repo is not None:
                flags = await self.stats_service.repo.get_chat_flags(message.chat.id)
                if flags["points_enabled"]:
                    tz = ZoneInfo(self.stats_service.default_timezone)
                    dt = message.date.astimezone(tz) if message.date else datetime.now(tz)
                    await self.points_repo.award_message_point(
                        chat_id=message.chat.id,
                        user_id=user.id,
                        display_name=user.full_name[:64],
                        username=(user.username or "")[:64],
                        today_str=dt.date().isoformat(),
                    )


def create_collector_router(
    quote_buffer: QuoteMessageBuffer,
) -> Router:
    """低优先级路由，将消息写入 /q 的内存环形缓存。"""
    router = Router(name="collector")

    @router.message(F.text | F.caption | F.photo)
    async def on_any_message(message: Message) -> None:
        if not message.from_user or message.from_user.is_bot:
            return

        raw_text = (message.text or message.caption or "").strip()
        photo_id = message.photo[-1].file_id if message.photo else None

        if (raw_text or photo_id) and not raw_text.startswith("/"):
            reply_author = ""
            reply_text = ""
            if message.reply_to_message:
                if message.reply_to_message.from_user:
                    reply_author = message.reply_to_message.from_user.full_name
                elif message.reply_to_message.sender_chat:
                    reply_author = message.reply_to_message.sender_chat.title or "频道"
                reply_text = (
                    message.reply_to_message.text
                    or message.reply_to_message.caption
                    or "[非文本消息]"
                )[:MAX_REPLY_PREVIEW_LEN]

            quote_buffer.push(
                message.chat.id,
                BufferedMessage(
                    message_id=message.message_id,
                    user_id=message.from_user.id,
                    display_name=message.from_user.full_name,
                    text=raw_text[:MAX_QUOTE_TEXT_LEN],
                    reply_author=reply_author,
                    reply_text=reply_text,
                    photo_file_id=photo_id,
                    message_thread_id=message.message_thread_id,
                ),
            )

    return router
