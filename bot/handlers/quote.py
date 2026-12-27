from __future__ import annotations

import html
import io
import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.db.quotes_repo import ArchivedQuote, QuotesRepo
from bot.db.stats_repo import StatsRepo
from bot.handlers.stats import is_chat_admin
from bot.render.fonts import FontManager
from bot.render.pool import RenderPool
from bot.render.quote_renderer import QuoteItem, render_quote_sticker_webp
from bot.services.avatar_cache import AvatarCache
from bot.services.quote_buffer import (
    MAX_QUOTE_TEXT_LEN,
    MAX_REPLY_PREVIEW_LEN,
    QuoteMessageBuffer,
)

logger = logging.getLogger(__name__)

MAX_PHOTO_BYTES = 5 * 1024 * 1024  # 5MB 安全上限


def build_quote_vote_keyboard(quote: ArchivedQuote) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"👍 {quote.up_count}",
                    callback_data=f"qv:{quote.id}:1",
                ),
                InlineKeyboardButton(
                    text=f"👎 {quote.down_count}",
                    callback_data=f"qv:{quote.id}:-1",
                ),
            ]
        ]
    )


def _parse_quote_args(text: str | None) -> tuple[int, bool]:
    """解析 /q 参数，返回 (条数 1..5, 是否渲染引用回复条)。"""
    if not text:
        return 1, False
    tokens = text.strip().split()[1:]
    count = 1
    include_reply = False
    for tok in tokens:
        lower = tok.lower()
        if lower == "r":
            include_reply = True
        elif lower.isdigit():
            count = max(1, min(5, int(lower)))
    return count, include_reply


def _extract_sender_info(msg: Message) -> tuple[int, str]:
    origin = getattr(msg, "forward_origin", None)
    if origin is not None:
        sender_user = getattr(origin, "sender_user", None)
        if sender_user is not None:
            return sender_user.id, sender_user.full_name
        sender_user_name = getattr(origin, "sender_user_name", None)
        if sender_user_name:
            return abs(hash(sender_user_name)) % 100000, str(sender_user_name)
        chat_origin = getattr(origin, "chat", None) or getattr(origin, "sender_chat", None)
        if chat_origin is not None:
            return chat_origin.id, getattr(chat_origin, "title", None) or "频道"
    if msg.from_user:
        return msg.from_user.id, msg.from_user.full_name
    if msg.sender_chat:
        return msg.sender_chat.id, msg.sender_chat.title or "频道"
    return 0, "匿名群友"


async def _get_author_custom_title(
    bot: Bot, chat_id: int, chat_type: str, user_id: int
) -> str:
    if chat_type not in {ChatType.GROUP, ChatType.SUPERGROUP} or user_id <= 0:
        return ""
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return str(getattr(member, "custom_title", "") or "").strip()
    except Exception:
        return ""


async def _download_photo_if_small(bot: Bot, file_id: str | None) -> bytes | None:
    if not file_id:
        return None
    try:
        file_obj = await bot.get_file(file_id)
        if file_obj.file_size and file_obj.file_size > MAX_PHOTO_BYTES:
            return None
        buf = io.BytesIO()
        await bot.download(file_id, destination=buf)
        return buf.getvalue()
    except Exception as exc:
        logger.debug("下载 /q 附图失败，已忽略附图: %s", exc)
        return None


def create_quote_router(
    quote_buffer: QuoteMessageBuffer,
    avatar_cache: AvatarCache,
    render_pool: RenderPool,
    font_manager: FontManager,
    *,
    stats_repo: StatsRepo | None = None,
    quotes_repo: QuotesRepo | None = None,
) -> Router:
    router = Router(name="quote")

    @router.message(Command("q"))
    async def cmd_quote(message: Message, bot: Bot) -> None:
        target = message.reply_to_message
        if not target:
            await message.reply(
                "请<b>回复</b>一条消息再发送 <code>/q</code>（支持 <code>/q 2~5</code> 合并多条，或 <code>/q r</code> 带引用条）。",
                parse_mode="HTML",
            )
            return

        count, include_reply = _parse_quote_args(message.text)

        quote_items: list[QuoteItem] = []
        seq = (
            quote_buffer.get_sequence(
                message.chat.id, target.message_id, count, thread_id=target.message_thread_id
            )
            if count > 1
            else None
        )

        if seq:
            avatar_map: dict[int, bytes | None] = {}
            title_map: dict[int, str] = {}
            for idx, bmsg in enumerate(seq):
                if bmsg.user_id not in avatar_map:
                    avatar_map[bmsg.user_id] = await avatar_cache.get_avatar_bytes(
                        bot, bmsg.user_id
                    )
                    title_map[bmsg.user_id] = await _get_author_custom_title(
                        bot, message.chat.id, message.chat.type, bmsg.user_id
                    )
                photo_bytes = await _download_photo_if_small(bot, bmsg.photo_file_id)
                use_reply = include_reply and idx == 0
                quote_items.append(
                    QuoteItem(
                        user_id=bmsg.user_id,
                        display_name=bmsg.display_name,
                        text=bmsg.text,
                        avatar_bytes=avatar_map[bmsg.user_id],
                        author_title=title_map[bmsg.user_id],
                        reply_author=bmsg.reply_author if use_reply else "",
                        reply_text=bmsg.reply_text if use_reply else "",
                        photo_bytes=photo_bytes,
                    )
                )
        else:
            uid, name = _extract_sender_info(target)
            raw_text = (target.text or target.caption or "").strip()
            photo_id = target.photo[-1].file_id if target.photo else None
            if not raw_text and not photo_id:
                await message.reply("这条消息没有可渲染的文字或图片内容。")
                return

            reply_author = ""
            reply_text = ""
            if include_reply and target.reply_to_message:
                _, reply_author = _extract_sender_info(target.reply_to_message)
                reply_text = (
                    target.reply_to_message.text
                    or target.reply_to_message.caption
                    or "[非文本消息]"
                )[:MAX_REPLY_PREVIEW_LEN]

            avatar_bytes = await avatar_cache.get_avatar_bytes(bot, uid) if uid > 0 else None
            author_title = await _get_author_custom_title(
                bot, message.chat.id, message.chat.type, uid
            )
            photo_bytes = await _download_photo_if_small(bot, photo_id)
            quote_items.append(
                QuoteItem(
                    user_id=uid,
                    display_name=name,
                    text=raw_text[:MAX_QUOTE_TEXT_LEN],
                    avatar_bytes=avatar_bytes,
                    author_title=author_title,
                    reply_author=reply_author,
                    reply_text=reply_text,
                    photo_bytes=photo_bytes,
                )
            )

        archive_enabled = False
        if (
            quotes_repo is not None
            and stats_repo is not None
            and message.chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}
            and quote_items
            and any(item.text.strip() for item in quote_items)
        ):
            flags = await stats_repo.get_chat_flags(message.chat.id)
            archive_enabled = flags["quote_archive_enabled"]

        try:
            webp_bytes = await render_pool.run(
                render_quote_sticker_webp, quote_items, font_manager
            )
            if archive_enabled and quotes_repo is not None:
                # 先占位保存再发贴纸，确保投票按钮直接挂在贴纸消息下不刷屏
                primary = quote_items[0]
                merged_text = "\n".join(
                    item.text.strip() for item in quote_items if item.text.strip()
                )[:1000]
                saved = await quotes_repo.save_quote(
                    chat_id=message.chat.id,
                    author_id=primary.user_id,
                    author_name=primary.display_name,
                    creator_id=message.from_user.id if message.from_user else 0,
                    quote_text=merged_text,
                    reply_author=primary.reply_author,
                    reply_text=primary.reply_text,
                    sticker_file_id=None,
                )
                sent = await message.reply_sticker(
                    sticker=BufferedInputFile(webp_bytes, filename="roxy_quote.webp"),
                    reply_markup=build_quote_vote_keyboard(saved),
                )
                if sent and sent.sticker and sent.sticker.file_id:
                    async with quotes_repo.db.write_lock:
                        await quotes_repo.db.conn.execute(
                            "UPDATE archived_quotes SET sticker_file_id = ? WHERE id = ?",
                            (sent.sticker.file_id, saved.id),
                        )
                        await quotes_repo.db.conn.commit()
            else:
                await message.reply_sticker(
                    sticker=BufferedInputFile(webp_bytes, filename="roxy_quote.webp")
                )
        except Exception as exc:
            logger.exception("生成 /q 贴纸失败: %s", exc)
            await message.reply("⚠️ 生成贴纸时遇到一点小问题，请稍后再试。")

    @router.callback_query(F.data.startswith("qv:"))
    async def cb_quote_vote(callback: CallbackQuery) -> None:
        if quotes_repo is None or not callback.data or not callback.from_user:
            await callback.answer("语录库未启用", show_alert=True)
            return
        parts = callback.data.split(":")
        if len(parts) != 3:
            await callback.answer("无效的评分参数", show_alert=True)
            return
        try:
            qid = int(parts[1])
            vote = int(parts[2])
            if vote not in (1, -1):
                raise ValueError
        except ValueError:
            await callback.answer("无效的评分参数", show_alert=True)
            return
        try:
            updated, status = await quotes_repo.vote_quote(
                quote_id=qid, user_id=callback.from_user.id, vote=vote
            )
            if updated is None:
                await callback.answer(status, show_alert=True)
                return
            if callback.message:
                try:
                    await callback.message.edit_reply_markup(
                        reply_markup=build_quote_vote_keyboard(updated)
                    )
                except TelegramBadRequest:
                    pass
            await callback.answer(f"{status}（当前净分 {updated.score}）")
        except Exception as exc:
            logger.exception("语录评分失败: %s", exc)
            await callback.answer("⚠️ 评分失败，请稍后重试", show_alert=True)

    @router.message(Command("qarchive"))
    async def cmd_quote_archive(message: Message, bot: Bot) -> None:
        if message.chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
            await message.reply("请在群组中使用 /qarchive 管理语录存档。")
            return
        if stats_repo is None or quotes_repo is None:
            await message.reply("当前部署未启用语录库模块。")
            return
        args = (message.text or "").split()[1:]
        if args and args[0].lower() in {"on", "off"}:
            if not message.from_user or not await is_chat_admin(
                bot, message.chat.id, message.from_user.id
            ):
                await message.reply("⛔ 仅本群管理员可开关语录库存档。")
                return
            enabled = args[0].lower() == "on"
            await stats_repo.set_chat_flag(message.chat.id, "quote_archive_enabled", enabled)
            if enabled:
                await message.reply(
                    "✅ 已<b>开启</b>本群 /q 语录存档。\n"
                    "⚠️ <i>隐私提示：开启后，使用 /q 制作的语录文字会保存在本群数据库（不含图片文件），供 /qtop 与 /qrand 浏览和评分；原作者可随时发 /qforget 删除自己的语录文本。</i>",
                    parse_mode="HTML",
                )
            else:
                await message.reply(
                    "✅ 已<b>关闭</b>本群 /q 语录存档。\n"
                    "后续 /q 仅生成贴纸不再保存任何文本；已有存档如需删除可由原作者发送 <code>/qforget</code>。",
                    parse_mode="HTML",
                )
            return

        flags = await stats_repo.get_chat_flags(message.chat.id)
        status = "🟢 已开启" if flags["quote_archive_enabled"] else "🔴 已关闭（默认）"
        await message.reply(
            f"📚 <b>本群 /q 语录存档状态</b>：{status}\n"
            "• 开启后 /q 贴纸将附带 👍/👎 评分按钮，支持 <code>/qtop</code> / <code>/qrand</code>\n"
            "• 原作者可随时使用 <code>/qforget</code> 删除自己在本群的存档语录文本\n"
            "• 管理员开关：<code>/qarchive on</code> / <code>/qarchive off</code>",
            parse_mode="HTML",
        )

    @router.message(Command("qtop"))
    async def cmd_quote_top(message: Message) -> None:
        if message.chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
            await message.reply("请在群组中使用 /qtop 查看本群语录排行榜。")
            return
        if quotes_repo is None or stats_repo is None:
            await message.reply("当前部署未启用语录库模块。")
            return
        items = await quotes_repo.list_top_quotes(message.chat.id, limit=10)
        if not items:
            flags = await stats_repo.get_chat_flags(message.chat.id)
            hint = (
                "本群暂无存档语录，回复消息发 <code>/q</code> 即可收录 ✨"
                if flags["quote_archive_enabled"]
                else "本群尚未开启语录存档（默认关闭以保护隐私），管理员可发 <code>/qarchive on</code> 开启。"
            )
            await message.reply(hint, parse_mode="HTML")
            return
        lines = ["📚 <b>本群高分语录榜 Top 10</b>", ""]
        for idx, q in enumerate(items, start=1):
            snippet = q.quote_text.replace("\n", " ")
            if len(snippet) > 48:
                snippet = snippet[:48] + "…"
            lines.append(
                f"{idx}. [<b>#{q.id}</b>] 👍{q.up_count}/👎{q.down_count} (净分 {q.score}) — "
                f"<b>{html.escape(q.author_name)}</b>：「{html.escape(snippet)}」"
            )
        lines.append("\n<i>原作者随时发 /qforget 或 /qforget ID，就能悄悄抹掉自己的存档文本哦 ✨</i>")
        await message.reply("\n".join(lines), parse_mode="HTML")

    @router.message(Command("qrand"))
    async def cmd_quote_rand(message: Message) -> None:
        if message.chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
            await message.reply("请在群组中使用 /qrand 随机查看本群语录。")
            return
        if quotes_repo is None or stats_repo is None:
            await message.reply("当前部署未启用语录库模块。")
            return
        q = await quotes_repo.get_random_quote(message.chat.id)
        if q is None:
            flags = await stats_repo.get_chat_flags(message.chat.id)
            hint = (
                "魔力书架里还没有存档语录呢，回复消息发 <code>/q</code> 就能收录第一条 ✨"
                if flags["quote_archive_enabled"]
                else "本群尚未开启语录存档（默认关闭以保护隐私），管理员可发 <code>/qarchive on</code> 开启。"
            )
            await message.reply(hint, parse_mode="HTML")
            return
        kb = build_quote_vote_keyboard(q)
        if q.sticker_file_id:
            try:
                await message.reply_sticker(sticker=q.sticker_file_id, reply_markup=kb)
                return
            except TelegramBadRequest:
                pass
        await message.reply(
            f"🎲 <b>随机语录 #{q.id}</b>（{html.escape(q.author_name)}）\n\n"
            f"「{html.escape(q.quote_text)}」",
            parse_mode="HTML",
            reply_markup=kb,
        )

    @router.message(Command("qforget"))
    async def cmd_quote_forget(message: Message) -> None:
        if message.chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
            await message.reply("请在对应群组中使用 /qforget 删除自己的存档语录。")
            return
        if quotes_repo is None or not message.from_user:
            await message.reply("当前部署未启用语录库模块。")
            return
        args = (message.text or "").split()[1:]
        qid: int | None = None
        if args:
            if not args[0].isdigit():
                await message.reply(
                    "用法：<code>/qforget</code>（删除自己在本群全部语录）或 <code>/qforget ID</code>（删除指定一条）。",
                    parse_mode="HTML",
                )
                return
            qid = int(args[0])
        deleted = await quotes_repo.delete_by_author(
            chat_id=message.chat.id,
            author_id=message.from_user.id,
            quote_id=qid,
        )
        if deleted > 0:
            await message.reply(f"💧 已帮你在本群清除了 <b>{deleted}</b> 条存档语录文本，干干净净 ✨", parse_mode="HTML")
        else:
            await message.reply("没有找到属于你本人的存档语录哦（只能删除作者是自己的那几条）。")

    return router
