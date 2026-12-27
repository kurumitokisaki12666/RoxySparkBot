from __future__ import annotations

import html
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from bot.db.stats_repo import RankEntry, StatsRepo
from bot.services.tokenizer import Tokenizer

PERIOD_LABELS = {
    "today": "今日",
    "24h": "近24小时",
    "week": "本周",
    "month": "本月",
    "all": "90天累计",
}

DECAY_HALF_LIFE_DAYS: dict[str, float] = {
    "week": 3.0,
    "month": 7.0,
    "all": 30.0,
}

RISING_MIN_TODAY_FREQ = 3
RISING_MIN_RATIO = 1.5
TODAY_PREFERRED_MIN_FREQ = 2
TODAY_MIN_WORDS_BEFORE_RELAX = 8
MAX_CAPTION_UTF16 = 1020


@dataclass(frozen=True)
class RisingWord:
    word: str
    today_freq: int
    baseline_avg: float
    is_new: bool
    pct_increase: int | None
    score: float


@dataclass(frozen=True)
class UserProfile:
    user_id: int
    chat_id: int
    today_msgs: int
    week_msgs: int
    total_msgs: int
    week_rank: int | None
    week_total_users: int
    all_rank: int | None
    all_total_users: int
    active_streak: int


def compute_active_streak(active_dates_desc: list[str], today: date) -> int:
    """计算连续活跃天数：若今日未发言但昨日已发言，则保留截至昨日的连续天数。"""
    if not active_dates_desc:
        return 0
    date_set = set(active_dates_desc)
    if today.isoformat() in date_set:
        cursor = today
    elif (today - timedelta(days=1)).isoformat() in date_set:
        cursor = today - timedelta(days=1)
    else:
        return 0
    streak = 0
    while cursor.isoformat() in date_set:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def apply_time_decay(
    rows: list[tuple[str, str, int]],
    today: date,
    half_life_days: float,
    extra_stops: set[str] | None = None,
) -> dict[str, float]:
    """按天指数衰减词频权重（只影响展示权重，不修改数据库原始计数）。"""
    weights: dict[str, float] = {}
    stops = extra_stops or set()
    for stat_date_str, word, freq in rows:
        if freq <= 0 or word in stops:
            continue
        try:
            d = date.fromisoformat(stat_date_str)
            age_days = max(0, (today - d).days)
        except ValueError:
            age_days = 0
        w = float(freq) * math.pow(0.5, age_days / half_life_days)
        weights[word] = weights.get(word, 0.0) + w
    return dict(sorted(weights.items(), key=lambda kv: (-kv[1], kv[0])))


class StatsService:
    """群发言统计、排行榜格式化、词云数据查询与活跃门槛服务。"""

    def __init__(
        self,
        repo: StatsRepo,
        tokenizer: Tokenizer,
        default_timezone: str = "Asia/Shanghai",
    ) -> None:
        self.repo = repo
        self.tokenizer = tokenizer
        self.default_timezone = default_timezone

    def _get_tz(self, tz_name: str | None = None) -> ZoneInfo:
        try:
            return ZoneInfo(tz_name or self.default_timezone)
        except Exception:
            return ZoneInfo("Asia/Shanghai")

    def get_hour_range_24h(self, now: datetime | None = None) -> tuple[str, str]:
        """返回近 24 小时滚动窗口的 UTC 小时闭区间 [start_hour, end_hour]。"""
        current_utc = now.astimezone(timezone.utc) if now else datetime.now(timezone.utc)
        start_utc = current_utc - timedelta(hours=23)
        return start_utc.strftime("%Y-%m-%dT%H"), current_utc.strftime("%Y-%m-%dT%H")

    def get_date_range(
        self,
        period: str,
        now: datetime | None = None,
        tz_name: str | None = None,
    ) -> tuple[str | None, str | None]:
        tz = self._get_tz(tz_name)
        current = now.astimezone(tz) if now else datetime.now(tz)
        today = current.date()

        if period == "today":
            d = today.isoformat()
            return d, d
        if period == "week":
            start = today - timedelta(days=today.weekday())
            return start.isoformat(), today.isoformat()
        if period == "month":
            start = today.replace(day=1)
            return start.isoformat(), today.isoformat()
        if period == "all":
            # 与 90 天词频保留期严格一致
            start = today - timedelta(days=89)
            return start.isoformat(), today.isoformat()
        return None, None

    async def record_text_message(
        self,
        *,
        chat_id: int,
        user_id: int,
        display_name: str,
        username: str,
        text: str | None,
        now: datetime | None = None,
    ) -> bool:
        """采集一条群文本消息；只持久化计数与聚合词频，不保存原文。"""
        if not self.tokenizer.is_eligible_message(text):
            return False
        assert text is not None
        tz = self._get_tz()
        current = now.astimezone(tz) if now else datetime.now(tz)
        stat_date = current.date().isoformat()
        stat_hour = current.astimezone(timezone.utc).strftime("%Y-%m-%dT%H")
        extra_stops = await self.repo.list_chat_stopwords(chat_id)
        words = [
            w for w in self.tokenizer.tokenize(text) if w not in extra_stops
        ]
        await self.repo.record_message(
            chat_id=chat_id,
            user_id=user_id,
            display_name=display_name[:64],
            username=username[:64],
            stat_date=stat_date,
            words=words,
            stat_hour=stat_hour,
        )
        return True

    async def record_group_activity(
        self,
        *,
        chat_id: int,
        user_id: int,
        display_name: str,
        username: str,
        text: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """采集群内任意非命令发言（含短句、图片、贴纸等）计入活跃榜；词频仅对有效文本分词。"""
        stripped = (text or "").strip()
        if stripped.startswith("/"):
            return False
        tz = self._get_tz()
        current = now.astimezone(tz) if now else datetime.now(tz)
        stat_date = current.date().isoformat()
        stat_hour = current.astimezone(timezone.utc).strftime("%Y-%m-%dT%H")
        words: list[str] = []
        if self.tokenizer.is_eligible_message(stripped):
            extra_stops = await self.repo.list_chat_stopwords(chat_id)
            words = [w for w in self.tokenizer.tokenize(stripped) if w not in extra_stops]
        await self.repo.record_message(
            chat_id=chat_id,
            user_id=user_id,
            display_name=display_name[:64],
            username=username[:64],
            stat_date=stat_date,
            words=words,
            stat_hour=stat_hour,
        )
        return True

    async def get_ranking(
        self,
        chat_id: int,
        period: str = "today",
        limit: int = 15,
        now: datetime | None = None,
    ) -> tuple[list[RankEntry], int]:
        if period == "24h":
            sh, eh = self.get_hour_range_24h(now=now)
            return await self.repo.get_hourly_ranking(chat_id, sh, eh, limit=limit)
        start_date, end_date = self.get_date_range(period, now=now)
        return await self.repo.get_ranking(chat_id, start_date, end_date, limit=limit)

    async def format_ranking_html(
        self,
        chat_id: int,
        period: str = "today",
        chat_title: str = "",
        limit: int = 15,
        now: datetime | None = None,
    ) -> str:
        label = PERIOD_LABELS.get(period, "今日")
        entries, total = await self.get_ranking(chat_id, period, limit=limit, now=now)
        title_part = f" · {html.escape(chat_title)}" if chat_title else ""
        header = f"📊 <b>{label}发言排行榜</b>{title_part}\n"

        if not entries or total == 0:
            return header + "\n暂无符合统计条件的发言记录，大家快来说话吧 ✨"

        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        lines = [header, f"共统计有效发言 <b>{total}</b> 条：\n"]
        for idx, item in enumerate(entries, start=1):
            prefix = medals.get(idx, f"{idx}.")
            ratio = (item.msg_count / total) * 100
            safe_name = html.escape(item.display_name)
            lines.append(
                f"{prefix} <b>{safe_name}</b> — {item.msg_count} 条 ({ratio:.1f}%)"
            )
        return "\n".join(lines)

    async def get_rising_words(
        self,
        chat_id: int,
        *,
        now: datetime | None = None,
        tz_name: str | None = None,
        extra_stops: set[str] | None = None,
        limit: int = 5,
        min_today_freq: int = RISING_MIN_TODAY_FREQ,
    ) -> list[RisingWord]:
        """计算今日新热 Top N：今日词频 vs 前 7 天日均增幅排序，设最低频次门槛防噪声。"""
        tz = self._get_tz(tz_name)
        current = now.astimezone(tz) if now else datetime.now(tz)
        today = current.date()
        today_str = today.isoformat()
        prev_start = (today - timedelta(days=7)).isoformat()
        prev_end = (today - timedelta(days=1)).isoformat()

        stops = extra_stops if extra_stops is not None else await self.repo.list_chat_stopwords(chat_id)
        today_freqs = await self.repo.get_word_frequencies(
            chat_id, today_str, today_str, limit=200
        )
        prev_freqs = await self.repo.get_word_frequencies(
            chat_id, prev_start, prev_end, limit=500
        )

        rising: list[RisingWord] = []
        for word, t_freq in today_freqs.items():
            if word in stops or t_freq < min_today_freq:
                continue
            baseline = prev_freqs.get(word, 0) / 7.0
            if baseline == 0:
                score = (t_freq - 0.0) / 0.5
                rising.append(RisingWord(word, t_freq, 0.0, True, None, score))
            elif t_freq > baseline * RISING_MIN_RATIO:
                pct = int(round(((t_freq - baseline) / baseline) * 100))
                score = (t_freq - baseline) / (baseline + 0.5)
                rising.append(RisingWord(word, t_freq, baseline, False, pct, score))

        rising.sort(key=lambda item: (-item.score, -item.today_freq, item.word))
        return rising[:limit]

    async def get_wordcloud_data(
        self,
        chat_id: int,
        period: str = "today",
        limit: int = 150,
        now: datetime | None = None,
        tz_name: str | None = None,
    ) -> tuple[dict[str, float | int], list[tuple[str, float | int]], str]:
        tz = self._get_tz(tz_name)
        current = now.astimezone(tz) if now else datetime.now(tz)
        today = current.date()
        label = PERIOD_LABELS.get(period, "今日")
        extra_stops = await self.repo.list_chat_stopwords(chat_id)

        if period == "24h":
            sh, eh = self.get_hour_range_24h(now=current)
            raw = await self.repo.get_hourly_word_frequencies(chat_id, sh, eh, limit=limit)
            if extra_stops:
                raw = {k: v for k, v in raw.items() if k not in extra_stops}
            top10 = list(raw.items())[:10]
            return raw, top10, label

        start_date, end_date = self.get_date_range(period, now=current, tz_name=tz_name)
        half_life = DECAY_HALF_LIFE_DAYS.get(period)

        if half_life is not None:
            rows = await self.repo.get_word_frequencies_by_date(chat_id, start_date, end_date)
            decayed = apply_time_decay(rows, today, half_life, extra_stops=extra_stops)
            limited = dict(list(decayed.items())[:limit])
            top10 = [(w, round(v, 1)) for w, v in list(limited.items())[:10]]
            return limited, top10, label

        # today: 不衰减，优先 freq>=2，词量不足时自动放宽到 >=1
        freqs = await self.repo.get_word_frequencies(
            chat_id, start_date, end_date, limit=limit
        )
        if extra_stops:
            freqs = {k: v for k, v in freqs.items() if k not in extra_stops}
        filtered = {k: v for k, v in freqs.items() if v >= TODAY_PREFERRED_MIN_FREQ}
        if len(filtered) >= TODAY_MIN_WORDS_BEFORE_RELAX:
            freqs = filtered
        top10 = list(freqs.items())[:10]
        return freqs, top10, label

    async def get_trend_data(
        self,
        chat_id: int,
        *,
        now: datetime | None = None,
        tz_name: str | None = None,
    ) -> tuple[list[tuple[str, int]], list[int] | None, int]:
        """返回 (近7天每日统计 [(MM-DD, count)], 24小时本地分布列表或None, 近7天总发言)。"""
        tz = self._get_tz(tz_name)
        current = now.astimezone(tz) if now else datetime.now(tz)
        today = current.date()
        start_date = today - timedelta(days=6)

        totals_map = await self.repo.get_daily_totals(
            chat_id, start_date.isoformat(), today.isoformat()
        )
        daily_7d: list[tuple[str, int]] = []
        total_7d = 0
        for offset in range(7):
            d = start_date + timedelta(days=offset)
            cnt = totals_map.get(d.isoformat(), 0)
            daily_7d.append((d.strftime("%m-%d"), cnt))
            total_7d += cnt

        current_utc = current.astimezone(timezone.utc)
        start_hour_utc = (current_utc - timedelta(hours=24 * 7 - 1)).strftime("%Y-%m-%dT%H")
        hourly_map = await self.repo.get_hourly_totals(chat_id, start_hour_utc)
        if not hourly_map or sum(hourly_map.values()) == 0:
            return daily_7d, None, total_7d

        buckets = [0] * 24
        for hour_key, cnt in hourly_map.items():
            try:
                dt_utc = datetime.strptime(hour_key, "%Y-%m-%dT%H").replace(tzinfo=timezone.utc)
                local_h = dt_utc.astimezone(tz).hour
                buckets[local_h] += cnt
            except ValueError:
                continue
        return daily_7d, (buckets if sum(buckets) > 0 else None), total_7d

    async def get_user_profile(
        self,
        chat_id: int,
        user_id: int,
        *,
        now: datetime | None = None,
        tz_name: str | None = None,
    ) -> UserProfile:
        tz = self._get_tz(tz_name)
        current = now.astimezone(tz) if now else datetime.now(tz)
        today = current.date()
        t_str = today.isoformat()
        w_start, w_end = self.get_date_range("week", now=current, tz_name=tz_name)
        assert w_start is not None and w_end is not None

        today_msgs = await self.repo.get_user_msg_count(chat_id, user_id, t_str, t_str)
        week_msgs = await self.repo.get_user_msg_count(chat_id, user_id, w_start, w_end)
        total_msgs = await self.repo.get_user_total_msg_count(chat_id, user_id)
        week_rank, week_total = await self.repo.get_user_rank(chat_id, user_id, w_start, w_end)
        all_rank, all_total = await self.repo.get_user_rank(chat_id, user_id, None, None)
        active_dates = await self.repo.get_user_active_dates(chat_id, user_id, limit=365)
        streak = compute_active_streak(active_dates, today)

        return UserProfile(
            user_id=user_id,
            chat_id=chat_id,
            today_msgs=today_msgs,
            week_msgs=week_msgs,
            total_msgs=total_msgs,
            week_rank=week_rank,
            week_total_users=week_total,
            all_rank=all_rank,
            all_total_users=all_total,
            active_streak=streak,
        )

    @staticmethod
    def format_wordcloud_caption(
        top10: list[tuple[str, int | float]],
        period_label: str,
        chat_title: str = "",
    ) -> str:
        title_part = f" · {html.escape(chat_title)}" if chat_title else ""
        lines = [f"☁️ <b>{period_label}高频词云</b>{title_part}", "", "🔥 <b>Top 10 热词：</b>"]
        for idx, (word, count) in enumerate(top10, start=1):
            lines.append(f"{idx}. <code>{html.escape(word)}</code> ({count})")
        return "\n".join(lines)

    async def format_wordcloud_report_caption(
        self,
        chat_id: int,
        period: str = "today",
        top_n: int = 10,
        now: datetime | None = None,
        tz_name: str | None = None,
        badge_summary_line: str = "",
    ) -> str:
        """构建 RoxySparkBot 词云 + 活跃榜 + 新热词合并配文（支持今日/近24h/本周/本月/90天累计）。"""
        tz = self._get_tz(tz_name)
        current = now.astimezone(tz) if now else datetime.now(tz)
        mm_dd = current.strftime("%m-%d")
        hh_mm = current.strftime("%H:%M")

        if period == "24h":
            sh, eh = self.get_hour_range_24h(now=current)
            user_count, total_msgs = await self.repo.get_hourly_period_summary(chat_id, sh, eh)
            entries, _ = await self.repo.get_hourly_ranking(chat_id, sh, eh, limit=top_n)
            title_line = "🫧 <b>RoxySparkBot · 近24小时热词与活跃榜</b>"
            scope_note = "滚动近 24 小时按小时统计，未做衰减（升级前旧记录不回溯）"
            period_word = "近24小时"
        elif period == "week":
            start_date, end_date = self.get_date_range(period, now=current, tz_name=tz_name)
            user_count, total_msgs = await self.repo.get_period_summary(chat_id, start_date, end_date)
            entries, _ = await self.repo.get_ranking(chat_id, start_date, end_date, limit=top_n)
            title_line = f"🫧 <b>RoxySparkBot · 本周热词与活跃榜</b>（{start_date} ~ {mm_dd}）"
            scope_note = "周榜每周一重算 · 词云已按时间衰减（半衰期 3 天），原始计数不变"
            period_word = "本周"
        elif period == "month":
            start_date, end_date = self.get_date_range(period, now=current, tz_name=tz_name)
            user_count, total_msgs = await self.repo.get_period_summary(chat_id, start_date, end_date)
            entries, _ = await self.repo.get_ranking(chat_id, start_date, end_date, limit=top_n)
            title_line = f"🫧 <b>RoxySparkBot · 本月热词与活跃榜</b>（{current.strftime('%Y-%m')}）"
            scope_note = "月榜每月 1 日重算 · 词云已按时间衰减（半衰期 7 天），原始计数不变"
            period_word = "本月"
        elif period == "all":
            start_date, end_date = self.get_date_range(period, now=current, tz_name=tz_name)
            user_count, total_msgs = await self.repo.get_period_summary(chat_id, start_date, end_date)
            entries, _ = await self.repo.get_ranking(chat_id, start_date, end_date, limit=top_n)
            title_line = "🫧 <b>RoxySparkBot · 90天累计热词与活跃榜</b>"
            scope_note = "口径：近 90 天累计 · 词云已按时间衰减（半衰期 30 天），原始计数不变"
            period_word = "90天累计"
        else:
            start_date, end_date = self.get_date_range("today", now=current, tz_name=tz_name)
            user_count, total_msgs = await self.repo.get_period_summary(chat_id, start_date, end_date)
            entries, _ = await self.repo.get_ranking(chat_id, start_date, end_date, limit=top_n)
            title_line = f"🫧 <b>RoxySparkBot · 今日热词与活跃榜</b>（{mm_dd}）"
            scope_note = "今日未衰减 · 周榜每周一重算 · 月榜每月 1 日重算"
            period_word = "今日"

        lines = [
            title_line,
            f"⏱ 统计截至 {hh_mm} · {period_word}共 <b>{user_count}</b> 位群友发出 <b>{total_msgs}</b> 条消息",
        ]

        # 今日新热 Top 5（仅今日展示，无新热词时整段隐藏不占位）
        if period == "today":
            rising = await self.get_rising_words(chat_id, now=current, tz_name=tz_name, limit=5)
            if rising:
                tags: list[str] = []
                for rw in rising:
                    safe_w = html.escape(rw.word)
                    if rw.is_new:
                        tags.append(f"<code>{safe_w}</code>(新·{rw.today_freq})")
                    else:
                        tags.append(f"<code>{safe_w}</code>(+{rw.pct_increase}%)")
                lines.append("📈 <b>今日新热</b>：" + " · ".join(tags))

        if entries and total_msgs > 0:
            medals = {1: "🥇", 2: "🥈", 3: "🥉"}
            lines.extend(["", f"🏆 <b>{period_word}活跃榜 Top {len(entries)}</b>"])
            for idx, item in enumerate(entries, start=1):
                badge = medals.get(idx, f"{idx}.")
                ratio = (item.msg_count / total_msgs) * 100
                safe_name = html.escape(item.display_name)
                lines.append(
                    f"{badge} <b>{safe_name}</b> · {item.msg_count} 条 ({ratio:.1f}%)"
                )
        else:
            empty_msg = (
                "暂无近 24 小时记录（按小时统计自本次升级后累计），可先切换今日或本周 ✨"
                if period == "24h"
                else "暂无符合统计条件的发言记录，大家快来说话吧 ✨"
            )
            lines.append(f"\n{empty_msg}")

        if badge_summary_line and period == "week":
            lines.extend(["", badge_summary_line])

        lines.extend(["", f"✨ <i>{scope_note}</i>"])
        text = "\n".join(lines)
        # 严格控制在 Telegram 图文配文 1024 UTF-16 字符上限内
        if len(text.encode("utf-16-le")) // 2 > MAX_CAPTION_UTF16:
            # 裁剪尾行保持安全
            while len(lines) > 4 and len("\n".join(lines).encode("utf-16-le")) // 2 > MAX_CAPTION_UTF16:
                lines.pop(-2)
            text = "\n".join(lines)
        return text

    async def get_user_recent_msg_count(
        self,
        chat_id: int,
        user_id: int,
        days: int,
        now: datetime | None = None,
    ) -> int:
        tz = self._get_tz()
        current = now.astimezone(tz) if now else datetime.now(tz)
        today = current.date()
        start = today - timedelta(days=max(0, days - 1))
        return await self.repo.get_user_msg_count(
            chat_id=chat_id,
            user_id=user_id,
            start_date=start.isoformat(),
            end_date=today.isoformat(),
        )

    async def cleanup_expired_words(
        self, retention_days: int = 90, now: datetime | None = None
    ) -> int:
        tz = self._get_tz()
        current = now.astimezone(tz) if now else datetime.now(tz)
        cutoff = (current.date() - timedelta(days=retention_days)).isoformat()
        return await self.repo.cleanup_old_words(cutoff)

    async def cleanup_expired_hourly(
        self,
        word_retention_hours: int = 72,
        stats_retention_hours: int = 336,
        now: datetime | None = None,
    ) -> tuple[int, int]:
        current_utc = now.astimezone(timezone.utc) if now else datetime.now(timezone.utc)
        word_cutoff = (current_utc - timedelta(hours=word_retention_hours)).strftime("%Y-%m-%dT%H")
        stats_cutoff = (current_utc - timedelta(hours=stats_retention_hours)).strftime("%Y-%m-%dT%H")
        return await self.repo.cleanup_old_hourly(word_cutoff, stats_cutoff)
