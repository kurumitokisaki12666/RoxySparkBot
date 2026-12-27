from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeDefault,
    BufferedInputFile,
)

from bot.config import Config
from bot.db import AcgRepo, Database, LotteryRepo, PointsRepo, QuotesRepo, StatsRepo
from bot.handlers import (
    GroupActivityMiddleware,
    create_acg_router,
    create_collector_router,
    create_common_router,
    create_keyword_lottery_router,
    create_lottery_router,
    create_profile_router,
    create_quote_router,
    create_stats_router,
    create_userinfo_router,
    execute_lottery_draw_and_notify,
)
from bot.render import FontManager, RenderPool, render_wordcloud_png
from bot.scheduler import SchedulerManager
from bot.services.acg_service import AcgService
from bot.services.avatar_cache import AvatarCache
from bot.services.badges_service import compute_user_badges
from bot.services.lottery_service import ButtonRefreshThrottler, LotteryService
from bot.services.quote_buffer import QuoteMessageBuffer
from bot.services.stats_service import StatsService
from bot.services.tokenizer import Tokenizer
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)


def build_private_commands() -> list[BotCommand]:
    """私聊场景专属命令菜单（按高频操作排序）。"""
    return [
        BotCommand(command="menu", description="打开控制台主菜单"),
        BotCommand(command="me", description="查看我在各群的发言、排名与徽章"),
        BotCommand(command="acg", description="动漫新番 / 热门漫画 / 游戏特惠与喜加一"),
        BotCommand(command="lottery", description="发起抽奖（群抽奖/口令/活跃榜/指定名单）"),
        BotCommand(command="fortune", description="抽取今日运势（每日一签）"),
        BotCommand(command="q", description="回复消息一键生成气泡贴纸"),
        BotCommand(command="id", description="查询自己或指定用户的 TG 信息"),
        BotCommand(command="cancel", description="取消当前进行中的向导"),
        BotCommand(command="help", description="查看功能与指令速查"),
        BotCommand(command="version", description="查看当前版本与更新日志"),
    ]


def build_group_commands() -> list[BotCommand]:
    """群组场景专属命令菜单（词云与活跃榜合一，高频互动前置）。"""
    return [
        BotCommand(command="wc", description="查看本群词云、新热词、活跃榜与趋势图"),
        BotCommand(command="acg", description="动漫新番 / 热门漫画 / 游戏特惠与喜加一"),
        BotCommand(command="fortune", description="抽取今日运势（每日一签）"),
        BotCommand(command="q", description="回复消息一键生成气泡贴纸"),
        BotCommand(command="lottery", description="发起或查看本群抽奖活动"),
        BotCommand(command="me", description="查看我的发言、排名、积分与徽章"),
        BotCommand(command="checkin", description="每日签到领取积分（连续加成）"),
        BotCommand(command="points", description="查看本群积分排行榜"),
        BotCommand(command="id", description="查询自己或被回复用户的 TG 信息"),
        BotCommand(command="menu", description="打开本群互动面板"),
        BotCommand(command="help", description="查看指令速查与统计口径说明"),
    ]


async def run_bot() -> None:
    config = Config.from_env(require_token=True)
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )

    async with AsyncExitStack() as resources:
        await _run_bot(config, resources)


async def _run_bot(config: Config, resources: AsyncExitStack) -> None:
    db = Database(config.db_path)
    resources.push_async_callback(db.close)
    await db.connect()
    stats_repo = StatsRepo(db)
    lottery_repo = LotteryRepo(db)
    acg_repo = AcgRepo(db)
    points_repo = PointsRepo(db)
    quotes_repo = QuotesRepo(db)

    tokenizer = Tokenizer(custom_stopwords_path=config.custom_stopwords_path)
    stats_service = StatsService(
        stats_repo, tokenizer, default_timezone=config.default_timezone
    )
    acg_service = AcgService(default_timezone=config.default_timezone)
    lottery_service = LotteryService(lottery_repo, stats_service, points_repo=points_repo)
    throttler = ButtonRefreshThrottler(min_interval_sec=3.5)
    quote_buffer = QuoteMessageBuffer(max_chats=500, maxlen_per_chat=200)
    avatar_cache = AvatarCache(config.avatar_cache_dir)
    render_pool = RenderPool(concurrency=config.render_concurrency)
    resources.callback(render_pool.shutdown)
    font_manager = FontManager(
        font_path=config.font_path,
        bold_font_path=config.bold_font_path,
        emoji_font_path=config.emoji_font_path,
    )

    bot = Bot(token=config.bot_token)
    resources.push_async_callback(bot.session.close)
    dp = Dispatcher(storage=MemoryStorage())

    async def _build_weekly_badge_line(chat_id: int, now: datetime) -> str:
        flags = await stats_repo.get_chat_flags(chat_id)
        if not flags["badges_enabled"]:
            return ""
        entries, _ = await stats_service.get_ranking(chat_id, period="week", limit=3, now=now)
        if not entries:
            return ""
        highlights: list[str] = []
        import html as _html
        for entry in entries:
            prof = await stats_service.get_user_profile(chat_id, entry.user_id, now=now)
            wins = await lottery_repo.count_user_wins(chat_id, entry.user_id)
            pts = await points_repo.get_user_points(chat_id, entry.user_id)
            badges = compute_user_badges(
                total_msgs=prof.total_msgs,
                active_streak=prof.active_streak,
                win_count=wins,
                checkin_streak=pts.checkin_streak if pts else 0,
                points_enabled=flags["points_enabled"],
            )
            if badges:
                icons = "".join(b.emoji for b in badges[-3:])
                highlights.append(f"{_html.escape(entry.display_name[:12])}({icons})")
        if not highlights:
            return ""
        return "🏅 <b>本周徽章公示</b>：" + " · ".join(highlights)

    async def on_send_scheduled_report(chat_id: int, period: str) -> None:
        try:
            now = datetime.now(timezone.utc)
            date_str = now.astimezone(ZoneInfo(config.default_timezone)).date().isoformat()
            badge_line = await _build_weekly_badge_line(chat_id, now) if period == "week" else ""
            freqs, _, _ = await stats_service.get_wordcloud_data(
                chat_id=chat_id, period=period, now=now,
            )
            if not freqs:
                start, end = stats_service.get_date_range(period, now=now)
                _, total = await stats_repo.get_period_summary(chat_id, start, end)
                if total:
                    text = await stats_service.format_wordcloud_report_caption(
                        chat_id, period, now=now, badge_summary_line=badge_line,
                    )
                    await bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")
                return
            png_bytes = await render_pool.run(
                render_wordcloud_png,
                freqs,
                font_manager,
                chat_id=chat_id,
                date_str=date_str,
            )
            caption = await stats_service.format_wordcloud_report_caption(
                chat_id=chat_id, period=period, now=now, badge_summary_line=badge_line,
            )
            await bot.send_photo(
                chat_id=chat_id,
                photo=BufferedInputFile(png_bytes, filename=f"wc_{period}.png"),
                caption=caption,
                parse_mode="HTML",
            )
        except Exception as exc:
            logger.warning("群 %s 定时词云播报失败: %s", chat_id, exc)

    async def on_draw_lottery(lottery_id: int) -> None:
        await execute_lottery_draw_and_notify(
            bot=bot,
            lottery_service=lottery_service,
            throttler=throttler,
            scheduler=scheduler,
            lottery_id=lottery_id,
        )

    async def on_cleanup_words() -> None:
        deleted = await stats_service.cleanup_expired_words(config.word_retention_days)
        hw_del, hs_del = await stats_service.cleanup_expired_hourly()
        if deleted or hw_del or hs_del:
            logger.info(
                "已清理过期统计: 日词频 %s 条, 小时词频 %s 条, 小时活跃 %s 条",
                deleted, hw_del, hs_del,
            )

    async def on_send_acg_digest(chat_id: int) -> None:
        try:
            sub = await acg_repo.get_subscription(
                chat_id, default_tz=config.default_timezone
            )
            cats = sub.enabled_categories
            if not cats:
                return
            html_text = await acg_service.build_digest_html(cats)
            if not html_text:
                return
            await bot.send_message(
                chat_id=chat_id,
                text=html_text,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        except Exception as exc:
            logger.warning("群/私聊 %s 漫游速报定时推送失败: %s", chat_id, exc)

    scheduler = SchedulerManager(
        stats_repo=stats_repo,
        lottery_repo=lottery_repo,
        acg_repo=acg_repo,
        on_send_scheduled_report=on_send_scheduled_report,
        on_draw_lottery=on_draw_lottery,
        on_cleanup_words=on_cleanup_words,
        on_send_acg_digest=on_send_acg_digest,
        default_timezone=config.default_timezone,
    )

    dp.message.outer_middleware(GroupActivityMiddleware(stats_service, points_repo=points_repo))
    # 引用缓存与口令抽奖监听路由放在命令/向导之后，避免抢占向导输入。
    dp.include_router(
        create_common_router(
            stats_service,
            lottery_service,
            render_pool,
            font_manager,
            scheduler,
            owner_ids=config.owner_ids,
        )
    )
    dp.include_router(
        create_stats_router(stats_service, render_pool, font_manager, scheduler)
    )
    dp.include_router(create_profile_router(stats_service, points_repo, lottery_repo))
    dp.include_router(create_acg_router(acg_repo, acg_service, scheduler))
    dp.include_router(
        create_lottery_router(
            lottery_service, throttler, scheduler, config.default_timezone
        )
    )
    dp.include_router(
        create_quote_router(
            quote_buffer,
            avatar_cache,
            render_pool,
            font_manager,
            stats_repo=stats_repo,
            quotes_repo=quotes_repo,
        )
    )
    dp.include_router(create_userinfo_router(stats_repo))
    dp.include_router(create_keyword_lottery_router(lottery_service, throttler, scheduler))
    dp.include_router(create_collector_router(quote_buffer))

    scheduler.start()
    resources.callback(scheduler.shutdown)
    resources.callback(throttler.cancel_all)
    restored = await scheduler.restore_all_jobs()
    try:
        await bot.set_my_commands(
            build_group_commands(),
            scope=BotCommandScopeDefault(),
        )
        await bot.set_my_commands(
            build_private_commands(),
            scope=BotCommandScopeAllPrivateChats(),
        )
        await bot.set_my_commands(
            build_group_commands(),
            scope=BotCommandScopeAllGroupChats(),
        )
    except Exception as exc:
        logger.warning("注册 Bot 命令菜单失败（不影响运行）: %s", exc)
    logger.info("RoxySparkBot 启动完成，恢复任务统计: %s", restored)

    try:
        await dp.start_polling(
            bot, allowed_updates=dp.resolve_used_update_types(), close_bot_session=False
        )
    finally:
        logger.info("正在优雅关闭 RoxySparkBot...")


def main() -> None:
    try:
        asyncio.run(run_bot())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
