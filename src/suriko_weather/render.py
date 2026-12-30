"""240x296 のお天気画面を Pillow で描く。

パネルは角が大きく丸いので、四隅には重要な文字を置かない。
予報文は気象庁の文言をそのまま（意味を変えずに）表示する。
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .jma import Forecast, JST
from .quake import Earthquake, PREF_NAMES, intensity_label, intensity_rank

WIDTH, HEIGHT = 240, 296
BG = (13, 27, 48)
FG = (240, 246, 255)
MUTED = (160, 180, 205)
ACCENT = (255, 196, 64)
RAIN = (90, 170, 255)

_FONT_CANDIDATES = [
    # リポジトリ直下 / カレントに置いたフォント (Pi に fonts-noto-cjk が
    # 無い環境向け。無いと日本語が文字化けする)
    str(Path(__file__).resolve().parents[2] / "fonts" / "NotoSansCJK-Regular.ttc"),
    str(Path.cwd() / "fonts" / "NotoSansCJK-Regular.ttc"),
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def find_font() -> str | None:
    env = os.environ.get("SURIKO_FONT")
    if env and Path(env).exists():
        return env
    for p in _FONT_CANDIDATES:
        if Path(p).exists():
            return p
    return None


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = find_font()
    if path:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    return ImageFont.load_default()


def _text_w(draw: ImageDraw.ImageDraw, text: str, font) -> float:
    return draw.textlength(text, font=font)


def _center(draw, y: float, text: str, font, fill=FG) -> float:
    x = (WIDTH - _text_w(draw, text, font)) / 2
    draw.text((x, y), text, font=font, fill=fill)
    return y + font.size + 4


def _wrap(draw, text: str, font, max_w: int) -> list[str]:
    text = text.replace("　", " ").strip()
    lines, cur = [], ""
    for ch in text:
        if _text_w(draw, cur + ch, font) > max_w and cur:
            lines.append(cur.strip())
            cur = ch
        else:
            cur += ch
    if cur.strip():
        lines.append(cur.strip())
    return lines


def draw_weather_icon(draw: ImageDraw.ImageDraw, code: str, cx: int, cy: int, r: int = 34):
    """天気コードの百の位で大まかな絵を描く（100晴/200曇/300雨/400雪）。"""
    kind = (code or "1")[:1]
    if kind == "1":  # 晴れ
        for dx, dy in [(0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1)]:
            draw.line([cx + dx * (r - 4), cy + dy * (r - 4),
                       cx + dx * (r + 8), cy + dy * (r + 8)], fill=ACCENT, width=4)
        draw.ellipse([cx - r + 8, cy - r + 8, cx + r - 8, cy + r - 8], fill=ACCENT)
        if code not in ("100", ""):  # 時々くもり等は小さな雲を添える
            _cloud(draw, cx + 18, cy + 20, 22)
    elif kind == "3":  # 雨
        _cloud(draw, cx, cy - 8, r)
        for dx in (-20, 0, 20):
            draw.line([cx + dx, cy + 16, cx + dx - 6, cy + 34], fill=RAIN, width=4)
    elif kind == "4":  # 雪
        _cloud(draw, cx, cy - 8, r)
        for dx in (-20, 0, 20):
            draw.text((cx + dx - 6, cy + 14), "*", font=_font(24), fill=FG)
    else:  # くもり
        _cloud(draw, cx, cy, r)
        if code.startswith("20") and code not in ("200", ""):
            draw.line([cx - 6, cy + 24, cx - 12, cy + 40], fill=RAIN, width=4)


def _cloud(draw, cx, cy, r):
    fill = (205, 218, 235)
    draw.ellipse([cx - r, cy - r // 2, cx + r // 3, cy + r // 2], fill=fill)
    draw.ellipse([cx - r // 3, cy - r * 2 // 3, cx + r, cy + r // 2], fill=fill)
    draw.rectangle([cx - r + 6, cy, cx + r - 6, cy + r // 2], fill=fill)


def _header(draw, title: str, fc: Forecast):
    draw.rectangle([0, 0, WIDTH, 44], fill=(20, 44, 76))
    _center(draw, 6, title, _font(20))
    _center(draw, 270, f"出典:気象庁 {fc.report_time:%m/%d %H:%M}発表",
            _font(12), MUTED)


def render_today(fc: Forecast, now: datetime | None = None) -> Image.Image:
    now = now or datetime.now(JST)
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    d = ImageDraw.Draw(img)
    _header(d, f"千葉県{fc.area_name}", fc)
    day = fc.days[0] if fc.days else None
    _center(d, 50, f"{now:%m月%d日}({'月火水木金土日'[now.weekday()]})",
            _font(18), MUTED)
    if day:
        draw_weather_icon(d, day.weather_code, WIDTH // 2, 128, 36)
        y = 176
        for line in _wrap(d, day.weather, _font(21), WIDTH - 36)[:2]:
            y = _center(d, y, line, _font(21))
    # 気温（地点名つき）と降水確率
    temps = [t for _, t in fc.temps if t]
    if temps:
        hi = max(int(t) for t in temps[:2]) if len(temps) >= 2 else int(temps[0])
        lo = temps[2] if len(temps) > 2 else ""
        label = f"{fc.temp_point_name} 最高{hi}度" + (f" 最低{lo}度" if lo else "")
        _center(d, 228, label, _font(17), ACCENT)
    pops = " ".join(f"{t:%H}時{p}%" for t, p in fc.pops[:3] if p != "")
    if pops:
        _center(d, 250, f"降水 {pops}", _font(13), RAIN)
    return img


def render_tomorrow(fc: Forecast) -> Image.Image:
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    d = ImageDraw.Draw(img)
    _header(d, f"千葉県{fc.area_name}・明日", fc)
    day = fc.days[1] if len(fc.days) > 1 else None
    if day:
        _center(d, 52, f"{day.date:%m月%d日}({'月火水木金土日'[day.date.weekday()]})",
                _font(18), MUTED)
        draw_weather_icon(d, day.weather_code, WIDTH // 2, 130, 36)
        y = 180
        for line in _wrap(d, day.weather, _font(21), WIDTH - 36)[:2]:
            y = _center(d, y, line, _font(21))
        for line in _wrap(d, day.wind, _font(14), WIDTH - 40)[:2]:
            y = _center(d, y + 2, line, _font(14), MUTED)
    pops = " ".join(f"{t:%H}時{p}%" for t, p in fc.pops[3:6] if p != "")
    if pops:
        _center(d, 248, f"降水 {pops}", _font(13), RAIN)
    return img


def render_weekly(fc: Forecast) -> Image.Image:
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    d = ImageDraw.Draw(img)
    _header(d, f"{fc.weekly_area_name or '千葉県'} 週間天気", fc)
    y = 52
    for day in fc.weekly[:7]:
        d.text((18, y), f"{day.date:%m/%d}({'月火水木金土日'[day.date.weekday()]})",
               font=_font(16), fill=FG)
        draw_weather_icon(d, day.weather_code, 118, y + 10, 9)
        pop = f"{day.pop}%" if day.pop else "--"
        d.text((148, y), pop, font=_font(15), fill=RAIN)
        if day.temp_max or day.temp_min:
            d.text((190, y), f"{day.temp_max or '-'}/{day.temp_min or '-'}",
                   font=_font(15), fill=ACCENT)
        y += 28
    if fc.weekly_temp_point_name:
        _center(d, 246, f"気温は{fc.weekly_temp_point_name} 最高/最低", _font(12), MUTED)
    return img


def render_message(title: str, body: str) -> Image.Image:
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    d = ImageDraw.Draw(img)
    y = _center(d, 90, title, _font(20), ACCENT)
    for line in _wrap(d, body, _font(16), WIDTH - 44):
        y = _center(d, y + 6, line, _font(16))
    return img


def _intensity_color(value: str):
    rank = intensity_rank(value)
    if rank >= 5:      # 5弱以上
        return (255, 92, 72)
    if rank == 4:
        return (255, 150, 64)
    if rank == 3:
        return ACCENT
    return (120, 220, 160)


def render_quake(quake: Earthquake | None,
                 recent: list[Earthquake] | None = None,
                 local_pref_code: str = "12",
                 alert: bool = False,
                 now: datetime | None = None) -> Image.Image:
    """最新地震のページ。alert=True は割り込み表示（赤い見出し）。"""
    now = now or datetime.now(JST)
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    d = ImageDraw.Draw(img)
    title = "新しい地震" if alert else "地震情報"
    d.rectangle([0, 0, WIDTH, 44], fill=(150, 40, 32) if alert else (20, 44, 76))
    _center(d, 6, title, _font(20))
    if quake is None:
        _center(d, 110, "地震情報を", _font(18))
        _center(d, 140, "取得できません", _font(18))
        _center(d, 270, "出典:気象庁", _font(12), MUTED)
        return img

    if quake.origin_time:
        _center(d, 50, f"{quake.origin_time:%m月%d日 %H:%M}ごろ発生",
                _font(17), MUTED)
    hypo = quake.hypocenter or "震源調査中"
    hypo_size = next((s for s in (23, 21, 19, 17, 15)
                      if _text_w(d, hypo, _font(s)) <= WIDTH - 36), 15)
    _center(d, 78, hypo, _font(hypo_size))

    # 左: 最大震度バッジ / 右: M・深さ・地元震度
    color = _intensity_color(quake.max_intensity)
    cx, cy, r = 58, 152, 40
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=color, width=4)
    _center_at(d, cx, cy - 30, "最大震度", _font(13), MUTED)
    label = intensity_label(quake.max_intensity)
    _center_at(d, cx, cy - 12, label,
               _font(34 if len(label) == 1 else 27), color)
    rx = 112
    if quake.magnitude:
        d.text((rx, 118), f"M{quake.magnitude}", font=_font(26), fill=FG)
    if quake.depth_label:
        d.text((rx, 152), f"深さ {quake.depth_label}",
               font=_font(16), fill=MUTED)
    local_name = PREF_NAMES.get(local_pref_code, "")
    local = quake.local_intensity(local_pref_code)
    local_text = (f"{local_name} 震度{intensity_label(local)}" if local
                  else f"{local_name} 観測なし")
    d.text((rx, 178), local_text, font=_font(16),
           fill=ACCENT if local else MUTED)

    # 各地の最大震度（都道府県単位の簡易分布、強い順に最大8件）
    if quake.prefs:
        d.text((18, 206), "各地の最大震度", font=_font(13), fill=MUTED)
        chips = quake.prefs[:8]
        for i, p in enumerate(chips):
            x = 16 + (i % 4) * 57
            yy = 226 + (i // 4) * 20
            short = p.name.rstrip("県府都") or p.name
            d.text((x, yy), f"{short} {intensity_label(p.max_intensity)}",
                   font=_font(12), fill=_intensity_color(p.max_intensity))
    elif recent and len(recent) > 1:
        d.text((18, 206), "直近の地震", font=_font(13), fill=MUTED)
        yy = 226
        for q in recent[1:3]:
            when = f"{q.origin_time:%m/%d %H:%M}" if q.origin_time else ""
            d.text((18, yy),
                   f"{when} {q.hypocenter} 震度{intensity_label(q.max_intensity)}",
                   font=_font(13), fill=FG)
            yy += 20

    footer = f"出典:{quake.source}"
    if quake.report_time:
        footer += f" {quake.report_time:%m/%d %H:%M}発表"
    footer_size = next((s for s in (12, 11, 10)
                        if _text_w(d, footer, _font(s)) <= WIDTH - 24), 10)
    _center(d, 270, footer, _font(footer_size), MUTED)
    return img


def render_eew(eew) -> Image.Image:
    """緊急地震速報の割り込みページ（Wolfx経由・気象庁発表）。"""
    img = Image.new("RGB", (WIDTH, HEIGHT), (64, 10, 10))
    d = ImageDraw.Draw(img)
    title = eew.title or "緊急地震速報"
    if eew.is_cancel:
        title = "緊急地震速報（取消）"
    d.rectangle([0, 0, WIDTH, 48], fill=(190, 30, 24))
    title_size = next((s for s in (21, 19, 17)
                       if _text_w(d, title, _font(s)) <= WIDTH - 32), 17)
    _center(d, 8, title, _font(title_size))
    serial = f"第{eew.serial}報" if eew.serial else ""
    when = (f"{eew.announced_time:%H:%M:%S}発表"
            if eew.announced_time else "")
    _center(d, 54, " ".join(x for x in (serial, when) if x),
            _font(15), (255, 210, 200))
    hypo = eew.hypocenter or "震源調査中"
    hypo_size = next((s for s in (24, 22, 20, 18, 16)
                      if _text_w(d, hypo, _font(s)) <= WIDTH - 36), 16)
    _center(d, 80, hypo, _font(hypo_size))

    # 左: 最大予測震度バッジ / 右: M・深さ
    color = _intensity_color(eew.max_intensity)
    cx, cy, r = 58, 158, 40
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=color, width=4)
    _center_at(d, cx, cy - 30, "最大予測震度", _font(12), (255, 210, 200))
    label = intensity_label(eew.max_intensity)
    _center_at(d, cx, cy - 12, label,
               _font(34 if len(label) == 1 else 27), color)
    rx = 112
    if eew.magnitude:
        d.text((rx, 124), f"M{eew.magnitude}", font=_font(26), fill=FG)
    if eew.depth_label:
        d.text((rx, 158), f"深さ {eew.depth_label}",
               font=_font(16), fill=(255, 210, 200))
    if eew.is_final and not eew.is_cancel:
        d.text((rx, 182), "最終報", font=_font(16), fill=ACCENT)
    if eew.is_training:
        d.text((rx, 182), "訓練", font=_font(16), fill=ACCENT)

    # 警報・予報対象地域（上位4件）
    if eew.warn_areas:
        yy = 205
        for area in eew.warn_areas[:4]:
            text = f"{area.name} 震度{area.shindo_label}"
            if area.kind:
                text += f"（{area.kind}）"
            size = next((s for s in (13, 12)
                         if _text_w(d, text, _font(s)) <= WIDTH - 36), 12)
            d.text((18, yy), text, font=_font(size), fill=FG)
            yy += 15
    _center(d, 270, "出典:気象庁（Wolfx経由）", _font(12), (255, 210, 200))
    return img


def _center_at(draw, cx: float, y: float, text: str, font, fill=FG):
    draw.text((cx - _text_w(draw, text, font) / 2, y), text,
              font=font, fill=fill)


def render_pages(fc: Forecast, now: datetime | None = None,
                 quakes: list[Earthquake] | None = None,
                 local_pref_code: str = "12") -> list[Image.Image]:
    """天気3ページ（+ quakes を渡すと地震ページ）。"""
    if fc.is_stale(now):
        pages = [render_message("お天気モニター", "新しい予報を取得できません")]
    else:
        pages = [render_today(fc, now), render_tomorrow(fc),
                 render_weekly(fc)]
    if quakes is not None:
        pages.append(render_quake(quakes[0] if quakes else None,
                                  recent=quakes,
                                  local_pref_code=local_pref_code,
                                  now=now))
    return pages
