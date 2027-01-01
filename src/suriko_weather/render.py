"""240x296 のお天気画面を Pillow で描く。

パネルは角が大きく丸いので、四隅には重要な文字を置かない。
予報文は気象庁の文言をそのまま（意味を変えずに）表示する。
"""
from __future__ import annotations

import math
import os
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .jma import DayForecast, Forecast, JST, Warnings
from .quake import Earthquake, PREF_NAMES, intensity_label, intensity_rank

WIDTH, HEIGHT = 240, 296
BG = (8, 18, 38)
PANEL = (22, 38, 66)
RED = (255, 110, 80)
BLUE = (100, 170, 255)
FG = (240, 246, 255)
MUTED = (160, 180, 205)
ACCENT = (255, 196, 64)
RAIN = (96, 176, 255)
# 天気アイコンの色（Touch Lab のお天気モニター写真に寄せた淡い配色）
SUN = (249, 172, 60)
MOON = (238, 232, 170)
CLOUD = (166, 213, 242)
SNOW = (235, 245, 255)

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
            if ch in "。、！？）」』" and len(cur.strip()) > 1:
                # 句読点が行頭に来ないよう、直前の1文字と一緒に送る
                stripped = cur.strip()
                lines.append(stripped[:-1])
                cur = stripped[-1] + ch
            else:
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


def _weather_text_layout(draw, text: str, max_w: int):
    """予報文のフォントと行分け。1行に収まれば1行、長い文は2行に折る。

    以前は最小13pxでも収まらない長い予報文（例:「くもり 夜晴れ
    所により 夕方まで雨で雷を伴う」）が左右にはみ出していた。
    2行に折る場合は、空白の位置を優先しつつ2行の幅が揃う
    分割点を選ぶ。どうしても2行に入らない文はさらに縮小する。
    """
    for size in (19, 17, 15, 13):
        if _text_w(draw, text, _font(size)) <= max_w:
            return _font(size), [text]
    for size in (16, 15, 14, 13, 12, 11, 10, 9):
        font = _font(size)
        best = None
        for i in range(1, len(text)):
            left, right = text[:i].strip(), text[i:].strip()
            if not left or not right:
                continue
            lw = _text_w(draw, left, font)
            rw = _text_w(draw, right, font)
            if lw > max_w or rw > max_w:
                continue
            # 空白での分割を優先し、その中で2行の幅差が小さいものを選ぶ
            score = (0 if text[i - 1] == " " or text[i] == " " else 1,
                     abs(lw - rw))
            if best is None or score < best[0]:
                best = (score, [left, right])
        if best:
            return font, best[1]
    # ここまで来るのは想定外の長文。最小フォントで折って2行に切る
    font = _font(9)
    lines = _wrap(draw, text, font, max_w)
    if len(lines) > 2:
        lines = lines[:2]
        lines[1] = lines[1][:-1] + "…"
    return font, lines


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


def _capsule(draw, x0, y0, x1, y1, width, fill):
    """両端が丸い線分。"""
    draw.line([x0, y0, x1, y1], fill=fill, width=max(1, round(width)))
    r = width / 2
    for x, y in ((x0, y0), (x1, y1)):
        draw.ellipse([x - r, y - r, x + r, y + r], fill=fill)


def _sun(draw, cx, cy, r):
    """オレンジ寄りの円盤＋円から少し離れた短い丸い光線（記事写真の太陽）。"""
    import math
    for i in range(8):
        a = math.pi / 4 * i
        _capsule(draw,
                 cx + math.cos(a) * r * 1.42, cy + math.sin(a) * r * 1.42,
                 cx + math.cos(a) * r * 1.72, cy + math.sin(a) * r * 1.72,
                 r * 0.24, SUN)
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=SUN)


def _moon(draw, cx, cy, r, bg=None):
    """細い三日月。bg 指定時はその色で、無指定（透過）時は切り抜く。"""
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=MOON)
    cut = bg if bg is not None else (0, 0, 0, 0)
    draw.ellipse([cx - r * 0.25, cy - r * 1.08, cx + r * 1.35, cy + r * 0.92],
                 fill=cut)


def _cloud(draw, cx, cy, r):
    """水色の雲。丸いこぶ2つ＋平らな底（記事写真の雲）。"""
    draw.ellipse([cx - r, cy - r * 0.42, cx - r * 0.04, cy + r * 0.54],
                 fill=CLOUD)
    draw.ellipse([cx - r * 0.48, cy - r * 0.88, cx + r * 0.76, cy + r * 0.54],
                 fill=CLOUD)
    draw.ellipse([cx + r * 0.28, cy - r * 0.3, cx + r, cy + r * 0.54],
                 fill=CLOUD)
    draw.rounded_rectangle([cx - r, cy + r * 0.05, cx + r, cy + r * 0.54],
                           radius=r * 0.2, fill=CLOUD)


def _rain_drops(draw, cx, cy, r):
    for dx in (-0.55, 0.0, 0.55):
        _capsule(draw, cx + dx * r + r * 0.1, cy + r * 0.78,
                 cx + dx * r - r * 0.08, cy + r * 1.28, r * 0.17, RAIN)


def _snowflakes(draw, cx, cy, r):
    import math
    for dx in (-0.6, 0.0, 0.6):
        fx, fy, fr = cx + dx * r, cy + r * 1.02, r * 0.2
        for i in range(3):
            a = math.pi / 3 * i
            _capsule(draw, fx - math.cos(a) * fr, fy - math.sin(a) * fr,
                     fx + math.cos(a) * fr, fy + math.sin(a) * fr,
                     max(1.5, r * 0.09), SNOW)


def _icon_draw(draw, kind: str, cx, cy, r, night: bool = False):
    """kind: sun / cloud / rain / snow / sun_cloud / cloud_rain"""
    if kind == "sun":
        if night:
            _moon(draw, cx, cy, r * 0.92)
        else:
            _sun(draw, cx, cy, r * 0.78)
    elif kind == "sun_cloud":
        _sun(draw, cx - r * 0.34, cy - r * 0.34, r * 0.5)
        _cloud(draw, cx + r * 0.22, cy + r * 0.34, r * 0.78)
    elif kind in ("rain", "cloud_rain"):
        _cloud(draw, cx, cy - r * 0.3, r * 0.92)
        _rain_drops(draw, cx, cy - r * 0.3, r * 0.92)
    elif kind == "snow":
        _cloud(draw, cx, cy - r * 0.3, r * 0.92)
        _snowflakes(draw, cx, cy - r * 0.3, r * 0.92)
    else:
        _cloud(draw, cx, cy, r)


def _icon(draw, kind: str, cx, cy, r, night: bool = False, panel_bg=None):
    """天気アイコン。4倍解像度で描いて縮小し、輪郭を滑らかにする。"""
    img = getattr(draw, "_image", None)
    if img is None:
        _icon_draw(draw, kind, cx, cy, r, night)
        return
    ss = 4
    half = int(r * 1.9) + 2
    overlay = Image.new("RGBA", (half * 2 * ss, half * 2 * ss), (0, 0, 0, 0))
    _icon_draw(ImageDraw.Draw(overlay), kind, half * ss, half * ss,
               r * ss, night)
    overlay = overlay.resize((half * 2, half * 2), Image.LANCZOS)
    img.paste(overlay, (int(cx) - half, int(cy) - half), overlay)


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
    # パネルは角が大きく丸く、下端に近い行ほど左右が切れる。
    # 下部2行は安全幅（左右32px内側）に収まるよう自動で縮小する。
    if observed and fc.observed_temp is not None and fc.observed_time:
        point = fc.observed_point_name or temp_point
        text = (f"{point}の気温 {fc.observed_temp:.1f}℃"
                f"（{fc.observed_time:%H:%M}観測）")
        _center(draw, 248, text,
                _fit_font(draw, text, (14, 13, 12), WIDTH - 56))
    text = f"気温は{temp_point} 気象庁 {fc.report_time:%d日%H時}発表"
    _center(draw, 270, text,
            _fit_font(draw, text, (11, 10, 9), WIDTH - 64), MUTED)


def _slot_key(now: datetime) -> datetime:
    """現在時刻が属する3時間枠の開始時刻（時系列のズレ判定用）。"""
    start = now.replace(minute=0, second=0, microsecond=0)
    return start - timedelta(hours=start.hour % 3)


def _window_slots(target, now: datetime, step_hours: int, count: int,
                  available) -> list[datetime]:
    """時系列パネルに並べる時刻枠の一覧。

    明日以降は暦日の0時から。今日は現在時刻が属する枠から
    count 枠分（翌日にまたがる）を並べ、過ぎた時間が空白に
    ならないよう時間の経過とともにズレていく。発表直後などで
    現在の枠のデータがまだ無く次の枠から始まる場合は、
    先頭が空白にならないよう次の枠へ寄せる。
    """
    if target != now.date():
        start = datetime(target.year, target.month, target.day,
                         tzinfo=now.tzinfo or JST)
    else:
        start = now.replace(minute=0, second=0, microsecond=0)
        start -= timedelta(hours=start.hour % step_hours)
        available = set(available)
        if available and start not in available:
            future = [t for t in sorted(available)
                      if start < t <= start + timedelta(hours=step_hours)]
            if future:
                start = future[0]
    return [start + timedelta(hours=step_hours * i) for i in range(count)]


def _hourly_slots(fc: Forecast, target, now: datetime) -> list[datetime]:
    """3時間ごとの天気・気温の枠（8枠＝24時間分）。"""
    available = ({t for t, w in fc.hourly_weather if w}
                 | {t for t, _ in fc.hourly_temps})
    return _window_slots(target, now, 3, 8, available)


def _pop_slots(fc: Forecast, target, now: datetime) -> list[datetime]:
    """6時間ごとの降水確率の枠（4枠＝24時間分）。"""
    available = {t for t, p in fc.pops if p}
    return _window_slots(target, now, 6, 4, available)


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
    text = day.weather.replace("　", " ").strip() if day else ""
    font, lines = (_weather_text_layout(d, text, WIDTH - 28)
                   if text else (None, []))
    two_lines = len(lines) > 1
    # 最低気温（青）は最高気温（赤）の右に並べ、縦に積まない。
    # 空いた縦スペースに予報文2行を収め、時系列パネル（y=172）に
    # 被らないようにする（以前は2行目がパネル上端に被っていた）。
    if day:
        draw_weather_icon(d, day.weather_code, 62,
                          92 if two_lines else 96,
                          28 if two_lines else 30, day.weather)
    if lo:
        _right(d, 228, 64, f"{lo}°", _font(30), BLUE)
    if hi:
        hi_right = 228
        if lo:
            hi_right -= _text_w(d, f"{lo}°", _font(30)) + 8
        _right(d, hi_right, 54, f"{hi}°", _font(40), RED)
    if lines:
        if not two_lines:
            _center(d, 140, lines[0], font)
        else:
            y = 124
            for line in lines:
                _center(d, y, line, font)
                y += font.size + 2
    # 3時間ごとのパネル。今日は現在時刻の枠から24時間分を並べ、
    # 翌日にまたがる枠は「翌」付きで示す。明日は暦日の0〜21時。
    d.rounded_rectangle([10, 172, 230, 242], radius=12, fill=PANEL)
    slots = _hourly_slots(fc, target, now)
    xs = [26 + i * 27 for i in range(8)]
    hourly = dict(fc.hourly_weather)
    if not any(hourly.get(t) for t in slots):
        _center(d, 192, "3時間ごとの天気は未発表", _font(12), MUTED)
    for x, t in zip(xs, slots):
        label = f"翌{t.hour}" if t.date() != target else str(t.hour)
        _center_at(d, x, 175, label, _font(11), MUTED)
        word = hourly.get(t, "")
        if word:
            kind = _word_kind(word)
            if kind == "rain":
                kind = "cloud_rain"
            _icon(d, kind, x, 201, 8, night=(t.hour < 6 or t.hour >= 18),
                  panel_bg=PANEL)
    if mode == "pop":
        pops = dict(fc.pops)
        pop_slots = _pop_slots(fc, target, now)
        week = _weekly_day(fc, target)
        if not any(pops.get(t) for t in pop_slots) and week and week.pop:
            # 6時間ごとの降水確率が無い日は週間の1日の値を出す
            d.rounded_rectangle([16, 218, 224, 240], radius=6,
                                fill=(16, 30, 54))
            _center(d, 221, f"降水確率 {week.pop}%（1日）", _font(15))
        else:
            for i, t in enumerate(pop_slots):
                x0 = 14 + i * 54
                d.rounded_rectangle([x0, 218, x0 + 50, 240], radius=6,
                                    fill=(16, 30, 54))
                value = pops.get(t, "")
                # ズレて表示されるので、どの時間帯か分かるよう時刻付き
                text = f"{t.hour}時{value}%" if value else f"{t.hour}時--"
                _center_at(d, x0 + 25, 222, text,
                           _fit_font(d, text, (13, 12, 11), 46))
    else:
        curve = dict(fc.hourly_temps)
        points = [(x, curve[t]) for x, t in zip(xs, slots) if t in curve]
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


# --- 震度分布地図 ---------------------------------------------------------
# Touch Lab 第7回の写真に寄せた表示: 上部は震源周辺を拡大した地図
# （青い海・グレーの陸地）、地域ごとの震度は色付き四角バッジ、震源は
# 赤い×印。下部は黒地に最大震度バッジ＋震源地名・M・深さ・発生日時。
# 海岸線は Natural Earth の実データ。バッジ位置は地域名から
# 都道府県の代表点をずらして置く近似で、観測点そのものの位置ではない。
_MAP_H = 200  # 地図部分の高さ（下部パネルは 200〜296）

# 海岸線データ: Natural Earth 1:10m land（public domain）を
# world-atlas 経由で取得し、日本周辺だけ切り出して簡略化
# （Douglas-Peucker、許容誤差0.005度）したもの。座標は0.002度単位に
# 量子化し、差分＋zlib＋base85で埋め込んでいる。
_JAPAN_MAP_B85 = (
    "c-kG936Ld6edaSOvnn&IDzhrHj#uZadaqvhJNxzddZxSQ=sBbwjb=s~Ni(Avi9;MlSlElfu)qc^(t<!ILY4ptOlV~wb_uK{Scg{&"
    "f&~_{Aj=>Ng;ri`6|7CjLJML73nK#-o3jz!(H-6Wsx$w`_x-;2?oZ)IKR}=P7YKv8GfVlFbUq2cia_b6wk$}{Nq>)4i=EbjwJamP"
    "5zU#%v#8iGrG>gxw?etPEEq5H{<#j&e_(QD)-EMGvzZBk{ze+y3&&~HXA8p!(t{_~<87vrd36<^HrwNv750d!4ZE*QH_2jq1!ku0"
    "fldz$mfQjAmdPAkRYO*G*tnVNpJ9F6A6@6lf~$0ZqEii*lDU1vEfh!d<M=*^FD3cK+$|t0(qz`|iNaj!h<IfbPu0aN6CqHJf9S-e"
    "1J+j4sW&&T3S+`Yd4W{j23adCvVo{O1C>mC7x+gG+lf*jvqNfRk?o>UyBFGSh7##hdxWb3xvxH9XWxe%W+mC-q8qPRfO0Hjpu!~R"
    "eH^|e`V3qsNOGyYJRjwU79-j{u;)06I0O;rsky5&?F{frdmD6vdOsdV6>_L2gGM&MF_DxAI*sW$(x5gH{TNJqIIZIlsmR7Lqi2kq"
    "RcW6^h=q<xo!Nd8%p$Y3SV0z9kwe5<Qt!q-!VWS;;Zl~=4U#K?>$D|~92Ta6`RQihlC?NPLaeD|z(oMKqS%bam}f;zlF}q#nGoJ3"
    "05^hRkF%Az%op+X9f5bQ0)?7~;eqK!0K%3Z1v&M43c*5PL>Z7Cu|dHMvK(Q~NfsN}Wf#sb93jozZ?Gf$Y2rrn?vib{gV1RAECTa{"
    "Ox$hhj_a1wqjlUSE~T@gEL7p+Vl0r0%Yj)dg+k>h6uY&j0$JInYun|7gud!7`8Hb5sF<0^k1(>8YGdUhm%2S{*O_B5MyOOQ#F#KI"
    ";aM_)H5F45E|<A-Ag9R3whJw<W)pwVQ#j6y5c<*vZV}sUg)-L`F+B`pUyp{Bk<2}UNHDQfDTu;FM#Ca(Q=6q5u7ey7KpJ_-TSBN~"
    "RqNLbN@3gzqawPBtkBIBD;y+;tsWnMES=x$_MM!j`3yw_^?hlY!-^oUkJ7LOotA%~C%555jil@UetIxbFe+KoFQZ}2Gckh03Nghp"
    "95R|vL!^q>hTB#-aV|qagYvp10QF)^F@Z5tYD%ypao-s?%3Byu49hf~)j;wEOcuCAm5It2a!ERKpcPaNO!wPP29%6sWPZnf=x%!F"
    "9R`bbF5SqbZc~C)%-jVGsB(#ls9as>#M}zZK$286G74Il_;@tvg1Hd;U1b2<v$uSQ;Ib9;*$rePm9aGSB5;wK>>{#|=FkflQU)AX"
    "h}p$pkXd?&+zsBS2sU07ojof$xIt;tL1X`tPPGu=VKO^4YaFaH-%cnCEzn)APsMq6HJr;NiXs63S+I~l?E-qT=sO(Gf)X&BFt>%A"
    "h_Ki(E7~L+QQm2S*zu&{3g9E(v8u&pZYy_0giKWhp1~AO#))hnQc-pCBGh6;+EM_apq(JC8jhlw<F*Vw4HLaO?fgg@i`ZWuLDxPJ"
    "a(A!I9EL@l#BGjPOx9K6bfML$naYC1uw%IC7G-WnAX;p@r(HX~oPzeGhl+v@vZC+@H3Ac54V)yd(dA;hP}3Oy&e7g{2x)zI{q(wu"
    "dw5BY?Y@y-1t0t8cGoTz*Ux9Qy&L)c(6nv)5A}LP){4C^yBXR>Hi61gg|PItxxn3?I~-C(n2!z%#b#1^_T0hph@)`Wy}DkvKL)Em"
    "gYN6%#CsHGOQ9VewuLxX9O<q(k3-xe)CqMtupYTK>4nJEXU3Z~67P$ZyE1MMfk(KsBS&^-yFd^l;19Yq5+)&$0ln=!wrww3rmP-J"
    "9LoYpj#A39SZ(Sx%Uo6#9CZ{B30PL<0JPneLCi|W)E}{Vxtqiw%pFHb%lB)lqS#PUn0hX7)W$R>g*`lIgGt)6lvl*H0bFUjJ>+Vw"
    "Ztv*|=?{_P0Mk(nJ0Z^2>7LHYC7WQa=~+cDnVeo(%jQMGW5XJNo_qOboK00P`+#w$F+F_w0}#YgsC5!b!McvNEO$-D4uo3TiEA%q"
    "ZDRMPOrWgYy>>Lv$Em?vmfF^Q{V<$N9NRGit;$Zt`?%u7BOSM;fHQ1G2kc!ze+=}Z$ly>d!iujR*V-GUgmip!x82T_zM~pt29;!k"
    "?kaQ8>W@|D*ut^$i_lPEt+J_I!_ZD*cO`xp)=$HW?}ta0M%(Q2_=@RUuYK$8BAFbWU)mhB>ph==YQAni0pGWc-!eTofBm_5zWyF8"
    "PW0A~+zzw)-1g?tcRpg+=X_m?+O69wUxe-tp&U8uTe}z45LML~w0sc7z9lJ`zF{20QPS%kdyAOBFr51Dylfl2k7wN9z&IS#2^L9A"
    "d)q77vDUFsOa^}M^6+webY<vbr}k;6O>G$xmlHCIvSoqn9*s>U+!2`C6of13;axFk3lYcG)Eu<z7C)YyQva$LuE-^0eX80-i&cll"
    "2Jl@AS#cqt&3mSZ6frqwCju9Vbj0-;>d7(nu6i16F0Vx*0<F?Aec=SNv`LS<o#-TMB=;5tSaWSW4Nth1UAXJp`)EiKDlB^Wt|M&Z"
    "U47|^&ID|$tJZ<`W=as_PPAHmT(3F14!=gcqy8vdzhP32Y&YlyuRVhU#d?Rbbg;kE@x6J^4a$@Sv~_fE*Rh8(FNSoS9WVkd!Y#DL"
    "Balz$GlOVT(_+pB9l&O*`*S_cMl4hkOV8xPWwW1WZ0|TW*9+V_RH>i?K)z&vNO~m+u;IC=224iIvbjCPS_Nl9I_u>!0xWSTBk1*5"
    "y1<J&5#T)5wpQw0CAM<=26yP*;-bjq#WDkX53H^&6ECu)++W&Um`jj%Ry!94QV3O{h8sMI7KGPAo<nn+b!~-gC&yAI4ju|mcA6xo"
    "Ry>SF!Dt5!vt?_CuSRTHf@p<n3YDx{tpV_IuTxch*$n?RIVCRLcc!=m1U!u^`wl}F7hDsK*%{t6`Pot*I^R0GcrV;_-0ScibrDOK"
    "XX4%4_rkm2U&8eRwS$@LRK*Py@@H&+^Y&94m(2ZMaar^x9_f=shR1bjO;_^N;L)4xvW23SjKKc6bc~v+bIR1UNye&Wpm2n`sz$cp"
    "afHQ)*SISaJQ!tK3H0Y7tw*s9!nl|^LYULHtZZMb?_Y3W_I7qVh`SXonM#KdqGO-6F2D!}NOH-2BVjIy2G=kS_|9U90vhpA1ggg7"
    "Bu?3J+o7&)s@4G68j^L-cw@9Qcvw;eJ0=+LBC{iRyiY?}xQj?J!~Yppt5H+JWwF?Zs_*UUn$fao)kHg1V|M!9!ts>nmBHj3?Pwkl"
    "H|#G}rDe3r&_F4H^L?Tw-8d6KW^5^$UQFf<-+uG8H~3r8GVI9KLMdTsGY|^uBH8>A+~4fA^M$>atwtBoATxzt;vu~QuAg*w!0YoH"
    "+P6UZZuUvz_@Z&#=^c#2-q04e!-H|55SpXVnvW61rR}#DM+}X1N0>$Cq^U(7_aSH8j#x#<BWd9*9-wUTxV$JXGsm9W5WCu1;SWbW"
    "UF(B(cY1_Qxe=|B9>?xtYND6{(7M#vKa@>KB*T)mqUPio@5**g8kb+eCUZyo`|<%O7Hi}(ve>euWAhA_smMWRE9ldR0=EZhZid37"
    "p$1(XArMrdbaFGb;+`}%0)>FXoW(#w>9e3OWbS%nI_p$mIcQ3hCz8pOR9V#lW`?Xl|91vD+;l7%w<17dXmOKy7H{><pw%&&h2wt$"
    "Nf|NdMHf7ZU2@>kD6O<%=*2{#@R7I?im$@;jR{UzIIBgnhcb6(KwJrPzcP@jM4HI?Ms0Ch+gyl&V0N8E7St`?qo_}kEfscsixk@c"
    "i`Kk^&S+S7tjXH-$y-ma?*?7X3qDqO&0BK2mD6v}5J)R+ehmxzxkX|LVe1x{=W4@<lFI(~@ahHoM#v;Bc?+YMYkcOg>Qrt7Wq?@;"
    "-;t<boi!v%59JnWYeCwd=Vqf1wTOmNBa_s@tgCPhT?csmlJb%+9DlouTNO^HEkzK)FeF+nxOsLijUsrwv%VSGm1b#%kbKs7{^#^p"
    "PZ(2TBa`)s4EFLCFL8^^G+cH%u35pczf9f;cRJTNS^?w|iFgBf5V0LQYdm?<*>9%`b^CO#Oy{UKDu?V2m>oA$r?O5a(R^dv2Gcv>"
    "@_q2+b*Juy*B#jP-h1KeKM3UzExK>)ypaXDbQU<@=*nVw{yuo(yKwCX@Y*xse}b?5gIB-VJ~@~z-7tEUe+r!C@0j~6e9dC3G0!fX"
    "J)^}3M+vqD#1>nbC)nV#TE`arv*bED^!jO2ZCuivBn$3B(Yn6>yC;=-Hw+csSBd=K{&{)T@m}!i=!DjHlN@p`+toP#1#T{b{VhjO"
    "Q7AK%?y8aJ>E4rbhrDRczKm5>@ZPdYJF}gzVO#aaAEG#06Z_V;?NQHgLo$k8+Vj?^Ulq$2ce2-a$Lps?QJ0O>{Q6OQ3MTxhJE(gD"
    "@gBOpR@3fEtu|*Nj9qt{sP&^a!K-nYws~)1ZD*-$v-$eyF`d}#BE~nvox`g~TD|;j^mj7bl$G-Cfz75kHaWbOv?o`9>7lEg0)*{e"
    "x`b7AFdmIo-Z#HlZ*HrpeHDKk+P%x)I(-P@34c%iuFjEv2Oo!gVoz#KDPh7^Ky3>R4yNea@LlnG0y34Y#LCHrg)^9a4!-db<38in"
    "AA+^Fvh_{)$FR%i7x$INwoWhh*yecMQBBf%03Lc49suS^%1N&jePIuR`=L4Mei(wDqk~lxEv`7dcDApe$}#hBtfyviC12;aL+|sD"
    "O|41zH2gDoKfG#saNk5^da7q|9L?=qN*0;-_ILDmv_hQ0(cr-Ky1`0r{|W4MrfFqvjY`Z2)~;xo5-p|gbXHo}jRX{@53Z;p+Xph?"
    "z4B%9!cSlo0W%?-1CN^r-2L-)yrRuwDufmm?}10i%RhyRTj?d?0nUW5IJIgDuoD}JQ!D7nCq6<SxZlvpN#=xjxaF97Z$n~8<d+WP"
    "MjoHOSP}n;o9V5O8`yE8DjI{6MbDBpvSWj1G2O#~RfPqz|JSqR{9i%7K%lg>K8Pr$_SEe;{E?rMuRjGX!km8E>UbD>GwxxjK<0*5"
    "K<oT3$y5IuYWyAc&9T@wbzXRxJoal?6B?v@CE}C_teEX|T}6NR4SM^n2Ca*@3slRiT0sfjoAo7bGb+!qbaW6p(OdJq*veK>B)Rj-"
    "FX-J*8dE@Zy2WxMlDc4v?Uf|6_~-ry`OeqiCfwIDTKlj33M{0p!=-7tv7<xH8=}wuCAs<Q&|tf+?EIT5*NkIJr7~?yaYLEVIjL}s"
    "B3}Z%^+HTfIFJ2+eD51@GqoI(>}Btz>OH(&d-YbGi)VgDKJz!Qms))8z_=wb??o08w2<rK;JTK?<ms=FM_+(|M;_aIU~(gzZ@@x8"
    "FsP+=3Okl-wsjLk?Vx8~AiAlUwMHi3@}=L9&;1nUSB{%hUc(jz6aCX{eTpZ0Lg3m-FmdYEfb?GYEqVDobTwNgea`7l+TdjwX?!=M"
    "3beR~T3R$5E7fzvH_Rx~Uv#qM6VO)XzGG?~EII9VTMY!J6aR%@k@vp>r^4l(VEC#sGM6fTCC>*|7~_@sBW+zkr}+8H<iS^9(Xxm5"
    "4j2V3QZ83KO1DZ0#J*(?M6bOmY`dZnkyMW2E)g{BZI&wo=XFJM{zdZOZ(*Dwvv2en5&`y*=_Q(rC2#5-=&(vfI<(mkm!ifY@9K!<"
    "t5|_}?nK>AaHl4gXU^H)++*j-GdCJG+85ga37R~BQs+{<Tv}ipV06^dKsWP&I|%hRf``^XVUQ{d)`r$rJ$H#1P?O9F9?i@qyXPfx"
    "(+3SYZpOAgOtd;)Y=VYVHtp7x!kCt!%3{O@b%@v2ZIK8rZ0-U-IsXgt;)jfk=%(>SZ8tz`o}Mznw2?W*fTtO(Lue{Bu-Rd0MmVUw"
    ")~&bD$3ARGo*xuRMvrKV^+7KTp^Dc*)saT!u+_1JG*1)4DA%i*J@9k#{A~sn1;A!m(mZ!8V)h-x=E|IDa)@GPNMfAp-V8$q(-lF4"
    "3qlTp@|jQ5FWzY+9&lQ@Tr7jx0ds7$l;h@g|4p4)XGc><>c(}$qS%a+fsSVM*gMyYdVM{dtZjVZAIT$k8d(HbXJ^=nN}NX$dA*RO"
    "Sccr>RhbgaO`)=56Bpc)fdlX)3aF>UnVTYssoS&gfT&3uVa_>3Zm}8rGLfjhb`utDWtbG(BOFJ_<4l>r;ZnW)QTnA%8oq~?bzj}c"
    "G)<wS+ac?~2p<vZswr>^9iTK}fBKvB1CJWQ8E!b2%ocSiLbAzYtma3XZtGjWrcXYl?_L|NafA9ngqwWE^^tfZE3lZjBPYi81iy2s"
    "z_Hm@0=joSPG9<=L3!F4YFaxrk%<U-*lYLfgDv+re?@QodqZg*<!_8OOks(+P2=KfqHvr?&)!FWb%%k7TcI+VaZwsE#gx&=Y{n9T"
    "X+)PzN4OU57Uc5U{=j+ifg269DpiEIjk1F942#UP-hUUpQ)_p`TH_(u^ke*^kI;|ZZvY&V2w9)_5q;%p;{>b7jj+Hp2G(!BPVWD2"
    "Q1Bqoc|5i$dFXNa<Ts$jDyARMb+ek1hi{~JKMG^db6DPYX%>g{{8RMFAHcSyo7m9|>&mR=)|Y-kp8f~e#TM5z?Xezx?w`n)ehhKm"
    "4v4vdqs&Z{OYXjf-t=LkP9<FSC8EBt%$vVXpSj(rW3-$vcp<*$BlMyB4A<RV%>euK&**oaG<u#2mU-D?82jtRjc^Hl=P~-klMwk9"
    "Hoy5CIsZ5WdCN>~q^w{41JP%rfTS`_qZSdL|7UXZi!d{l9%F5dPK2aFu{85u2r_P4_|Ctk4}2901DlMP&wrmj`fbQ<5XT5J^O+mz"
    "vyZ|8Qid+P_~rjYp8r0)@D>+gIi}zKzvMss0D{0YIcP$|ZVLg;pFBlxeG<aLvbC)S_@$@l_x>l80$VmjKlw3v=5L@CF^V64iQM`e"
    "1WFh*H(&lo^1UBJU<qJzj_CcrBzL|54bvo=c75SPDloeHJM>d8LfuG4^zVOj9tzV50wgJN6NP^A-|4sh1sclF>2u$t&wf~sA@OqP"
    "*vR*NWmu2BNWS+`0|lJPE~;z8di3k`p>G-3s<jK7tYqY#C&-=OgrelEF(qbhGH>4g_vE?9pxknN+@k{Budnj-h0-$i&99JOJr8we"
    "C)^kpQCrzP)OOelUm*|v1RgTi=T{5`EQTYFctRiiDtZ5TXn4DzM{<nYL~Q2Xo%#|lLlYTub6!WVkh&f;HD4HhtYS3LD?q;W&*Y)s"
    "Kt+HfgPftn_W7N^CQrTsEfb`=lO`te|G(Yug?^Y=f{`a~qtE>ox}KxqhbWw2%x?Y}`O^ChtJTWKF4`R<QL?Uuy@!8BUeG_TxCB8<"
    "8MKw@@U45MU@VdALOV3ipC|Wxzz|gw&4fs(7W$_?Xea~g`yW8q?&)-IJ$O5P_7($kr>Qu%tju}-BlMM94NFIj)uA+*g=?kZii#N1"
    "o9>_=yG=^~*4irxpv!UWvM=9Be{`EcslLjr<5bubhP&olFWo}lf4gBt%X1eVQZHFg+;d?|T&95_;6k<WXC9!h+-~#|B^zlz_;LFA"
    "I}C@`epjQj`L#c#U%$f;7V;uT%i@>+l>X=rEh&WOPHI>``~rRCF2e?b>wL-xu%CX2KJcKys<W-}619{w5}8x@0<*unl|J@8BWvkx"
    "DYQL??TM}HhaUY4a{qTBU|M`X@fYO5@4^aUSC8oZ-zMLF6xyZ<-Isqs9)20BSt=K<?6jI#2TV(Ji*`>4pKJa2*yB)Y6^`8Hs|8Rp"
    "1D=OTro*9&{kwlop88w8K(WL@NuoGtdGQdCQQk%V6q|AiWho!{GWp!|ux{K|Dru<8DN>G-yxV7yMYEzF*uudb`Kd?9BR|&WDm>uj"
    "+PQ=_s(!5DpJGR#sikd2$0~N$x9Itsj3cFx<HZFv-h+HsU&w##Hu|w!jmVvW)S48w&$8H0u&$$HJ9sX!FT8WWKJg9u%t!RJs*cW-"
    "O$D|RJ$WYvFaDJL`CSG{wK(8#b(ca>TJ{3&?8pezp%gT$9PV3wW{C;6_ICOs7>4mdbtEWjvlifR&6E}TcIcU_szj;m6t4Z$E9CQ^"
    "H53DBYeBNq>Stzb31!nS{DMCG14EFs)w*DURE0gj?s|!S@dt+Ml}1F&OglAJPEE}({gVFElLq!q;lftp(Bm(VFZ?ysv=HSBKsv_k"
    "qLWV9_e~Nku*TZCsN+ESD#AU3#Z1fwLy5L@xLH2MI+n9y<cpD%1}8GzG4Z^-_Clw_se-<5x1-ZIq4rUljjkVMHED18#3sky0)6hJ"
    "n8)VGUT-tCGVc~gc85of?d<x(FUUjBLLrH!p`Ft4a$XK+eP;G4b%>LD(`KtgQE3Gv2|#pqkLiNKahb=#bv@-OGo#x?6%9zkOieUU"
    "Zd)SOP=d3z;b;??Kexsj%mmU3Qxg{p1+!=VEB*8TXuJ)ZyT-F-=N<dsTn@3LuzgtJ&CNY|`y$EP?)Kr=zU}I@?Ve%r>fbKE#;PdT"
    "^SPJl?SE@rACHgcY#eR`&3LQX>qw2S`^|_|f$V$)o@s_?%rwtNrsQlcZI;sm<dS8=$(!VH7K0wOnsCSQrl2R=T`@o1jNfxK?#6h~"
    "j<-YK4fhmuP-K_S+jXqm(Hq{gZS5PM?$_q;e(hHF+}{~XV<c0#5&VI*f&K^{cojP&x6(8FKLp>Ko2zqgGWtQD@FevYw0Xk7k}*Sk"
    "t6z?H7G5*F?$Z62?L>WdqqBF`>^&*Ci+oWW+m!QkUO;<pAbVXFOV?@FcwgD0hY!=im2oQ+^~Bn4>X@|?^}6n~yIHq;Rt(mtUE`I!"
    "ZA^=E*T(MKG9dCcUDFY*I6Sc}O6=u&5sZ6z7oLalQntM(rg3|Fz9<G(yZzdvhkI;&4tulw7URKB(a(I?SaDtROo#IdF|UMXo<br|"
    "E-ZVcK2tO7Gf?(B`NHD8(A>|R&hEwl;h~FpJqz>1>+V=*!<PCW)OqjSi#)>8b1vachd}IeDp|h|`YOK=bNZ#7b7s08Xtg#jC3B|P"
    "k1J2kkwz?-jSle!alqW#Fs!sskW|Qe7)BZfnBrhjXP3rZnAdxflMolDfBz)9sO|Gr3IoMEI;TqAHx{a-oX*^+!$Gz-k}-DO2w0hn"
    "FYL;)=C{})cJ33#q3I{qz{E}xDHm$zuiaErQ-xYOyp58+ameZW)U9<Em7EI@EA6rz7<T6N<1OM@e+(~`t=zKI$uY-Q>^ovJCFrYF"
    "5x;9i>GW5$yU826$9Ag$+04$3ERgsy7@XU)+jTRfas${k67lJ?OV_OA3cfa@>WDuu*NxXkYwaTkt&mR1W>hS+xmt+|<YVO(_7%I&"
    "4YJ<AwvB^njeDjll&49^a80pSpk8;q;`w$O%XL7#URr?6--fmAhlV3lrTr_IGkAb{sDB8Lz0z%B1oX4Aeoqp;sh}E`UgVSA1~7B-"
    "{{Z_Ftk("
)


def _decode_japan_outlines() -> list[list[tuple[float, float]]]:
    """埋め込み海岸線データを [(経度, 緯度), ...] の島ごとの輪郭に戻す。"""
    import base64
    import zlib

    data = zlib.decompress(base64.b85decode(_JAPAN_MAP_B85))
    pos = 0

    def varint() -> int:
        nonlocal pos
        value = shift = 0
        while True:
            byte = data[pos]
            pos += 1
            value |= (byte & 0x7F) << shift
            if not byte & 0x80:
                return value
            shift += 7

    def delta() -> int:  # zigzag 復号
        value = varint()
        return (value >> 1) ^ -(value & 1)

    outlines = []
    for _ in range(varint()):
        x = y = 0
        outline = []
        for _ in range(varint()):
            x += delta()
            y += delta()
            outline.append((x / 500, y / 500))
        outlines.append(outline)
    return outlines


_JAPAN_OUTLINES = _decode_japan_outlines()

# 都道府県コード → 代表点（緯度, 経度）。おおよその県の中心。
PREF_CENTROIDS = {
    "01": (43.4, 142.5), "02": (40.8, 140.7), "03": (39.7, 141.4),
    "04": (38.3, 140.9), "05": (39.7, 140.4), "06": (38.4, 140.2),
    "07": (37.4, 140.3), "08": (36.3, 140.4), "09": (36.7, 139.9),
    "10": (36.6, 138.9), "11": (36.0, 139.4), "12": (35.6, 140.3),
    "13": (35.7, 139.7), "14": (35.4, 139.2), "15": (37.5, 138.9),
    "16": (36.7, 137.2), "17": (36.9, 136.7), "18": (35.9, 136.2),
    "19": (35.7, 138.6), "20": (36.3, 138.2), "21": (35.7, 137.0),
    "22": (34.95, 138.35), "23": (35.1, 137.1), "24": (34.6, 136.5),
    "25": (35.2, 136.1), "26": (35.3, 135.6), "27": (34.6, 135.5),
    "28": (34.9, 134.9), "29": (34.3, 135.9), "30": (33.9, 135.4),
    "31": (35.4, 134.0), "32": (35.1, 132.7), "33": (34.9, 133.8),
    "34": (34.6, 132.7), "35": (34.2, 131.6), "36": (33.9, 134.4),
    "37": (34.2, 134.0), "38": (33.8, 133.0), "39": (33.5, 133.5),
    "40": (33.6, 130.6), "41": (33.3, 130.2), "42": (32.9, 129.9),
    "43": (32.7, 130.7), "44": (33.2, 131.4), "45": (32.2, 131.3),
    "46": (31.6, 130.6), "47": (26.5, 127.9),
}

# 県の広がりの目安（緯度・経度の半幅）。地域バッジのずらし幅に使う。
_PREF_HALF_SPAN = {
    "01": (1.55, 2.1), "02": (0.5, 0.8), "03": (0.72, 0.62),
    "07": (0.62, 0.72), "12": (0.55, 0.42), "15": (0.62, 0.92),
    "20": (0.78, 0.62), "21": (0.62, 0.58), "22": (0.34, 0.72),
    "28": (0.62, 0.52), "34": (0.42, 0.72), "35": (0.42, 0.72),
    "38": (0.42, 0.72), "39": (0.42, 0.72), "43": (0.52, 0.62),
    "45": (0.72, 0.42), "46": (0.78, 0.68), "47": (0.5, 0.85),
}
_DEFAULT_HALF_SPAN = (0.42, 0.5)

# 方角で表せない地域名の代表点（緯度, 経度）
_AREA_POINTS = {
    "伊豆諸島": (34.45, 139.35), "小笠原": (27.1, 142.2),
    "東京地方": (35.72, 139.62), "多摩": (35.68, 139.35),
    "伊豆": (34.88, 138.95), "能登": (37.28, 137.0),
    "加賀": (36.38, 136.55), "越前": (36.02, 136.25),
    "若狭": (35.55, 135.75), "丹後": (35.62, 135.2),
    "但馬": (35.45, 134.8), "播磨": (34.85, 134.75),
    "淡路島": (34.42, 134.85), "紀北": (34.25, 135.35),
    "紀中": (33.95, 135.35), "紀南": (33.65, 135.55),
    "隠岐": (36.18, 133.27), "対馬": (34.42, 129.3),
    "壱岐": (33.73, 129.7), "五島": (32.68, 128.85),
    "奄美": (28.32, 129.4), "種子島": (30.6, 130.98),
    "屋久島": (30.33, 130.53), "宮古島": (24.78, 125.33),
    "石垣島": (24.38, 124.23), "与那国島": (24.45, 122.98),
    "渡島": (41.98, 140.55), "檜山": (42.05, 140.05),
    "後志": (42.85, 140.55), "石狩": (43.15, 141.55),
    "空知": (43.55, 141.95), "上川": (43.85, 142.45),
    "留萌": (43.95, 141.75), "宗谷": (45.05, 142.05),
    "オホーツク": (44.05, 143.55), "網走": (44.05, 143.55),
    "胆振": (42.55, 141.55), "日高": (42.35, 142.55),
    "十勝": (42.85, 143.15), "釧路": (43.05, 144.35),
    "根室": (43.45, 145.35),
}

# 震度バッジの色（順位 1〜9 = 震度1〜7）。記事写真の配色に合わせる:
# 1=白、2=水色、3=青、4=白地（生成り）、5-=黄色、5+=オレンジ。
_BADGE_STYLES = {
    1: ((245, 245, 245), (20, 20, 20)),
    2: ((125, 205, 240), (20, 20, 20)),
    3: ((35, 105, 220), (255, 255, 255)),
    4: ((255, 243, 205), (20, 20, 20)),
    5: ((255, 225, 0), (20, 20, 20)),
    6: ((255, 145, 0), (20, 20, 20)),
    7: ((255, 90, 40), (255, 255, 255)),
    8: ((225, 35, 35), (255, 255, 255)),
    9: ((150, 20, 90), (255, 255, 255)),
}


def _badge_style(value: str):
    return _BADGE_STYLES.get(intensity_rank(value),
                             ((120, 130, 140), (255, 255, 255)))


def _area_latlon(pref_code: str, name: str) -> tuple[float, float]:
    """地域名 → 代表点。県中心から方角・地名でずらす近似。"""
    for key, point in _AREA_POINTS.items():
        if key in name:
            return point
    lat, lon = PREF_CENTROIDS.get(pref_code, (37.0, 138.0))
    half_lat, half_lon = _PREF_HALF_SPAN.get(pref_code,
                                             _DEFAULT_HALF_SPAN)
    # 長い方角表記を先に見る（北東部→北東→北 の順で誤判定しない）
    for word, (dy, dx) in (("北東", (0.62, 0.62)), ("北西", (0.62, -0.62)),
                           ("南東", (-0.62, 0.62)), ("南西", (-0.62, -0.62)),
                           ("北部", (0.72, 0.0)), ("南部", (-0.72, 0.0)),
                           ("東部", (0.0, 0.72)), ("西部", (0.0, -0.72)),
                           ("中部", (0.0, 0.0)), ("中央", (0.0, 0.0)),
                           ("北", (0.62, 0.0)), ("南", (-0.62, 0.0)),
                           ("東", (0.0, 0.62)), ("西", (0.0, -0.62))):
        if word in name:
            lat += dy * half_lat
            lon += dx * half_lon
            break
    # 同じ県・同じ方角の地域が重ならないよう、名前から決まる小さな
    # ずれを足す（毎回同じ位置になる）。
    import hashlib
    digest = hashlib.md5(name.encode("utf-8")).digest()
    lat += (digest[0] / 255 - 0.5) * half_lat * 0.45
    lon += (digest[1] / 255 - 0.5) * half_lon * 0.45
    return lat, lon


def _quake_viewport(points: list[tuple[float, float]],
                    epicenter: tuple[float, float] | None):
    """地図の表示範囲 (lat_min, lat_max, lon_min, lon_max)。

    バッジと震源が収まる範囲を、震源寄りに寄せて切り取る。全国表示に
    ならないよう、最小範囲でも震源周辺の拡大表示にする。
    """
    pts = list(points)
    if epicenter:
        pts.append(epicenter)
    if not pts:
        pts = [(37.0, 138.0)]
    lats = [p[0] for p in pts]
    lons = [p[1] for p in pts]
    # 地図 240x200。経度1度は緯度1度より短いので、縦横比を合わせる
    lon_per_lat = (WIDTH / _MAP_H) / 0.82
    lat_span = max(3.4,
                   (max(lats) - min(lats)) * 1.18 + 0.55,
                   ((max(lons) - min(lons)) / lon_per_lat) * 1.18 + 0.4)
    lat_span = min(lat_span, 17.0)
    lon_span = lat_span * lon_per_lat
    center_lat = (max(lats) + min(lats)) / 2
    center_lon = (max(lons) + min(lons)) / 2
    if epicenter:  # 震源を画面中心寄りに（写真でも震源はほぼ中央）
        center_lat = center_lat * 0.55 + epicenter[0] * 0.45
        center_lon = center_lon * 0.55 + epicenter[1] * 0.45
    return (center_lat - lat_span / 2, center_lat + lat_span / 2,
            center_lon - lon_span / 2, center_lon + lon_span / 2)


def _project(lat: float, lon: float, view) -> tuple[float, float]:
    lat_min, lat_max, lon_min, lon_max = view
    return ((lon - lon_min) / (lon_max - lon_min) * WIDTH,
            (lat_max - lat) / (lat_max - lat_min) * _MAP_H)


def _place_badges(desired: list[tuple[float, float]],
                  size: int = 18,
                  obstacles: list[tuple[float, float]] | None = None,
                  ) -> list[tuple[float, float]]:
    """バッジ同士が重ならない位置へ少しずらす（強い順に確定させる）。

    obstacles（震源×印など）とも重ならないようにする。
    """
    placed: list[tuple[float, float]] = list(obstacles or [])
    half = size / 2 + 1
    for x, y in desired:
        x = min(max(x, half), WIDTH - half)
        y = min(max(y, half), _MAP_H - half)
        best = (x, y)
        if any(abs(x - px) < size + 1 and abs(y - py) < size + 1
               for px, py in placed):
            # 螺旋状に空きを探し、元の位置に最も近い所へ置く
            candidates = []
            for ring in range(1, 7):
                step = ring * (size + 1)
                for dx in range(-step, step + 1, size + 1):
                    for dy in (-step, step):
                        candidates.append((x + dx, y + dy))
                for dy in range(-step + size + 1, step, size + 1):
                    for dx in (-step, step):
                        candidates.append((x + dx, y + dy))
            free = [(cx, cy) for cx, cy in candidates
                    if half <= cx <= WIDTH - half
                    and half <= cy <= _MAP_H - half
                    and all(abs(cx - px) >= size + 1
                            or abs(cy - py) >= size + 1
                            for px, py in placed)]
            if free:
                best = min(free, key=lambda c: (c[0] - x) ** 2
                           + (c[1] - y) ** 2)
        placed.append(best)
    return placed[len(obstacles or []):]


def _ink_mask(font, text: str):
    """文字のインク（実際に塗られる部分）のマスクとその範囲。

    draw.text の原点はアセンダ基準で、数字のインクはその下側に寄る。
    送り幅と font.size で中央に置くと数字が下（と横）にずれるため、
    バッジ内ではインク範囲そのものを中央に合わせる。
    """
    core = font.getmask(text)
    mask = Image.new("L", core.size)
    mask.putdata(list(core))
    # 淡い縁取りだけの行・列（漢字の下端など）は範囲に入れない。
    # 入れると実インクが1pxほど上に寄って見える
    ink = mask.point(lambda a: 255 if a > 32 else 0).getbbox()
    return mask, ink


def _draw_centered_ink(draw, cx: float, cy: float, text: str, font,
                       fill):
    """インク範囲の中心が (cx, cy) に来るよう文字を描く。"""
    mask, ink = _ink_mask(font, text)
    if ink is None:
        return
    # round() の銀行丸めだと .5 のとき偶数側へ寄り1pxずれるため四捨五入
    x = math.floor(cx - (ink[0] + ink[2]) / 2 + 0.5)
    y = math.floor(cy - (ink[1] + ink[3]) / 2 + 0.5)
    draw.bitmap((x, y), mask, fill=fill)


def _square_badge(draw, cx: float, cy: float, value: str, size: int = 18):
    fill, text_color = _badge_style(value)
    half = size / 2
    draw.rounded_rectangle([cx - half, cy - half, cx + half, cy + half],
                           radius=3, fill=fill,
                           outline=(235, 240, 245), width=1)
    text = value.strip()  # 地図上は "5-" 等の短い表記（写真と同じ）
    font = _font(11 if len(text) > 1 else 13)
    _draw_centered_ink(draw, cx, cy, text, font, text_color)


_OUTLINE_BBOXES = [
    (min(lon for lon, _ in o), min(lat for _, lat in o),
     max(lon for lon, _ in o), max(lat for _, lat in o))
    for o in _JAPAN_OUTLINES
]


def _map_base(view) -> Image.Image:
    """海＋陸地の地図部分（240x200）。4倍で描いて縮小し、海岸線を
    アンチエイリアスで滑らかにする（記事写真の見え方に寄せる）。"""
    ss = 4
    # 海（上がやや明るい青のグラデーション）
    grad = Image.new("RGB", (1, _MAP_H))
    for y in range(_MAP_H):
        t = y / _MAP_H
        grad.putpixel((0, y), (int(22 - 9 * t), int(58 - 21 * t),
                               int(122 - 36 * t)))
    img = grad.resize((WIDTH * ss, _MAP_H * ss), Image.BILINEAR)
    d = ImageDraw.Draw(img)
    lat_min, lat_max, lon_min, lon_max = view
    for outline, (o_lon_min, o_lat_min, o_lon_max, o_lat_max) in zip(
            _JAPAN_OUTLINES, _OUTLINE_BBOXES):
        if (o_lon_max < lon_min or o_lon_min > lon_max
                or o_lat_max < lat_min or o_lat_min > lat_max):
            continue
        points = [(x * ss, y * ss) for x, y in
                  (_project(lat, lon, view) for lon, lat in outline)]
        d.polygon(points, fill=(133, 141, 147))
        d.line(points + points[:1], fill=(208, 216, 220), width=3,
               joint="curve")
    return img.resize((WIDTH, _MAP_H), Image.LANCZOS)


def render_quake_map(quake: Earthquake | None,
                     alert: bool = False) -> Image.Image:
    """震度分布図ページ（震源周辺の拡大地図＋下部情報パネル）。"""
    img = Image.new("RGB", (WIDTH, HEIGHT), (5, 8, 14))
    d = ImageDraw.Draw(img)

    if quake is None:
        view = _quake_viewport([(43.0, 142.0), (31.0, 130.5)], None)
        img.paste(_map_base(view), (0, 0))
        d = ImageDraw.Draw(img)
        _center(d, 84, "地震情報を取得できません", _font(15))
        _quake_map_panel(d, None)
        return img

    epicenter = None
    if quake.latitude is not None and quake.longitude is not None:
        epicenter = (quake.latitude, quake.longitude)

    # バッジ: 地域単位があればそれを、無ければ都道府県単位を使う
    badges: list[tuple[float, float, str]] = []
    if quake.areas:
        for area in quake.areas:
            lat, lon = _area_latlon(area.pref_code, area.name)
            badges.append((lat, lon, area.max_intensity))
    else:
        for p in quake.prefs:
            centroid = PREF_CENTROIDS.get(p.code)
            if centroid:
                badges.append((centroid[0], centroid[1], p.max_intensity))
    # 強い順（配置の優先順位。弱いものがずれても強いものは定位置に）
    badges.sort(key=lambda b: -intensity_rank(b[2]))

    view = _quake_viewport([(lat, lon) for lat, lon, _ in badges],
                           epicenter)
    img.paste(_map_base(view), (0, 0))
    d = ImageDraw.Draw(img)
    # バッジ（重ならないよう配置してから描く。弱い順に描き強いものを上に）
    desired = [_project(lat, lon, view) for lat, lon, _ in badges]
    obstacles = ([_project(epicenter[0], epicenter[1], view)]
                 if epicenter else [])
    positions = _place_badges(desired, obstacles=obstacles)
    for (_, _, value), (cx, cy) in reversed(list(zip(badges, positions))):
        _square_badge(d, cx, cy, value)

    # 震源 ×印（赤、白い縁取り）
    if epicenter:
        cx, cy = _project(epicenter[0], epicenter[1], view)
        cx = min(max(cx, 12), WIDTH - 12)
        cy = min(max(cy, 12), _MAP_H - 12)
        s = 9
        for width, color in ((6, (255, 255, 255)), (3, (235, 30, 30))):
            d.line([cx - s, cy - s, cx + s, cy + s], fill=color,
                   width=width)
            d.line([cx - s, cy + s, cx + s, cy - s], fill=color,
                   width=width)

    if alert:
        label = "新しい地震"
        tw = _text_w(d, label, _font(12))
        d.rounded_rectangle([8, 8, 16 + tw, 30], radius=4,
                            fill=(190, 30, 24))
        d.text((12, 11), label, font=_font(12), fill=(255, 255, 255))

    _quake_map_panel(d, quake)
    return img


def _quake_map_panel(draw, quake: Earthquake | None):
    """下部パネル: 最大震度バッジ＋震源地名・M・深さ・発生日時。"""
    draw.rectangle([0, _MAP_H, WIDTH, HEIGHT], fill=(5, 8, 14))
    if quake is None:
        fill, text_color = (120, 130, 140), (255, 255, 255)
        label = "―"
        hypo = "地震情報なし"
        detail = ""
        when = ""
        source = "出典:気象庁"
    else:
        fill, text_color = _badge_style(quake.max_intensity)
        label = intensity_label(quake.max_intensity)
        hypo = quake.hypocenter or "震源調査中"
        parts = []
        if quake.magnitude:
            parts.append(f"M{quake.magnitude}")
        if quake.depth_label:
            parts.append(f"深さ{quake.depth_label}")
        detail = "  ".join(parts)
        if quake.origin_time:
            # 年を入れると出典と合わせて丸角で左右が切れるため月日だけ
            when = f"{quake.origin_time:%m/%d %H:%M} 発生"
        else:
            when = "発生時刻不明"
        source = (f"出典:{quake.source}"
                  .replace("（P2P地震情報経由）", "（P2P経由）"))
    # 最大震度バッジ（四角、"5強" は数字を大きく）
    x0, y0, size = 12, _MAP_H + 10, 54
    draw.rounded_rectangle([x0, y0, x0 + size, y0 + size], radius=6,
                           fill=fill)
    if len(label) >= 2 and label[0].isdigit():
        # "5強": 数字を大きく、接尾辞は小さく。2つのインク範囲を
        # 合わせた塊としてバッジ中央に置く（下端を揃える）。
        num_font, suf_font = _font(34), _font(16)
        num_mask, num_ink = _ink_mask(num_font, label[0])
        suf_mask, suf_ink = _ink_mask(suf_font, label[1:])
        gap = 2
        total_w = (num_ink[2] - num_ink[0]) + gap + (suf_ink[2] - suf_ink[0])
        total_h = max(num_ink[3] - num_ink[1], suf_ink[3] - suf_ink[1])
        left = x0 + (size - total_w) / 2
        bottom = y0 + (size + total_h) / 2
        draw.bitmap((round(left - num_ink[0]), round(bottom - num_ink[3])),
                    num_mask, fill=text_color)
        draw.bitmap((round(left + (num_ink[2] - num_ink[0]) + gap
                           - suf_ink[0]),
                     round(bottom - suf_ink[3])),
                    suf_mask, fill=text_color)
    else:
        _draw_centered_ink(draw, x0 + size / 2, y0 + size / 2, label,
                           _font(36), text_color)
    # 震源地名・M/深さ・発生日時
    tx = x0 + size + 10
    hypo_font = _fit_font(draw, hypo, (23, 21, 19, 17, 15), WIDTH - tx - 10)
    draw.text((tx, _MAP_H + 10), hypo, font=hypo_font, fill=FG)
    if detail:
        draw.text((tx, _MAP_H + 42), detail, font=_font(17), fill=FG)
    # 最下行は丸角で左右が切れるため、左右32px内側に寄せる
    draw.text((32, _MAP_H + 70), when, font=_font(13), fill=(215, 222, 232))
    _right(draw, WIDTH - 32, _MAP_H + 75,
           source.replace("出典:", ""), _font(8), MUTED)


def render_quake(quake: Earthquake | None,
                 recent: list[Earthquake] | None = None,
                 local_pref_code: str = "12",
                 alert: bool = False,
                 now: datetime | None = None) -> Image.Image:
    """最新地震のページ。alert=True は割り込み表示（赤い見出し）。"""
    now = now or datetime.now(JST)
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    d = ImageDraw.Draw(img)
    # 見出しは発表の段階（震度速報→震源に関する情報→震源・震度情報）を
    # そのまま出す。続報が届くたびに自動で置き換わる。
    title = "新しい地震" if alert else (
        (quake.title if quake else "") or "地震情報")
    d.rectangle([0, 0, WIDTH, 44], fill=(150, 40, 32) if alert else (20, 44, 76))
    _center(d, 6, title,
            _fit_font(d, title, (20, 18, 16, 14), WIDTH - 32))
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
    # 緊急地震速報の段階では震源も震度も推定であることを明示する
    stage = "" if eew.is_cancel else "速報・推定"
    serial_line = " ".join(x for x in (serial, when, stage) if x)
    _center(d, 54, serial_line,
            _fit_font(d, serial_line, (15, 14, 13), WIDTH - 32),
            (255, 210, 200))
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


# --- 警報・注意報ページ ---------------------------------------------------
_WARNING_COLORS = {  # 深刻度 → (見出し帯, バッジ)
    4: ((122, 24, 96), (190, 40, 150)),
    3: ((168, 32, 24), (220, 60, 40)),
    2: ((168, 32, 24), (220, 60, 40)),
    1: ((150, 98, 8), (232, 160, 32)),
    0: ((18, 92, 72), (40, 160, 120)),
}


def _draw_moka(img: Image.Image, cx: float, cy: float, w: float = 44):
    """モカちゃんを小さく描く（ベージュのふわふわ＋黒ヘッドホン）。

    参考イメージ（workspace/user/media_library/image/image-9e965f8f.png）
    の特徴: クリーム色の顔、黒い点の目、小さな笑顔、ピンクの頬。
    4倍解像度で描いて縮小し、輪郭を滑らかにする。
    """
    ss = 4
    size = int(w * 1.25)
    overlay = Image.new("RGBA", (size * ss, size * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    u = ss  # 単位
    cx0, cy0 = size * ss / 2, size * ss / 2
    body_w, body_h = w * u, w * 1.12 * u
    # 体（ベージュの豆型）
    d.rounded_rectangle(
        [cx0 - body_w / 2, cy0 - body_h / 2,
         cx0 + body_w / 2, cy0 + body_h / 2],
        radius=body_w * 0.46, fill=(232, 213, 183, 255))
    # ヘッドホンのバンド
    band_w = max(3, int(w * 0.11 * u))
    d.arc([cx0 - body_w * 0.52, cy0 - body_h * 0.58,
           cx0 + body_w * 0.52, cy0 + body_h * 0.18],
          start=180, end=360, fill=(38, 38, 42, 255), width=band_w)
    # 顔（クリーム色、やや右寄り）
    face_w, face_h = body_w * 0.62, body_h * 0.52
    fx, fy = cx0 + body_w * 0.08, cy0 - body_h * 0.10
    d.rounded_rectangle([fx - face_w / 2, fy - face_h / 2,
                         fx + face_w / 2, fy + face_h / 2],
                        radius=face_w * 0.42, fill=(253, 238, 214, 255))
    # イヤーカップ
    cup_w, cup_h = body_w * 0.20, body_h * 0.34
    for side in (-1, 1):
        ex = cx0 + side * body_w * 0.50
        ey = cy0 - body_h * 0.16
        d.rounded_rectangle([ex - cup_w / 2, ey - cup_h / 2,
                             ex + cup_w / 2, ey + cup_h / 2],
                            radius=cup_w * 0.45, fill=(38, 38, 42, 255))
    # 頬（ピンク）
    for side in (-1, 1):
        px = fx + side * face_w * 0.34
        py = fy + face_h * 0.16
        r = face_w * 0.13
        d.ellipse([px - r, py - r * 0.72, px + r, py + r * 0.72],
                  fill=(248, 176, 168, 200))
    # 目（黒い点）と笑顔
    eye_r = max(2.0, w * 0.045 * u)
    for side in (-1, 1):
        ex = fx + side * face_w * 0.21
        ey = fy - face_h * 0.04
        d.ellipse([ex - eye_r, ey - eye_r, ex + eye_r, ey + eye_r],
                  fill=(30, 26, 24, 255))
    mouth_w = face_w * 0.20
    d.arc([fx - mouth_w / 2, fy + face_h * 0.02,
           fx + mouth_w / 2, fy + face_h * 0.30],
          start=15, end=165, fill=(30, 26, 24, 255),
          width=max(2, int(w * 0.035 * u)))
    # 小さな腕
    d.arc([cx0 - body_w * 0.30, cy0 + body_h * 0.08,
           cx0 + body_w * 0.22, cy0 + body_h * 0.52],
          start=20, end=120, fill=(214, 191, 156, 255),
          width=max(3, int(w * 0.09 * u)))
    overlay = overlay.resize((size, size), Image.LANCZOS)
    img.paste(overlay, (int(cx - size / 2), int(cy - size / 2)), overlay)


def render_warnings(ws: Warnings | None) -> Image.Image:
    """警報・注意報ページ（千葉市を主、県内を補足。右下にモカちゃん）。"""
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    d = ImageDraw.Draw(img)
    severity = ws.max_severity if ws else 0
    header = (_WARNING_COLORS[severity][0]
              if ws is not None and not ws.stale else (52, 66, 84))
    d.rectangle([0, 0, WIDTH, 44], fill=header)
    _center(d, 7, "警報・注意報", _font(21))

    if ws is None or ws.stale:
        _center(d, 96, "警報・注意報を", _font(18))
        _center(d, 124, "取得できません", _font(18))
        if ws is not None and ws.stale:
            _center(d, 156, "古い情報のため", _font(15), ACCENT)
            _center(d, 180, "表示していません", _font(15), ACCENT)
        _center(d, 214, "次の更新で再試行します", _font(13), MUTED)
        _draw_moka(img, 208, 260, 42)
        d = ImageDraw.Draw(img)
        d.text((32, 268), "出典:気象庁", font=_font(11), fill=MUTED)
        return img

    items = ws.city_items
    d.text((16, 52), ws.city_name, font=_font(19), fill=FG)
    if items:
        summary = "・".join(
            f"{label}{sum(1 for i in items if i.kind_label == label)}件"
            for label in ("特別警報", "危険警報", "警報", "注意報")
            if any(i.kind_label == label for i in items))
    else:
        summary = "発表なし"
    _right(d, 228, 56, summary, _font(14),
           ACCENT if items else (120, 220, 160))

    # 見出し文の行数から、警報行を何件並べられるか決める
    # （見出しパネル下端は242、フッターとモカちゃんに重ねない）
    headline_lines = (_wrap(d, ws.headline, _font(12), WIDTH - 36)
                      if ws.headline else [])
    if len(headline_lines) > 3:
        headline_lines = headline_lines[:3]
        headline_lines[-1] = headline_lines[-1][:-1] + "…"
    panel_h = 8 + len(headline_lines) * 15 if headline_lines else 0
    headline_top = 242 - panel_h if headline_lines else 242

    y = 82
    if items:
        capacity = max(1, (headline_top - 4 - y) // 28)
        shown = items[:capacity]
        if len(items) > len(shown) and len(shown) > 1:
            shown = shown[:-1]  # 「ほかn件」の行の分を空ける
        for item in shown:
            _, badge = _WARNING_COLORS[item.severity]
            d.rounded_rectangle([12, y, 228, y + 25], radius=8, fill=PANEL)
            d.rounded_rectangle([17, y + 3, 17 + 52, y + 22], radius=6,
                                fill=badge)
            # バッジ内はインク範囲を中央に合わせる（アセンダ基準だと
            # 文字が下に寄って見える。震度バッジと同じ手法）
            _draw_centered_ink(d, 17 + 26, y + 12.5, item.kind_label,
                               _font(12), (255, 255, 255))
            name_font = _fit_font(d, item.name, (17, 16, 15, 14), 108)
            d.text((76, y + 3), item.name, font=name_font, fill=FG)
            if item.status:
                _right(d, 222, y + 6, item.status, _font(12), MUTED)
            y += 28
        if len(items) > len(shown):
            _center(d, y, f"ほか{len(items) - len(shown)}件", _font(13),
                    MUTED)
            y += 18
    else:
        # 発表なし: 緑の○と文言で、安心して読める表示にする
        cx, cy, r = 120, 122, 26
        d.ellipse([cx - r, cy - r, cx + r, cy + r],
                  outline=(90, 210, 150), width=4)
        d.line([cx - 12, cy + 1, cx - 4, cy + 10], fill=(90, 210, 150),
               width=5)
        d.line([cx - 4, cy + 10, cx + 13, cy - 10], fill=(90, 210, 150),
               width=5)
        _center(d, 158, "発表中の警報・注意報は", _font(16))
        _center(d, 182, "ありません", _font(16))
        y = 212

    # 見出し文（気象庁の文言そのまま、最大3行）
    if headline_lines:
        top = max(headline_top, y + 2)
        d.rounded_rectangle([12, top, 228, top + panel_h], radius=8,
                            fill=(16, 30, 54))
        ly = top + 5
        for line in headline_lines:
            d.text((18, ly), line, font=_font(12), fill=FG)
            ly += 15
        y = top + panel_h + 4

    # 県内の補足（千葉市と違うものがあるときだけ1行）
    city_codes = {i.code for i in items}
    others = [(region, i) for region, i in ws.pref_items
              if i.code not in city_codes]
    if others and y < 240:
        text = "県内: " + "、".join(
            f"{region} {i.name}" for region, i in others[:3])
        d.text((16, y), text,
               font=_fit_font(d, text, (12, 11, 10, 9), WIDTH - 32),
               fill=MUTED)

    # フッター（右下のモカちゃんと重ならないよう左寄せ・安全幅内）
    _draw_moka(img, 208, 260, 42)
    d = ImageDraw.Draw(img)
    footer = f"{ws.office_name} {ws.report_time:%m/%d %H:%M}発表"
    d.text((32, 250), footer,
           font=_fit_font(d, footer, (12, 11, 10), 148), fill=MUTED)
    d.text((32, 268), "出典:気象庁", font=_font(11), fill=MUTED)
    return img


def render_pages(fc: Forecast, now: datetime | None = None,
                 quakes: list[Earthquake] | None = None,
                 local_pref_code: str = "12",
                 warnings: Warnings | None = None,
                 include_warnings: bool = False) -> list[Image.Image]:
    """天気5ページ（+ 警報・注意報 + 地震情報＋震度分布地図）。

    今日の降水確率・気温、明日の降水確率・気温、週間、警報・注意報、
    地震情報、震度分布地図の順。include_warnings=True のときだけ
    警報ページを入れ、warnings=None なら「取得できません」を出す。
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
                 render_forecast_page(fc, "temp", now, tomorrow),
                 render_weekly(fc)]
    if include_warnings:
        pages.append(render_warnings(warnings))
    if quakes is not None:
        latest = quakes[0] if quakes else None
        pages.append(render_quake(latest, recent=quakes,
                                  local_pref_code=local_pref_code,
                                  now=now))
        pages.append(render_quake_map(latest))
    return pages
