from __future__ import annotations

import hashlib
import io
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

from aiogram.enums import ChatMemberStatus, ChatType
from PIL import Image

from bot.db import Database, LotteryRepo, PointsRepo, QuotesRepo, StatsRepo
from bot.handlers.lottery import create_keyword_lottery_router
from bot.handlers.profile import build_me_card_html
from bot.render import (
    FontManager,
    derive_layout_seed,
    render_trend_chart_png,
    render_wordcloud_png,
)
from bot.services.badges_service import compute_user_badges
from bot.services.lottery_service import (
    ButtonRefreshThrottler,
    LotteryService,
    compute_ticket,
    generate_fair_seed,
)
from bot.services.stats_service import (
    StatsService,
    apply_time_decay,
    compute_active_streak,
)
from bot.services.tokenizer import Tokenizer


async def test_legacy_v010_sqlite_migrates_idempotently_without_data_loss(tmp_path: Path):
    db_path = tmp_path / "legacy_v010.db"
    # 模拟真实的 v0.1.0 旧库表结构与存量数据
    with sqlite3.connect(db_path) as conn:
        conn.executescript("""
            CREATE TABLE chat_settings (
                chat_id INTEGER PRIMARY KEY,
                chat_title TEXT NOT NULL DEFAULT '',
                timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
                wc_schedule_type TEXT NOT NULL DEFAULT 'off',
                wc_schedule_hour INTEGER NOT NULL DEFAULT 22,
                wc_schedule_minute INTEGER NOT NULL DEFAULT 0,
                wc_schedule_weekday INTEGER NOT NULL DEFAULT 6,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE user_daily_stats (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                stat_date TEXT NOT NULL,
                display_name TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                msg_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id, stat_date)
            );
            CREATE TABLE chat_daily_words (
                chat_id INTEGER NOT NULL,
                stat_date TEXT NOT NULL,
                word TEXT NOT NULL,
                freq INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, stat_date, word)
            );
            CREATE TABLE lotteries (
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
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                drawn_at TEXT
            );
            INSERT INTO chat_settings (chat_id, chat_title, wc_schedule_type) VALUES (-1001, '老群', 'daily');
            INSERT INTO user_daily_stats VALUES (-1001, 42, '2026-12-20', '老群友', 'olduser', 12);
            INSERT INTO chat_daily_words VALUES (-1001, '2026-12-20', '老热词', 8);
            INSERT INTO lotteries (chat_id, creator_id, prize_title, winner_count, status)
                VALUES (-1001, 1, '存量抽奖', 1, 'active');
        """)

    # 第一次升级启动
    db = Database(db_path)
    await db.connect()
    stats_repo = StatsRepo(db)
    lot_repo = LotteryRepo(db)
    assert await stats_repo.get_user_total_msg_count(-1001, 42) == 12
    assert await stats_repo.get_word_frequencies(-1001) == {"老热词": 8}
    flags = await stats_repo.get_chat_flags(-1001)
    assert flags["quote_archive_enabled"] is False  # 默认关
    assert flags["points_enabled"] is True
    assert flags["badges_enabled"] is True

    # 存量抽奖 seed 为 None，仍可正常开奖
    legacy_lot = await lot_repo.get_lottery(1)
    assert legacy_lot is not None and legacy_lot.seed_hash is None
    await lot_repo.add_participant(legacy_lot.id, 42, "老群友")
    lot_svc = LotteryService(lot_repo, StatsService(stats_repo, Tokenizer()))
    draw = await lot_svc.draw_lottery(legacy_lot.id)
    assert draw.executed is True and draw.winners[0].user_id == 42
    await db.close()

    # 第二次启动验证迁移幂等
    db2 = Database(db_path)
    await db2.connect()
    stats_repo2 = StatsRepo(db2)
    assert await stats_repo2.get_user_total_msg_count(-1001, 42) == 12
    await db2.close()


async def test_phase1_decay_24h_window_rising_words_and_today_relax(stats_repo: StatsRepo):
    tz = ZoneInfo("Asia/Shanghai")
    svc = StatsService(stats_repo, Tokenizer(), default_timezone="Asia/Shanghai")
    today = datetime(2026, 12, 27, 15, 0, tzinfo=tz)

    # 衰减公式验证：半衰期 3 天，3 天前的权重应恰好减半，原始计数不变
    weights = apply_time_decay(
        [("2026-12-27", "今日词", 10), ("2026-12-24", "三天前", 10)],
        today.date(),
        half_life_days=3.0,
    )
    assert abs(weights["今日词"] - 10.0) < 1e-6
    assert abs(weights["三天前"] - 5.0) < 1e-6

    # 写入 24h 内与 25h 前的小时数据
    await stats_repo.record_message(
        -1002, 1, "A", "", "2026-12-26", ["昨日旧词"],
        stat_hour=(today.astimezone(timezone.utc) - timedelta(hours=25)).strftime("%Y-%m-%dT%H"),
    )
    await stats_repo.record_message(
        -1002, 1, "A", "", "2026-12-27", ["近期热词", "近期热词"],
        stat_hour=(today.astimezone(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H"),
    )
    h_freqs, _, label = await svc.get_wordcloud_data(-1002, "24h", now=today)
    assert label == "近24小时"
    assert "近期热词" in h_freqs and "昨日旧词" not in h_freqs

    # 原始 DB 计数不被衰减修改
    raw = await stats_repo.get_word_frequencies(-1002, "2026-12-27", "2026-12-27")
    assert raw["近期热词"] == 2

    # 今日新热：频次 >= 3 且高于前 7 天日均 1.5 倍
    for d_off in range(1, 8):
        d = (today.date() - timedelta(days=d_off)).isoformat()
        await stats_repo.record_message(-1002, 1, "A", "", d, ["常驻词"] * 5)
    await stats_repo.record_message(-1002, 1, "A", "", "2026-12-27", ["常驻词"] * 5 + ["突发梗"] * 4 + ["低频噪"] * 2)
    rising = await svc.get_rising_words(-1002, now=today)
    assert [r.word for r in rising] == ["突发梗"]

    # 无新热词时整段隐藏不占位
    await stats_repo.record_message(-1003, 1, "A", "", "2026-12-27", ["单次词"])
    empty_rising_caption = await svc.format_wordcloud_report_caption(-1003, "today", now=today)
    assert "今日新热" not in empty_rising_caption

    # 今日 freq>=2 优先，词量不足 8 个时自动放宽到 >=1
    t_freqs, _, _ = await svc.get_wordcloud_data(-1003, "today", now=today)
    assert t_freqs == {"单次词": 1}

    # 词量 >= 8 个时保留 freq>=2 过滤低频噪声
    big_words = [f"热词{i}" for i in range(9) for _ in range(2)] + ["噪声词"]
    await stats_repo.record_message(-1004, 1, "A", "", "2026-12-27", big_words)
    filtered, _, _ = await svc.get_wordcloud_data(-1004, "today", now=today)
    assert "噪声词" not in filtered and len(filtered) == 9


def test_wordcloud_seed_stability_and_trend_renderer():
    fm = FontManager()
    assert derive_layout_seed(-1001, "2026-12-27") == derive_layout_seed(-1001, "2026-12-27")
    assert derive_layout_seed(-1001, "2026-12-27") != derive_layout_seed(-1001, "2026-12-28")
    assert derive_layout_seed(-1001, "2026-12-27") != derive_layout_seed(-1002, "2026-12-27")

    freqs = {f"关键词{i}": 30 - i for i in range(20)}
    png = render_wordcloud_png(freqs, fm, chat_id=-1001, date_str="2026-12-27")
    with Image.open(io.BytesIO(png)) as im:
        assert im.format == "PNG" and im.size == (1080, 1080)

    # 趋势图：有分小时数据 & 无分小时数据（旧库诚实提示）
    trend_with_h = render_trend_chart_png(
        daily_7d=[("12-21", 5), ("12-22", 12), ("12-23", 8), ("12-24", 19), ("12-25", 10), ("12-26", 15), ("12-27", 22)],
        hourly_24h=[1, 0, 0, 0, 0, 0, 2, 5, 8, 12, 10, 9, 14, 11, 8, 6, 9, 13, 17, 20, 18, 15, 7, 3],
        font_manager=fm,
        title="测试群活跃趋势",
        subtitle="近 7 天共 91 条发言",
    )
    trend_no_h = render_trend_chart_png(
        daily_7d=[("12-21", 5), ("12-22", 12), ("12-23", 8), ("12-24", 19), ("12-25", 10), ("12-26", 15), ("12-27", 22)],
        hourly_24h=None,
        font_manager=fm,
    )
    for blob in (trend_with_h, trend_no_h):
        with Image.open(io.BytesIO(blob)) as im:
            assert im.format == "PNG" and im.size == (1080, 680)


async def test_phase2_verifiable_fair_lottery_and_keyword_join(
    stats_repo: StatsRepo, lottery_repo: LotteryRepo
):
    stats_svc = StatsService(stats_repo, Tokenizer())
    lot_svc = LotteryService(lottery_repo, stats_svc)

    seed, seed_hash = generate_fair_seed()
    assert hashlib.sha256(seed.encode("utf-8")).hexdigest() == seed_hash

    lot = await lot_svc.create_lottery_with_seed(
        chat_id=-1005,
        creator_id=1,
        prize_title="公平测试奖品",
        winner_count=2,
        req_in_chat=False,
        join_keyword="冲鸭",
    )
    assert lot.seed_hash and lot.seed_secret
    assert hashlib.sha256(lot.seed_secret.encode("utf-8")).hexdigest() == lot.seed_hash

    # 开奖前卡片仅公示哈希，不得泄露种子
    active_card = lot_svc.format_card_html(lot, 0)
    assert lot.seed_hash in active_card
    assert lot.seed_secret not in active_card
    assert "冲鸭" in active_card

    # 模拟口令参与：首次回复 1 次，重复发送静默不刷屏
    router = create_keyword_lottery_router(
        lot_svc, ButtonRefreshThrottler(min_interval_sec=5.0), SimpleNamespace(cancel_lottery_job=lambda _: None)
    )
    on_kw = next(h.callback for h in router.message.handlers if h.callback.__name__ == "on_keyword_message")
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status=ChatMemberStatus.MEMBER)),
        edit_message_text=AsyncMock(),
    )
    replies: list[str] = []

    async def fake_reply(text: str, **kwargs):
        replies.append(text)

    msg = SimpleNamespace(
        chat=SimpleNamespace(id=-1005, type=ChatType.SUPERGROUP),
        from_user=SimpleNamespace(id=201, is_bot=False, full_name="小明", username="xm"),
        text="冲鸭",
        date=datetime.now(timezone.utc),
        reply=fake_reply,
    )
    await on_kw(msg, bot)
    await on_kw(msg, bot)  # 重复发送应静默
    assert len(replies) == 1 and "已通过口令报名" in replies[0]

    for uid in (202, 203, 204, 205):
        await lottery_repo.add_participant(lot.id, uid, f"群友{uid}")

    draw = await lot_svc.draw_lottery(lot.id)
    assert draw.executed and len(draw.winners) == 2

    # 独立复算验证：最小 SHA-256(seed:uid) 者必然中奖
    expected = sorted(
        [201, 202, 203, 204, 205],
        key=lambda uid: (compute_ticket(lot.seed_secret, uid), uid),
    )[:2]
    assert [w.user_id for w in draw.winners] == expected

    pages = lot_svc.format_announcement_pages(draw.lottery, draw.winners, draw.total_participants)
    assert lot.seed_secret in pages[-1] and lot.seed_hash in pages[-1]


async def test_phase3_points_checkin_badges_quotes_and_me_card(db: Database):
    stats_repo = StatsRepo(db)
    lot_repo = LotteryRepo(db)
    pts_repo = PointsRepo(db)
    quotes_repo = QuotesRepo(db)
    stats_svc = StatsService(stats_repo, Tokenizer())
    lot_svc = LotteryService(lot_repo, stats_svc, points_repo=pts_repo)

    # 1. 连续签到加成与重复签到拦截
    r1 = await pts_repo.checkin(chat_id=-1006, user_id=7, display_name="阿丽丝", username="", today_str="2026-12-25")
    r2_dup = await pts_repo.checkin(chat_id=-1006, user_id=7, display_name="阿丽丝", username="", today_str="2026-12-25")
    r3 = await pts_repo.checkin(chat_id=-1006, user_id=7, display_name="阿丽丝", username="", today_str="2026-12-26")
    assert r1.ok and r1.earned == 10 and r1.streak == 1
    assert r2_dup.already_checked_in is True
    assert r3.ok and r3.earned == 12 and r3.streak == 2 and r3.balance == 22

    # 2. 发言每日上限防刷（cap=2）
    assert await pts_repo.award_message_point(chat_id=-1006, user_id=7, display_name="阿丽丝", username="", today_str="2026-12-26", daily_cap=2) is True
    assert await pts_repo.award_message_point(chat_id=-1006, user_id=7, display_name="阿丽丝", username="", today_str="2026-12-26", daily_cap=2) is True
    assert await pts_repo.award_message_point(chat_id=-1006, user_id=7, display_name="阿丽丝", username="", today_str="2026-12-26", daily_cap=2) is False

    # 3. 积分消耗抽奖（原子扣减，余额不足拦截，重复参与不二次扣分）
    lot = await lot_svc.create_lottery_with_seed(
        chat_id=-1006, creator_id=1, prize_title="积分福利", winner_count=1,
        req_in_chat=False, req_min_points=10, cost_points=5,
    )
    poor = await lot_svc.join_lottery(lottery_id=lot.id, user_id=99, display_name="新人")
    assert poor.ok is False and "积分不足" in poor.message
    ok_join = await lot_svc.join_lottery(lottery_id=lot.id, user_id=7, display_name="阿丽丝")
    dup_join = await lot_svc.join_lottery(lottery_id=lot.id, user_id=7, display_name="阿丽丝")
    assert ok_join.ok is True and dup_join.already_joined is True
    after_pts = await pts_repo.get_user_points(-1006, 7)
    assert after_pts is not None and after_pts.points == 19  # 22 + 2 - 5

    # 4. 语录库默认关闭、评分切换、作者可删且不可删他人
    assert (await stats_repo.get_chat_flags(-1006))["quote_archive_enabled"] is False
    q = await quotes_repo.save_quote(chat_id=-1006, author_id=7, author_name="阿丽丝", creator_id=8, quote_text="名言<测试>&1")
    q1, _ = await quotes_repo.vote_quote(quote_id=q.id, user_id=8, vote=1)
    assert q1 is not None and q1.score == 1 and q1.up_count == 1
    q2, _ = await quotes_repo.vote_quote(quote_id=q.id, user_id=8, vote=1)  # 再次同票取消
    assert q2 is not None and q2.score == 0
    assert await quotes_repo.delete_by_author(-1006, author_id=8, quote_id=q.id) == 0  # 非作者不可删
    assert await quotes_repo.delete_by_author(-1006, author_id=7, quote_id=q.id) == 1  # 作者可删

    # 5. 连续活跃天数 & 徽章 & /me 个人卡（HTML 转义安全）
    assert compute_active_streak(["2026-12-26", "2026-12-25", "2026-12-23"], datetime(2026, 12, 27).date()) == 2
    badges = compute_user_badges(total_msgs=120, active_streak=7, win_count=1, checkin_streak=7)
    assert {"first_msg", "msg_100", "streak_7", "win_1", "sign_7"}.issubset({b.code for b in badges})

    await stats_repo.record_message(-1006, 7, "阿丽丝<x>", "", datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(), ["测试"])
    card = await build_me_card_html(
        stats_service=stats_svc, points_repo=pts_repo, lottery_repo=lot_repo,
        chat_id=-1006, user_id=7, display_name="阿丽丝<x>", chat_title="测试群&1",
    )
    assert "阿丽丝&lt;x&gt;" in card and "测试群&amp;1" in card and "不按个人维度持久化词频" in card
