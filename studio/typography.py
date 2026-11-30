"""Caption / title card rendering with correct Arabic shaping.

Pillow's RAQM layout engine (HarfBuzz + FriBiDi) shapes Arabic properly, including Quranic
diacritics and Uthmani marks, with true right-to-left ordering. Each card is a full-frame RGBA
image; the compositor fades it in/out over the video. Every card records its text bounding box
so quality control can confirm nothing leaves the platform-safe area.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter, ImageFont, features

from .core import StudioError, settings

if not features.check("raqm"):
    raise StudioError("Pillow was built without RAQM - Arabic cannot be shaped correctly. Install libraqm.")


def _rgb(hexc: str, a: int = 255) -> tuple[int, int, int, int]:
    h = hexc.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)


@lru_cache(maxsize=64)
def font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(settings()["fonts"][kind], size, layout_engine=ImageFont.Layout.RAQM)


@dataclass
class Card:
    image: Image.Image
    bbox: tuple[int, int, int, int]      # union of drawn text, in frame pixels
    safe: tuple[int, int, int, int]      # safe rectangle used


def safe_rect(fmt: str) -> tuple[int, int, int, int]:
    f = settings()["formats"][fmt]
    w, h, s = f["width"], f["height"], f["safe"]
    return int(w * s["left"]), int(h * s["top"]), int(w * (1 - s["right"])), int(h * (1 - s["bottom"]))


PAUSE_MARK_TOKEN = re.compile(r" ([\u06d6-\u06ed]+)(?= |$)")


def bind_pause_marks(text: str) -> str:
    """Quranic pause (waqf) marks are separate tokens after a space; bind them to the previous word
    with a no-break space so a line can never start with a bare mark (shown as a dotted circle)."""
    return PAUSE_MARK_TOKEN.sub("\u00a0\\1", text)


def _wrap(draw: ImageDraw.ImageDraw, text: str, fnt, max_w: int, rtl: bool) -> list[str]:
    if rtl:
        text = bind_pause_marks(text)
    words, lines, cur = [w for w in text.split(" ") if w], [], ""
    kw = dict(direction="rtl", language="ar") if rtl else dict(language="en")
    for w in words:
        trial = f"{cur} {w}".strip()
        if draw.textlength(trial, font=fnt, **kw) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _balanced_wrap(draw, text, fnt, max_w, rtl):
    """Wrap, then rebalance so the last line is not a lonely word."""
    lines = _wrap(draw, text, fnt, max_w, rtl)
    if len(lines) < 2:
        return lines
    kw = dict(direction="rtl", language="ar") if rtl else dict(language="en")
    total = draw.textlength(text, font=fnt, **kw)
    target = total / len(lines) * 1.08
    lo, hi = int(target), max_w
    best = lines
    for width in range(lo, hi + 1, max(4, (hi - lo) // 20 or 4)):
        cand = _wrap(draw, text, fnt, width, rtl)
        if len(cand) == len(lines):
            best = cand
            break
    return best


def _fit(draw, text, kind, start, min_size, max_w, max_lines, rtl):
    size = start
    while size >= min_size:
        f = font(kind, size)
        lines = _balanced_wrap(draw, text, f, max_w, rtl)
        if len(lines) <= max_lines:
            return f, lines, size
        size -= 2
    f = font(kind, min_size)
    return f, _balanced_wrap(draw, text, f, max_w, rtl), min_size


def _block_height(draw, lines, fnt, rtl, leading):
    asc, desc = fnt.getmetrics()
    return int(len(lines) * (asc + desc) * leading)


def _draw_lines(draw, lines, fnt, cx, y, fill, rtl, leading, shadow_img=None):
    kw = dict(direction="rtl", language="ar") if rtl else dict(language="en")
    asc, desc = fnt.getmetrics()
    lh = int((asc + desc) * leading)
    boxes = []
    for i, line in enumerate(lines):
        ly = y + i * lh
        draw.text((cx, ly), line, font=fnt, fill=fill, anchor="ma", **kw)
        if shadow_img is not None:
            ImageDraw.Draw(shadow_img).text((cx, ly), line, font=fnt, fill=(0, 0, 0, 200), anchor="ma", **kw)
        boxes.append(draw.textbbox((cx, ly), line, font=fnt, anchor="ma", **kw))
    return y + len(lines) * lh, boxes


def _ornament(draw, cx, y, half_w, color):
    """Thin gold rule with a small 8-pointed star in the middle."""
    draw.line([(cx - half_w, y), (cx - 22, y)], fill=color, width=2)
    draw.line([(cx + 22, y), (cx + half_w, y)], fill=color, width=2)
    r_out = 11
    r_in = r_out * math.cos(math.pi / 4) / math.cos(math.pi / 8)
    pts = [(cx + (r_out if i % 2 == 0 else r_in) * math.cos(math.pi * i / 8),
            y + (r_out if i % 2 == 0 else r_in) * math.sin(math.pi * i / 8)) for i in range(16)]
    draw.polygon(pts, fill=color)


def _union(boxes):
    xs0, ys0, xs1, ys1 = zip(*boxes)
    return min(xs0), min(ys0), max(xs1), max(ys1)


def _backdrop(size, region, strength=0.62):
    """Soft vertical gradient behind text, darker in the text band, for contrast on any scene."""
    w, h = size
    y0, y1 = region
    pal = settings()["palette"]
    base = _rgb(pal["midnight"])
    grad = Image.new("L", (1, h), 0)
    px = grad.load()
    pad = int(h * 0.10)
    for y in range(h):
        if y0 - pad <= y <= y1 + pad:
            if y < y0:
                t = (y - (y0 - pad)) / pad
            elif y > y1:
                t = 1 - (y - y1) / pad
            else:
                t = 1.0
            px[0, y] = int(255 * strength * (0.5 - 0.5 * math.cos(math.pi * max(0, min(1, t)))))
    alpha = grad.resize((w, h))
    layer = Image.new("RGBA", (w, h), base[:3] + (0,))
    layer.putalpha(alpha)
    return layer


def _compose(fmt, build):
    f = settings()["formats"][fmt]
    W, H = f["width"], f["height"]
    text = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    region, boxes = build(ImageDraw.Draw(text), shadow, W, H)
    shadow = shadow.filter(ImageFilter.GaussianBlur(max(3, W // 360)))
    out = _backdrop((W, H), region)
    out.alpha_composite(shadow)
    out.alpha_composite(text)
    return Card(out, _union(boxes), safe_rect(fmt))


def scale_for(fmt: str) -> float:
    f = settings()["formats"][fmt]
    return min(f["width"], f["height"]) / 1080


def sacred_card(fmt: str, arabic: str, english: str, reference: str, quran: bool, attribution: str = "") -> Card:
    """Arabic (top) + English translation (below) + source reference. Used for Quran and Hadith."""
    pal = settings()["palette"]
    sx0, sy0, sx1, sy1 = safe_rect(fmt)
    k = scale_for(fmt)
    portrait = settings()["formats"][fmt]["height"] > settings()["formats"][fmt]["width"]

    def build(d, shadow, W, H):
        cx = (sx0 + sx1) // 2
        max_w = sx1 - sx0
        ar_kind = "arabic_quran" if quran else "arabic_bold"
        probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        far, ar_lines, _ = _fit(probe, arabic, ar_kind, int(64 * k), int(40 * k), max_w, 5 if portrait else 3, True)
        fen, en_lines, _ = _fit(probe, f"“{english}”", "english", int(40 * k), int(28 * k), max_w,
                                6 if portrait else 3, False)
        fref = font("english_sans", int(26 * k))
        ar_lead = 1.1 if quran else 1.2
        h_ar = _block_height(d, ar_lines, far, True, ar_lead)
        h_en = _block_height(d, en_lines, fen, False, 1.3)
        gap = int(34 * k)
        att_h = int(sum(font("english_sans", int(26 * k)).getmetrics()) * 1.9) if attribution else 0
        total = h_ar + gap * 2 + h_en + gap + int(30 * k) + att_h
        # vertical: centred in the lower-middle of the safe area for portrait, centred for others
        y = (sy0 + int((sy1 - sy0) * 0.62) - total // 2) if portrait else (sy0 + (sy1 - sy0 - total) // 2)
        y = max(sy0, min(y, sy1 - total))
        top = y
        boxes = []
        if attribution:
            fa = font("english_sans", int(26 * k))
            d.text((cx, y), attribution, font=fa, fill=_rgb(pal["beige"], 235), anchor="ma")
            boxes.append(d.textbbox((cx, y), attribution, font=fa, anchor="ma"))
            y += int(sum(fa.getmetrics()) * 1.9)
        y, b = _draw_lines(d, ar_lines, far, cx, y, _rgb(pal["soft_white"]), True, ar_lead, shadow)
        boxes += b
        y += gap // 2
        _ornament(d, cx, y + gap // 2, int(max_w * 0.28), _rgb(pal["gold"], 230))
        y += gap + gap // 2
        y, b = _draw_lines(d, en_lines, fen, cx, y, _rgb(pal["beige"]), False, 1.3, shadow)
        boxes += b
        y += gap // 2
        d.text((cx, y), reference, font=fref, fill=_rgb(pal["gold"], 245), anchor="ma")
        boxes.append(d.textbbox((cx, y), reference, font=fref, anchor="ma"))
        return (top, y + int(30 * k)), boxes

    return _compose(fmt, build)


def caption_card(fmt: str, english: str, arabic: str = "") -> Card:
    """Narration subtitle: optional Arabic line on top, English underneath, near the bottom safe edge."""
    pal = settings()["palette"]
    sx0, sy0, sx1, sy1 = safe_rect(fmt)
    k = scale_for(fmt)

    def build(d, shadow, W, H):
        cx = (sx0 + sx1) // 2
        max_w = sx1 - sx0
        probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        fen, en_lines, _ = _fit(probe, english, "english", int(44 * k), int(32 * k), max_w, 3, False)
        h_en = _block_height(d, en_lines, fen, False, 1.25)
        far, ar_lines, h_ar = None, [], 0
        if arabic:
            far, ar_lines, _ = _fit(probe, arabic, "arabic", int(42 * k), int(32 * k), max_w, 2, True)
            h_ar = _block_height(d, ar_lines, far, True, 1.3) + int(14 * k)
        total = h_ar + h_en
        y = sy1 - total
        top, boxes = y, []
        if arabic:
            y, b = _draw_lines(d, ar_lines, far, cx, y, _rgb(pal["beige"], 240), True, 1.3, shadow)
            boxes += b
            y += int(14 * k)
        y, b = _draw_lines(d, en_lines, fen, cx, y, _rgb(pal["soft_white"]), False, 1.25, shadow)
        boxes += b
        return (top, y), boxes

    return _compose(fmt, build)


def title_card(fmt: str, title_ar: str, title_en: str, kicker: str = "") -> Card:
    pal = settings()["palette"]
    sx0, sy0, sx1, sy1 = safe_rect(fmt)
    k = scale_for(fmt)

    def build(d, shadow, W, H):
        cx = (sx0 + sx1) // 2
        max_w = int((sx1 - sx0) * 0.92)
        probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        far, ar_lines, _ = _fit(probe, title_ar, "arabic_bold", int(110 * k), int(64 * k), max_w, 2, True)
        fen, en_lines, _ = _fit(probe, title_en.upper(), "english", int(52 * k), int(34 * k), max_w, 3, False)
        h = _block_height(d, ar_lines, far, True, 1.25) + int(60 * k) + _block_height(d, en_lines, fen, False, 1.3)
        if kicker:
            # long surah meanings make this line wider than the safe area; shrink, then wrap to 2 lines
            fk, k_lines, _ = _fit(probe, kicker.upper(), "english_sans", int(26 * k), int(22 * k), max_w, 1, False)
            k_lh = int(sum(fk.getmetrics()) * 1.3)
            h += int(56 * k) + k_lh * (len(k_lines) - 1)
        portrait = H > W
        y = (sy0 + int((sy1 - sy0) * (0.66 if portrait else 0.58))) - h // 2
        top, boxes = y, []
        if kicker:
            for i, line in enumerate(k_lines):
                d.text((cx, y), line, font=fk, fill=_rgb(pal["gold"]), anchor="ma")
                boxes.append(d.textbbox((cx, y), line, font=fk, anchor="ma"))
                y += k_lh if i < len(k_lines) - 1 else int(56 * k)
        y, b = _draw_lines(d, ar_lines, far, cx, y, _rgb(pal["soft_white"]), True, 1.25, shadow)
        boxes += b
        _ornament(d, cx, y + int(26 * k), int(max_w * 0.22), _rgb(pal["gold"]))
        y += int(60 * k)
        y, b = _draw_lines(d, en_lines, fen, cx, y, _rgb(pal["beige"]), False, 1.3, shadow)
        boxes += b
        return (top, y), boxes

    return _compose(fmt, build)


def end_card(fmt: str, line_ar: str, line_en: str, channel_en: str, channel_ar: str) -> Card:
    pal = settings()["palette"]
    sx0, sy0, sx1, sy1 = safe_rect(fmt)
    k = scale_for(fmt)

    def build(d, shadow, W, H):
        cx = (sx0 + sx1) // 2
        max_w = sx1 - sx0
        probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        far, ar_lines, _ = _fit(probe, line_ar, "arabic_bold", int(76 * k), int(48 * k), max_w, 2, True)
        fen, en_lines, _ = _fit(probe, line_en, "english", int(42 * k), int(30 * k), max_w, 3, False)
        fch = font("english_sans", int(28 * k))
        fcha = font("arabic", int(36 * k))
        h = _block_height(d, ar_lines, far, True, 1.3) + int(40 * k) + _block_height(d, en_lines, fen, False, 1.3) + int(150 * k)
        # portrait: sit in the sky, above the closing scene's focal point
        y = (sy0 + int((sy1 - sy0) * 0.30) - h // 2) if H > W else ((sy0 + sy1) // 2 - h // 2)
        y = max(sy0, y)
        top, boxes = y, []
        y, b = _draw_lines(d, ar_lines, far, cx, y, _rgb(pal["soft_white"]), True, 1.3, shadow)
        boxes += b
        y += int(40 * k)
        y, b = _draw_lines(d, en_lines, fen, cx, y, _rgb(pal["beige"]), False, 1.3, shadow)
        boxes += b
        y += int(50 * k)
        _ornament(d, cx, y, int(max_w * 0.18), _rgb(pal["gold"]))
        y += int(30 * k)
        d.text((cx, y), channel_ar, font=fcha, fill=_rgb(pal["gold"]), anchor="ma", direction="rtl", language="ar")
        boxes.append(d.textbbox((cx, y), channel_ar, font=fcha, anchor="ma", direction="rtl", language="ar"))
        y += int(52 * k)
        d.text((cx, y), channel_en.upper(), font=fch, fill=_rgb(pal["gold"]), anchor="ma")
        boxes.append(d.textbbox((cx, y), channel_en.upper(), font=fch, anchor="ma"))
        return (top, y + int(40 * k)), boxes

    return _compose(fmt, build)
