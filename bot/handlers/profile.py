from __future__ import annotations

import html
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.db.lottery_repo import LotteryRepo
from bot.db.points_repo import (
    CHECKIN_BASE_POINTS,
    CHECKIN_MAX_STREAK_BONUS,
    CHECKIN_STREAK_STEP,
    DAILY_MSG_POINTS_CAP,
    PointsRepo,
)
from bot.handlers.stats import is_chat_admin
from bot.services.badges_service import compute_user_badges
from bot.services.stats_service import StatsService

logger = logging.getLogger(__name__)


async def build_me_card_html(
    *,
    stats_service: StatsService,
    points_repo: PointsRepo,
    lottery_repo: LotteryRepo,
    chat_id: int,
    user_id: int,
    display_name: str,
    chat_title: str = "",
) -> str:
    tz = ZoneInfo(stats_service.default_timezone)
    now = datetime.now(tz)
    flags = await stats_service.repo.get_chat_flags(chat_id)
    profile = await stats_service.get_user_profile(chat_id, user_id, now=now)

    safe_name = html.escape(display_name or f"User {user_id}")
    title_part = f" · {html.escape(chat_title)}" if chat_title else ""

    week_rank_str = (
        f"第 <b>{profile.week_rank}</b> / {profile.week_total_users} 名"
        if profile.week_rank is not None
        else "暂未上榜"
    )
    all_rank_str = (
        f"第 <b>{profile.all_rank}</b> / {profile.all_total_users} 名"
        if profile.all_rank is not None
        else "暂未上榜"
    )

    lines = [
        f"💧 <b>我的群数据卡</b>{title_part}",
        f"🪪 昵称：<b>{safe_name}</b>（<code>{user_id}</code>）",
        "",
        f"💬 今日发言：<b>{profile.today_msgs}</b> 条",
        f"📅 本周发言：<b>{profile.week_msgs}</b> 条（本周排名：{week_rank_str}）",
        f"📊 累计发言：<b>{profile.total_msgs}</b> 条（总排名：{all_rank_str}）",
        f"🔥 连续活跃：<b>{profile.active_streak}</b> 天",
    ]

    checkin_streak = 0
    if flags["points_enabled"]:
        pts = await points_repo.get_user_points(chat_id, user_id)
        balance = pts.points if pts else 0
        checkin_streak = pts.checkin_streak if pts else 0
        pts_rank = await points_repo.get_user_rank(chat_id, user_id)
        rank_note = f"（第 {pts_rank} 名）" if pts_rank else ""
        lines.append(
            f"🪙 当前积分：<b>{balance}</b> 分{rank_note} · 连续签到：<b>{checkin_streak}</b> 天"
        )

    if flags["badges_enabled"]:
        wins = await lottery_repo.count_user_wins(chat_id, user_id)
        badges = compute_user_badges(
            total_msgs=profile.total_msgs,
            active_streak=profile.active_streak,
            win_count=wins,
            checkin_streak=checkin_streak,
            points_enabled=flags["points_enabled"],
        )
        if badges:
            badge_str = " ".join(f"{b.emoji}{html.escape(b.name)}" for b in badges)
            lines.append(f"🏅 成就徽章：{badge_str}")
        else:
            lines.append("🏅 成就徽章：暂未解锁，常来冒泡或参加群抽奖就能点亮哦 ✨")

    lines.extend(
        [
            "",
            "<i>「哪怕每天只说几句，也都是属于你的小脚印。」\n"
            "隐私说明：仅展示本人聚合统计，不保存聊天原文，亦不按个人维度持久化词频。</i>",
        ]
    )
    return "\n".join(lines)


def create_profile_router(
    stats_service: StatsService,
    points_repo: PointsRepo,
    lottery_repo: LotteryRepo,
) -> Router:
    router = Router(name="profile")

    @router.message(Command("me"))
    async def cmd_me(message: Message) -> None:
        if not message.from_user:
            await message.reply("诶，没能认出你的账号信息，稍后再试试吧。")
            return
        uid = message.from_user.id
        if message.chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}:
            text = await build_me_card_html(
                stats_service=stats_service,
                points_repo=points_repo,
                lottery_repo=lottery_repo,
                chat_id=message.chat.id,
                user_id=uid,
                display_name=message.from_user.full_name,
                chat_title=message.chat.title or "",
            )
            await message.reply(text, parse_mode="HTML")
            return

        # 私聊场景：展示本人有记录的群组供选择
        groups = await stats_service.repo.list_user_groups(uid, limit=15)
        if not groups:
            await message.reply(
                "魔力水晶里还没有找到你在群里的足迹～在已接入 RoxySparkBot 的群里说句话，再来找我发 <code>/me</code> 吧 ✨",
                parse_mode="HTML",
            )
            return
        rows = [
            [
                InlineKeyboardButton(
                    text=f"💬 {title[:28]}",
                    callback_data=f"me_grp:{cid}",
                )
            ]
            for cid, title in groups
        ]
        await message.reply(
            "💧 <b>请选择要查看本人数据卡的群组</b>（只给你看自己的记录哦）：",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )

    @router.callback_query(F.data.startswith("me_grp:"))
    async def cb_me_group(callback: CallbackQuery) -> None:
        if not callback.message or not callback.from_user or not callback.data:
            await callback.answer("参数无效", show_alert=True)
            return
        try:
            target_cid = int(callback.data.split(":", 1)[1])
        except ValueError:
            await callback.answer("无效的群组 ID", show_alert=True)
            return
        uid = callback.from_user.id
        groups = dict(await stats_service.repo.list_user_groups(uid, limit=50))
        title = groups.get(target_cid, f"群组 {target_cid}")
        try:
            text = await build_me_card_html(
                stats_service=stats_service,
                points_repo=points_repo,
                lottery_repo=lottery_repo,
                chat_id=target_cid,
                user_id=uid,
                display_name=callback.from_user.full_name,
                chat_title=title,
            )
            await callback.message.edit_text(text, parse_mode="HTML")
            await callback.answer("已展开你的数据卡 ✨")
        except TelegramBadRequest:
            await callback.answer("已是最新数据")
        except Exception as exc:
            logger.exception("加载 /me 群组卡片失败: %s", exc)
            await callback.answer("⚠️ 施法稍微卡住了，请稍后重试", show_alert=True)

    @router.message(Command("checkin", "sign"))
    async def cmd_checkin(message: Message) -> None:
        if message.chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
            await message.reply("请在群组里使用 /checkin 打卡哦。")
            return
        if not message.from_user:
            return
        flags = await stats_service.repo.get_chat_flags(message.chat.id)
        if not flags["points_enabled"]:
            await message.reply("本群管理员已暂时关闭签到与积分功能。")
            return
        tz = ZoneInfo(stats_service.default_timezone)
        today_str = datetime.now(tz).date().isoformat()
        res = await points_repo.checkin(
            chat_id=message.chat.id,
            user_id=message.from_user.id,
            display_name=message.from_user.full_name[:64],
            username=(message.from_user.username or "")[:64],
            today_str=today_str,
        )
        safe_name = html.escape(message.from_user.full_name)
        if res.already_checked_in:
            await message.reply(
                f"🫧 <b>{safe_name}</b>，你今天已经签过到啦，明天再来找我盖章吧～\n"
                f"当前连续签到：<b>{res.streak}</b> 天 · 积分余额：<b>{res.balance}</b> 分",
                parse_mode="HTML",
            )
            return
        bonus_note = f"（含连签加成 +{res.bonus}）" if res.bonus > 0 else ""
        await message.reply(
            f"💧 <b>{safe_name}</b> 签到成功，今日份魔力已入账！\n"
            f"获得积分：<b>+{res.earned}</b> 分{bonus_note}\n"
            f"连续签到：<b>{res.streak}</b> 天 · 当前余额：<b>{res.balance}</b> 分\n"
            f"<i>规则：基础 +{CHECKIN_BASE_POINTS} 分，连续每日 +{CHECKIN_STREAK_STEP}（上限 +{CHECKIN_MAX_STREAK_BONUS}）；发言每日上限 +{DAILY_MSG_POINTS_CAP} 分</i>",
            parse_mode="HTML",
        )

    @router.message(Command("points", "pts"))
    async def cmd_points(message: Message, bot: Bot) -> None:
        if message.chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
            await message.reply("请在群组中使用 /points 查看积分榜或开关积分系统。")
            return
        args = (message.text or "").split()[1:]
        if args and args[0].lower() in {"on", "off"}:
            if not message.from_user or not await is_chat_admin(
                bot, message.chat.id, message.from_user.id
            ):
                await message.reply("⛔ 仅本群管理员可开关积分系统。")
                return
            enabled = args[0].lower() == "on"
            await stats_service.repo.set_chat_flag(message.chat.id, "points_enabled", enabled)
            await message.reply(
                f"✅ 已<b>{'开启' if enabled else '关闭'}</b>本群签到与积分系统。",
                parse_mode="HTML",
            )
            return

        flags = await stats_service.repo.get_chat_flags(message.chat.id)
        if not flags["points_enabled"]:
            await message.reply("本群签到与积分系统当前已关闭（管理员可发 <code>/points on</code> 开启）。", parse_mode="HTML")
            return

        leaders = await points_repo.get_leaderboard(message.chat.id, limit=15)
        lines = [
            f"🪙 <b>本群积分排行榜</b> · {html.escape(message.chat.title or '')}".rstrip(" ·"),
        ]
        if not leaders:
            lines.append("\n还没有积分记录，发 <code>/checkin</code> 领下第一份签到积分吧 ✨")
        else:
            medals = {1: "🥇", 2: "🥈", 3: "🥉"}
            lines.append("")
            for idx, rec in enumerate(leaders, start=1):
                prefix = medals.get(idx, f"{idx}.")
                streak_part = f" · 连续{rec.checkin_streak}天" if rec.checkin_streak > 0 else ""
                lines.append(
                    f"{prefix} <b>{html.escape(rec.display_name)}</b> — {rec.points} 分{streak_part}"
                )
        if message.from_user:
            mine = await points_repo.get_user_points(message.chat.id, message.from_user.id)
            my_pts = mine.points if mine else 0
            my_streak = mine.checkin_streak if mine else 0
            lines.append(f"\n你的余额：<b>{my_pts}</b> 分 · 连续签到：<b>{my_streak}</b> 天")
        lines.append(
            f"<i>规则：/checkin 每日签到 +{CHECKIN_BASE_POINTS} 起（连续加成上限 +{CHECKIN_MAX_STREAK_BONUS}），发言每日上限 +{DAILY_MSG_POINTS_CAP} 分</i>"
        )
        await message.reply("\n".join(lines), parse_mode="HTML")

    @router.message(Command("badges"))
    async def cmd_badges(message: Message, bot: Bot) -> None:
        if message.chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
            await message.reply("请在群组中使用 /badges 管理成就徽章公示。")
            return
        args = (message.text or "").split()[1:]
        if args and args[0].lower() in {"on", "off"}:
            if not message.from_user or not await is_chat_admin(
                bot, message.chat.id, message.from_user.id
            ):
                await message.reply("⛔ 仅本群管理员可开关成就徽章公示。")
                return
            enabled = args[0].lower() == "on"
            await stats_service.repo.set_chat_flag(message.chat.id, "badges_enabled", enabled)
            await message.reply(
                f"✅ 已<b>{'开启' if enabled else '关闭'}</b>本群成就徽章与周报徽章公示。",
                parse_mode="HTML",
            )
            return
        flags = await stats_service.repo.get_chat_flags(message.chat.id)
        status = "🟢 已开启" if flags["badges_enabled"] else "🔴 已关闭"
        await message.reply(
            f"🏅 <b>本群成就徽章公示</b>：{status}\n"
            "徽章列表：🌱初来乍到(1条) · 💬渐入佳境(100条) · 🔥话痨达人(500条) · 👑群聊传奇(2000条) · "
            "📅坚持一周(7天) · 🌙满月常驻(30天) · 🍀欧皇降临(中奖1次) · 🏆锦鲤附体(中奖3次) · ✍️打卡达人(连签7天)\n"
            "管理员可用 <code>/badges on</code> / <code>/badges off</code> 切换。",
            parse_mode="HTML",
        )

    return router
