from __future__ import annotations

import hashlib
import io
import random
from functools import lru_cache

import numpy as np
from PIL import Image
from wordcloud import WordCloud

from bot.render.fonts import FontManager

# 高对比度蓝绿紫黄配色（白底清晰锐利，贴合经典圆形热词云视觉）
PALETTE = [
    "#440154",
    "#482475",
    "#414487",
    "#355F8D",
    "#2A788E",
    "#21918C",
    "#22A884",
    "#44BF70",
    "#7AD151",
    "#9FD93A",
]

DEFAULT_MAX_WORDS = 90
DEFAULT_MIN_FONT_SIZE = 18
DEFAULT_RELATIVE_SCALING = 0.6


def _color_func(word, font_size, position, orientation, random_state=None, **kwargs):
    rng = random_state if random_state is not None else random
    return rng.choice(PALETTE)


def derive_layout_seed(chat_id: int | None = None, date_str: str | None = None) -> int:
    """按日期 + 群 ID 派生确定性布局种子：同群当天排版稳定、跨天/跨群变化。"""
    key = f"{chat_id if chat_id is not None else 0}:{date_str or 'default'}"
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % (2**31 - 1) or 1


@lru_cache(maxsize=4)
def _build_circle_mask(size: int) -> np.ndarray:
    """生成紧凑正圆蒙版：圆内 0（允许排词），圆外 255（纯白留白）。"""
    y, x = np.ogrid[:size, :size]
    center = (size - 1) / 2.0
    radius = size * 0.475
    outside = (x - center) ** 2 + (y - center) ** 2 > radius**2
    mask = np.zeros((size, size), dtype=np.uint8)
    mask[outside] = 255
    return mask


def render_wordcloud_png(
    word_freqs: dict[str, int | float],
    font_manager: FontManager,
    title: str = "",
    width: int = 1080,
    height: int = 1080,
    *,
    seed: int | None = None,
    chat_id: int | None = None,
    date_str: str | None = None,
    max_words: int = DEFAULT_MAX_WORDS,
    min_font_size: int = DEFAULT_MIN_FONT_SIZE,
    relative_scaling: float = DEFAULT_RELATIVE_SCALING,
) -> bytes:
    """使用轻量 wordcloud + numpy 圆形蒙版生成纯白底、高对比紧凑圆形 PNG 词云。"""
    del title  # 标题与活跃榜统一放在 Telegram 图文配文中，保持词云图本身纯粹美观
    if not word_freqs:
        raise ValueError("词频数据为空，无法生成词云。")

    filtered = {str(w): float(v) for w, v in word_freqs.items() if float(v) > 0}
    if not filtered:
        raise ValueError("词频数据为空，无法生成词云。")

    layout_seed = seed if seed is not None else derive_layout_seed(chat_id, date_str)
    size = max(512, min(width, height))
    mask = _build_circle_mask(size)

    wc = WordCloud(
        font_path=font_manager.regular_path,
        width=size,
        height=size,
        mask=mask,
        background_color="#FFFFFF",
        mode="RGB",
        max_words=max_words,
        prefer_horizontal=0.82,
        margin=4,
        relative_scaling=relative_scaling,
        min_font_size=min_font_size,
        max_font_size=int(size * 0.165),
        color_func=_color_func,
        collocations=False,
        random_state=layout_seed,
    )
    wc.generate_from_frequencies(filtered)
    cloud_img: Image.Image = wc.to_image()

    buf = io.BytesIO()
    cloud_img.save(buf, format="PNG", optimize=True)
    data = buf.getvalue()

    cloud_img.close()
    buf.close()
    return data
