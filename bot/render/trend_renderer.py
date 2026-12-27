from __future__ import annotations

import io
from collections.abc import Sequence

from PIL import Image, ImageDraw

from bot.render.fonts import FontManager

# 与词云配色一脉相承的清新浅底蓝绿紫调色板
BG_COLOR = "#FFFFFF"
PANEL_BG = "#F6F8FA"
GRID_COLOR = "#E2E8F0"
TEXT_PRIMARY = "#1E293B"
TEXT_MUTED = "#64748B"
ACCENT_DAILY = "#2A788E"
ACCENT_DAILY_TODAY = "#22A884"
ACCENT_HOURLY = "#414487"
ACCENT_HOURLY_PEAK = "#7AD151"


def render_trend_chart_png(
    *,
    daily_7d: Sequence[tuple[str, int]],
    hourly_24h: Sequence[int] | None,
    font_manager: FontManager,
    title: str = "本群活跃趋势",
    subtitle: str = "",
    width: int = 1080,
    height: int = 680,
) -> bytes:
    """纯 Pillow 绘制近 7 天发言柱状图 + 24 小时活跃分布卡片（PNG）。"""
    img = Image.new("RGB", (width, height), BG_COLOR)
    draw = ImageDraw.Draw(img)

    title_font = font_manager.get_bold(32)
    subtitle_font = font_manager.get_regular(18)
    section_font = font_manager.get_bold(22)
    label_font = font_manager.get_regular(16)
    value_font = font_manager.get_bold(16)
    small_font = font_manager.get_regular(14)

    # 顶部标题区
    draw.text((48, 28), title[:32], fill=TEXT_PRIMARY, font=title_font)
    if subtitle:
        draw.text((48, 70), subtitle[:64], fill=TEXT_MUTED, font=subtitle_font)

    # 面板 1：近 7 天发言柱状图
    p1_box = (40, 112, width - 40, 382)
    draw.rounded_rectangle(p1_box, radius=16, fill=PANEL_BG, outline=GRID_COLOR, width=1)
    draw.text((64, 128), "近 7 天每日发言量", fill=TEXT_PRIMARY, font=section_font)

    daily_list = list(daily_7d)
    if daily_list:
        max_d = max((cnt for _, cnt in daily_list), default=0)
        chart_left = 78
        chart_right = width - 78
        chart_top = 180
        chart_bottom = 330
        chart_h = chart_bottom - chart_top
        n = len(daily_list)
        slot_w = (chart_right - chart_left) / max(1, n)
        bar_w = max(28, int(slot_w * 0.52))

        for frac in (0.0, 0.5, 1.0):
            y = int(chart_bottom - chart_h * frac)
            draw.line((chart_left, y, chart_right, y), fill=GRID_COLOR, width=1)

        if max_d == 0:
            msg = "近 7 天暂无发言记录"
            bbox = draw.textbbox((0, 0), msg, font=label_font)
            tw = bbox[2] - bbox[0]
            draw.text(
                ((chart_left + chart_right - tw) // 2, chart_top + chart_h // 2 - 10),
                msg,
                fill=TEXT_MUTED,
                font=label_font,
            )
        else:
            for idx, (label, cnt) in enumerate(daily_list):
                cx = chart_left + slot_w * (idx + 0.5)
                x0 = int(cx - bar_w / 2)
                x1 = int(cx + bar_w / 2)
                bh = int((cnt / max_d) * chart_h) if cnt > 0 else 0
                y0 = chart_bottom - bh
                color = ACCENT_DAILY_TODAY if idx == n - 1 else ACCENT_DAILY
                if bh > 0:
                    draw.rounded_rectangle((x0, y0, x1, chart_bottom), radius=8, fill=color)
                val_text = str(cnt)
                vb = draw.textbbox((0, 0), val_text, font=value_font)
                vw = vb[2] - vb[0]
                draw.text((int(cx - vw / 2), max(chart_top - 22, y0 - 22)), val_text, fill=TEXT_PRIMARY, font=value_font)

                lb = draw.textbbox((0, 0), label, font=label_font)
                lw = lb[2] - lb[0]
                draw.text((int(cx - lw / 2), chart_bottom + 10), label, fill=TEXT_MUTED, font=label_font)

    # 面板 2：24 小时活跃分布
    p2_box = (40, 402, width - 40, 646)
    draw.rounded_rectangle(p2_box, radius=16, fill=PANEL_BG, outline=GRID_COLOR, width=1)
    draw.text((64, 418), "24 小时活跃时段分布（按本地时区）", fill=TEXT_PRIMARY, font=section_font)

    hours = list(hourly_24h) if hourly_24h is not None else []
    has_hourly_data = len(hours) == 24 and sum(hours) > 0
    chart_left = 68
    chart_right = width - 68
    chart_top = 468
    chart_bottom = 596
    chart_h = chart_bottom - chart_top

    if not has_hourly_data:
        msg = "未知 / 暂无分小时活跃数据（升级前旧记录未按小时统计，不作估算）"
        bbox = draw.textbbox((0, 0), msg, font=label_font)
        tw = bbox[2] - bbox[0]
        draw.text(
            ((width - tw) // 2, chart_top + chart_h // 2 - 10),
            msg,
            fill=TEXT_MUTED,
            font=label_font,
        )
    else:
        max_h = max(hours)
        slot_w = (chart_right - chart_left) / 24.0
        bar_w = max(12, int(slot_w * 0.68))
        peak_val = max_h
        for frac in (0.0, 0.5, 1.0):
            y = int(chart_bottom - chart_h * frac)
            draw.line((chart_left, y, chart_right, y), fill=GRID_COLOR, width=1)

        for h in range(24):
            cnt = hours[h]
            cx = chart_left + slot_w * (h + 0.5)
            x0 = int(cx - bar_w / 2)
            x1 = int(cx + bar_w / 2)
            bh = int((cnt / max_h) * chart_h) if cnt > 0 else 0
            y0 = chart_bottom - bh
            color = ACCENT_HOURLY_PEAK if cnt == peak_val and cnt > 0 else ACCENT_HOURLY
            if bh > 0:
                draw.rounded_rectangle((x0, y0, x1, chart_bottom), radius=5, fill=color)
            if h % 2 == 0 or h == 23:
                hl = f"{h:02d}"
                hb = draw.textbbox((0, 0), hl, font=small_font)
                hw = hb[2] - hb[0]
                draw.text((int(cx - hw / 2), chart_bottom + 10), hl, fill=TEXT_MUTED, font=small_font)

        peak_hours = [f"{h:02d}:00" for h, v in enumerate(hours) if v == peak_val]
        peak_note = f"高峰时段：{', '.join(peak_hours[:3])}（共 {peak_val} 条）"
        pb = draw.textbbox((0, 0), peak_note, font=small_font)
        draw.text((width - 64 - (pb[2] - pb[0]), 423), peak_note, fill=TEXT_MUTED, font=small_font)

    draw.text(
        (48, 653),
        "RoxySparkBot · 仅聚合计数，不保存聊天原文",
        fill=TEXT_MUTED,
        font=small_font,
    )

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    data = buf.getvalue()
    img.close()
    buf.close()
    return data
