from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Badge:
    code: str
    emoji: str
    name: str
    desc: str


def compute_user_badges(
    *,
    total_msgs: int = 0,
    active_streak: int = 0,
    win_count: int = 0,
    checkin_streak: int = 0,
    points_enabled: bool = True,
) -> list[Badge]:
    """根据已有聚合数据动态计算成就徽章（零额外表体积开销）。"""
    badges: list[Badge] = []

    if total_msgs >= 1:
        badges.append(Badge("first_msg", "🌱", "初来乍到", "累计发言 ≥ 1 条"))
    if total_msgs >= 100:
        badges.append(Badge("msg_100", "💬", "渐入佳境", "累计发言 ≥ 100 条"))
    if total_msgs >= 500:
        badges.append(Badge("msg_500", "🔥", "话痨达人", "累计发言 ≥ 500 条"))
    if total_msgs >= 2000:
        badges.append(Badge("msg_2000", "👑", "群聊传奇", "累计发言 ≥ 2000 条"))

    if active_streak >= 7:
        badges.append(Badge("streak_7", "📅", "坚持一周", "连续活跃 ≥ 7 天"))
    if active_streak >= 30:
        badges.append(Badge("streak_30", "🌙", "满月常驻", "连续活跃 ≥ 30 天"))

    if win_count >= 1:
        badges.append(Badge("win_1", "🍀", "欧皇降临", "群抽奖中奖 ≥ 1 次"))
    if win_count >= 3:
        badges.append(Badge("win_3", "🏆", "锦鲤附体", "群抽奖中奖 ≥ 3 次"))

    if points_enabled and checkin_streak >= 7:
        badges.append(Badge("sign_7", "✍️", "打卡达人", "连续签到 ≥ 7 天"))

    return badges
