"""240x296 のお天気画面を Pillow で描く。

パネルは角が大きく丸いので、四隅には重要な文字を置かない。
予報文は気象庁の文言をそのまま（意味を変えずに）表示する。
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .jma import DayForecast, Forecast, JST
from .quake import Earthquake, PREF_NAMES, intensity_label, intensity_rank

WIDTH, HEIGHT = 240, 296
BG = (8, 18, 38)
PANEL = (22, 38, 66)
RED = (255, 110, 80)
BLUE = (100, 170, 255)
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


def _fit_font(draw, text: str, sizes, max_w: int):
    return next((_font(s) for s in sizes
                 if _text_w(draw, text, _font(s)) <= max_w), _font(sizes[-1]))


def _right(draw, x_right: float, y: float, text: str, font, fill=FG):
    draw.text((x_right - _text_w(draw, text, font), y), text,
              font=font, fill=fill)


# 気象庁の天気コード→短い表示（週間天気用）
WEATHER_LABELS = {
    "100": "晴", "101": "晴時々曇", "102": "晴一時雨", "103": "晴時々雨",
    "104": "晴一時雪", "105": "晴時々雪", "106": "晴一時雨か雪",
    "107": "晴時々雨か雪", "108": "晴一時雨か雷雨", "110": "晴後時々曇",
    "111": "晴後曇", "112": "晴後一時雨", "113": "晴後時々雨",
    "114": "晴後雨", "115": "晴後一時雪", "116": "晴後時々雪",
    "117": "晴後雪", "118": "晴後雨か雪", "119": "晴後雨か雷雨",
    "120": "晴朝夕一時雨", "121": "晴朝一時雨", "122": "晴夕方一時雨",
    "123": "晴山沿い雷雨", "124": "晴山沿い雪", "125": "晴午後雷雨",
    "126": "晴昼頃から雨", "127": "晴夕方から雨", "128": "晴夜は雨",
    "130": "晴朝霧後晴", "131": "晴明け方霧", "132": "晴朝夕曇",
    "140": "晴時々雨・雷", "160": "晴一時雪か雨", "170": "晴時々雪か雨",
    "181": "晴後雪か雨",
    "200": "曇", "201": "曇時々晴", "202": "曇一時雨", "203": "曇時々雨",
    "204": "曇一時雪", "205": "曇時々雪", "206": "曇一時雨か雪",
    "207": "曇時々雨か雪", "208": "曇一時雨か雷雨", "209": "霧",
    "210": "曇後時々晴", "211": "曇後晴", "212": "曇後一時雨",
    "213": "曇後時々雨", "214": "曇後雨", "215": "曇後一時雪",
    "216": "曇後時々雪", "217": "曇後雪", "218": "曇後雨か雪",
    "219": "曇後雨か雷雨", "220": "曇朝夕一時雨", "221": "曇朝一時雨",
    "222": "曇夕方一時雨", "223": "曇日中時々晴", "224": "曇昼頃から雨",
    "225": "曇夕方から雨", "226": "曇夜は雨", "228": "曇昼頃から雪",
    "229": "曇夕方から雪", "230": "曇夜は雪", "231": "曇霧か霧雨",
    "240": "曇時々雨・雷", "250": "曇時々雪・雷", "260": "曇一時雪か雨",
    "270": "曇時々雪か雨", "281": "曇後雪か雨",
    "300": "雨", "301": "雨時々晴", "302": "雨時々止む", "303": "雨時々雪",
    "304": "雨か雪", "306": "大雨", "308": "雨・暴風", "309": "雨一時雪",
    "311": "雨後晴", "313": "雨後曇", "314": "雨後時々雪", "315": "雨後雪",
    "316": "雨か雪後晴", "317": "雨か雪後曇", "320": "朝雨後晴",
    "321": "朝雨後曇", "322": "雨朝夕一時雪", "323": "雨昼頃から晴",
    "324": "雨夕方から晴", "325": "雨夜は晴", "326": "雨夕方から雪",
    "327": "雨夜は雪", "328": "雨一時強く", "329": "雨一時みぞれ",
    "340": "雪か雨", "350": "雨・雷", "361": "雪か雨後晴",
    "371": "雪か雨後曇",
    "400": "雪", "401": "雪時々晴", "402": "雪時々止む", "403": "雪時々雨",
    "404": "雪か雨", "406": "風雪強い", "407": "暴風雪", "409": "雪一時雨",
    "411": "雪後晴", "413": "雪後曇", "414": "雪後雨", "420": "朝雪後晴",
    "421": "朝雪後曇", "422": "雪昼頃から雨", "423": "雪夕方から雨",
    "425": "雪一時強く", "426": "雪後みぞれ", "427": "雪一時みぞれ",
    "450": "雪・雷",
}


def weather_label(code: str) -> str:
    return WEATHER_LABELS.get(code, {"1": "晴", "2": "曇", "3": "雨",
                                     "4": "雪"}.get((code or "")[:1], ""))


def _sun(draw, cx, cy, r):
    import math
    for i in range(8):
        a = math.pi / 4 * i
        draw.line([cx + math.cos(a) * (r + 2), cy + math.sin(a) * (r + 2),
                   cx + math.cos(a) * (r + max(4, r // 3)),
                   cy + math.sin(a) * (r + max(4, r // 3))],
                  fill=ACCENT, width=max(2, r // 6))
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=ACCENT)


def _moon(draw, cx, cy, r, bg=BG):
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(250, 214, 110))
    draw.ellipse([cx - r // 3, cy - r - 2, cx + r + 4, cy + r + 2], fill=bg)


def _umbrella(draw, cx, cy, r):
    draw.pieslice([cx - r, cy - r, cx + r, cy + r], 180, 360, fill=RAIN)
    draw.line([cx, cy - r - 2, cx, cy + r], fill=RAIN, width=3)
    draw.arc([cx - r // 2, cy + r // 2, cx, cy + r + r // 2], 0, 180,
             fill=RAIN, width=3)


def _icon(draw, kind: str, cx, cy, r, night: bool = False, panel_bg=None):
    """kind: sun / cloud / rain / snow / sun_cloud / cloud_rain"""
    if kind == "sun":
        if night:
            _moon(draw, cx, cy, r, panel_bg or BG)
        else:
            _sun(draw, cx, cy, r)
    elif kind == "sun_cloud":
        _sun(draw, cx - r // 4, cy - r // 4, r * 3 // 5)
        _cloud(draw, cx + r // 3, cy + r // 2, r * 3 // 5)
    elif kind == "rain":
        _cloud(draw, cx - r // 4, cy - r // 4, r * 3 // 4)
        _umbrella(draw, cx + r // 2, cy + r // 3, r * 2 // 3)
    elif kind == "cloud_rain":
        _cloud(draw, cx, cy - r // 4, r)
        for dx in (-r // 2, 0, r // 2):
            draw.line([cx + dx, cy + r // 2, cx + dx - 3, cy + r],
                      fill=RAIN, width=max(2, r // 6))
    elif kind == "snow":
        _cloud(draw, cx, cy - r // 4, r)
        for dx in (-r // 2, 0, r // 2):
            draw.text((cx + dx - 4, cy + r // 3), "*", font=_font(16),
                      fill=FG)
    else:
        _cloud(draw, cx, cy, r)


def draw_weather_icon(draw: ImageDraw.ImageDraw, code: str, cx: int, cy: int,
                      r: int = 34, weather_text: str = ""):
    """天気コードから絵を描く（100晴/200曇/300雨/400雪）。"""
    kind = (code or "1")[:1]
    if kind == "1":
        _icon(draw, "sun_cloud" if "くもり" in weather_text or code != "100"
              else "sun", cx, cy, r)
    elif kind == "3":
        _icon(draw, "rain", cx, cy, r)
    elif kind == "4":
        _icon(draw, "snow", cx, cy, r)
    elif "雨" in weather_text or "雪" in weather_text:
        _icon(draw, "cloud_rain", cx, cy, r)
    else:
        _icon(draw, "cloud", cx, cy, r)


def _cloud(draw, cx, cy, r):
    fill = (205, 218, 235)
    draw.ellipse([cx - r, cy - r * 0.2, cx - r * 0.05, cy + r * 0.6],
                 fill=fill)
    draw.ellipse([cx - r * 0.55, cy - r * 0.7, cx + r * 0.45, cy + r * 0.6],
                 fill=fill)
    draw.ellipse([cx + r * 0.05, cy - r * 0.3, cx + r, cy + r * 0.6],
                 fill=fill)
    draw.rectangle([cx - r + 3, cy + r * 0.15, cx + r - 3, cy + r * 0.6],
                   fill=fill)


def _word_kind(word: str) -> str:
    if "雪" in word:
        return "snow"
    if "雨" in word or "雷" in word:
        return "rain"
    if "晴" in word:
        return "sun"
    return "cloud"


def _day_for_date(fc: Forecast, target):
    """対象日の短期予報。無ければ週間予報から補う（深夜の明日など）。

    17時発表の短期予報は「今夜・明日・明後日」で、翌0〜5時は
    明日（明後日分）の降水確率・気温が短期予報に入らない。その間は
    週間予報の天気・降水確率・気温で補う。
    """
    for day in fc.days:
        if day.date.date() == target:
            return day
    for week in fc.weekly:
        if week.date.date() == target:
            return DayForecast(week.date, week.weather_code,
                               weather_label(week.weather_code))
    return None


def _weekly_day(fc: Forecast, target):
    for week in fc.weekly:
        if week.date.date() == target:
            return week
    return None


def _day_temps(fc: Forecast, target) -> tuple[str, str, str]:
    """対象日の最高・最低気温と地点名。

    地点予報を優先し、無ければ週間予報（地点が違うことがある）、
    それも無ければ時系列予報の極値で補う。
    """
    hi = lo = ""
    for t, v in fc.temps:
        if t.date() == target and v:
            if t.hour == 9:
                hi = v
            elif t.hour == 0:
                lo = v
    if hi and lo:
        return hi, lo, fc.temp_point_name
    week = _weekly_day(fc, target)
    if week and (week.temp_max or week.temp_min):
        return (hi or week.temp_max, lo or week.temp_min,
                fc.weekly_temp_point_name or fc.temp_point_name)
    curve = [v for t, v in fc.hourly_temps if t.date() == target]
    if len(curve) >= 4:
        hi = hi or str(round(max(curve)))
        lo = lo or str(round(min(curve)))
    return hi, lo, fc.temp_point_name


def _footer(draw, fc: Forecast, temp_point: str, observed: bool = True):
    if observed and fc.observed_temp is not None and fc.observed_time:
        point = fc.observed_point_name or temp_point
        _center(draw, 248,
                f"{point}の気温 {fc.observed_temp:.1f}℃"
                f"（{fc.observed_time:%H:%M}観測）", _font(14))
    _center(draw, 270,
            f"気温は{temp_point} 気象庁 {fc.report_time:%d日%H時}発表",
            _font(11), MUTED)


def render_forecast_page(fc: Forecast, mode: str = "pop",
                         now: datetime | None = None,
                         target=None) -> Image.Image:
    """天気ページ。mode='pop' は降水確率、'temp' は気温グラフ。

    target は表示する日（date）。省略時は今日。
    """
    now = now or datetime.now(JST)
    target = target or now.date()
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    d = ImageDraw.Draw(img)
    day = _day_for_date(fc, target)
    _center(d, 8, f"千葉県{fc.area_name}", _font(13), MUTED)
    diff = (target - now.date()).days
    label = {0: "今日", 1: "明日", 2: "明後日"}.get(diff, "")
    title = f"{label} {target:%d日}({'月火水木金土日'[target.weekday()]})"
    _center(d, 26, title.strip(), _font(20))
    hi, lo, temp_point = _day_temps(fc, target)
    if day:
        draw_weather_icon(d, day.weather_code, 62, 96, 30, day.weather)
    if hi:
        _right(d, 212, 58, f"{hi}°", _font(42), RED)
    if lo:
        _right(d, 212, 104, f"{lo}°", _font(34), BLUE)
    if day:
        text = day.weather.replace("　", " ").strip()
        _center(d, 132, text, _fit_font(d, text, (19, 17, 15, 13), WIDTH - 28))
    # 3時間ごとのパネル
    d.rounded_rectangle([10, 172, 230, 242], radius=12, fill=PANEL)
    hours = list(range(0, 24, 3))
    xs = [26 + i * 27 for i in range(8)]
    hourly = {t.hour: w for t, w in fc.hourly_weather if t.date() == target}
    if not hourly:
        _center(d, 192, "3時間ごとの天気は未発表", _font(12), MUTED)
    for x, h in zip(xs, hours):
        _center_at(d, x, 175, str(h), _font(11), MUTED)
        word = hourly.get(h, "")
        if word:
            kind = _word_kind(word)
            if kind == "rain":
                kind = "cloud_rain"
            _icon(d, kind, x, 201, 8, night=(h < 6 or h >= 18),
                  panel_bg=PANEL)
    if mode == "pop":
        pops = {t.hour: p for t, p in fc.pops if t.date() == target}
        week = _weekly_day(fc, target)
        if not any(pops.values()) and week and week.pop:
            # 6時間ごとの降水確率が無い日は週間の1日の値を出す
            d.rounded_rectangle([16, 218, 224, 240], radius=6,
                                fill=(16, 30, 54))
            _center(d, 221, f"降水確率 {week.pop}%（1日）", _font(15))
        else:
            for i, h in enumerate((0, 6, 12, 18)):
                x0 = 16 + i * 54
                d.rounded_rectangle([x0, 218, x0 + 48, 240], radius=6,
                                    fill=(16, 30, 54))
                value = pops.get(h, "")
                _center_at(d, x0 + 24, 221, f"{value}%" if value else "--",
                           _font(15))
    else:
        curve = {t.hour: v for t, v in fc.hourly_temps
                 if t.date() == target}
        points = [(x, curve[h]) for x, h in zip(xs, hours) if h in curve]
        if len(points) >= 2:
            values = [v for _, v in points]
            lo_v, hi_v = min(values), max(values)
            span = max(hi_v - lo_v, 1.0)
            coords = [(x, 238 - (v - lo_v) / span * 14) for x, v in points]
            d.line(coords, fill=(255, 150, 64), width=2)
            for (x, v), (_, y) in zip(points, coords):
                d.ellipse([x - 2, y - 2, x + 2, y + 2],
                          fill=(255, 150, 64))
                _center_at(d, x, y - 16, f"{v:.0f}°", _font(11), MUTED)
        else:
            _center(d, 221, "気温の推移は未発表", _font(13), MUTED)
    _footer(d, fc, temp_point)
    return img


def render_today(fc: Forecast, now: datetime | None = None) -> Image.Image:
    """今日の降水確率ページ。"""
    now = now or datetime.now(JST)
    return render_forecast_page(fc, "pop", now, now.date())


def render_tomorrow(fc: Forecast, now: datetime | None = None) -> Image.Image:
    """明日の降水確率ページ。"""
    from datetime import timedelta
    now = now or datetime.now(JST)
    return render_forecast_page(fc, "pop", now,
                                now.date() + timedelta(days=1))


def render_weekly(fc: Forecast) -> Image.Image:
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    d = ImageDraw.Draw(img)
    _center(d, 10, f"{fc.weekly_area_name or '千葉県'} 週間天気", _font(18))
    y = 40
    for i, day in enumerate(fc.weekly[:7]):
        if i:
            d.line([14, y - 3, 226, y - 3], fill=(40, 58, 86), width=1)
        date_text = f"{day.date:%d日}({'月火水木金土日'[day.date.weekday()]})"
        d.text((16, y + 3), date_text, font=_font(15),
               fill=(255, 150, 64) if i == 0 else FG)
        draw_weather_icon(d, day.weather_code, 90, y + 12, 10,
                          weather_label(day.weather_code))
        label = weather_label(day.weather_code)
        d.text((106, y + 4), label,
               font=_fit_font(d, label, (14, 13, 12, 11), 66))
        hi, lo = day.temp_max, day.temp_min
        if not hi or not lo:  # 初日は短期予報の気温で補う
            fill_hi, fill_lo, _ = _day_temps(fc, day.date.date())
            hi, lo = hi or fill_hi, lo or fill_lo
        if hi:
            _right(d, 198, y - 1, f"{hi}°", _font(15), RED)
        if lo:
            _right(d, 198, y + 14, f"{lo}°", _font(13), BLUE)
        _right(d, 228, y + 4, f"{day.pop}%" if day.pop else "-",
               _font(13), MUTED)
        y += 31
    _footer(d, fc, fc.weekly_temp_point_name or fc.temp_point_name,
            observed=False)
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
            x = 12 + (i % 4) * 56
            yy = 226 + (i // 4) * 20
            short = p.name.rstrip("県府都") or p.name
            chip = f"{short} {intensity_label(p.max_intensity)}"
            chip_size = next((s for s in (12, 11, 10, 9)
                              if _text_w(d, chip, _font(s)) <= 54), 9)
            d.text((x, yy), chip,
                   font=_font(chip_size),
                   fill=_intensity_color(p.max_intensity))
    elif recent and len(recent) > 1:
        d.text((18, 206), "直近の地震", font=_font(13), fill=MUTED)
        yy = 226
        for q in recent[1:3]:
            when = f"{q.origin_time:%m/%d %H:%M}" if q.origin_time else ""
            line = (f"{when} {q.hypocenter} "
                    f"震度{intensity_label(q.max_intensity)}")
            line_size = next((s for s in (13, 12, 11, 10, 9)
                              if _text_w(d, line, _font(s)) <= WIDTH - 36), 9)
            d.text((18, yy), line, font=_font(line_size), fill=FG)
            yy += 20

    # パネルは角が大きく丸く、下端では左右が切れるため出典は短く・内側に
    footer = f"出典:{quake.source.replace('（P2P地震情報経由）', '（P2P経由）')}"
    if quake.report_time:
        footer += f" {quake.report_time:%m/%d %H:%M}発表"
    footer_size = next((s for s in (11, 10, 9, 8)
                        if _text_w(d, footer, _font(s)) <= WIDTH - 64), 8)
    _center(d, 268, footer, _font(footer_size), MUTED)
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
    """天気4ページ（+ quakes を渡すと地震ページ）。

    今日の降水確率・気温、明日の降水確率、週間の順。
    """
    now = now or datetime.now(JST)
    if fc.is_stale(now):
        pages = [render_message("お天気モニター", "新しい予報を取得できません")]
    else:
        from datetime import timedelta
        today = now.date()
        tomorrow = today + timedelta(days=1)
        pages = [render_forecast_page(fc, "pop", now, today),
                 render_forecast_page(fc, "temp", now, today),
                 render_forecast_page(fc, "pop", now, tomorrow),
                 render_weekly(fc)]
    if quakes is not None:
        pages.append(render_quake(quakes[0] if quakes else None,
                                  recent=quakes,
                                  local_pref_code=local_pref_code,
                                  now=now))
    return pages
