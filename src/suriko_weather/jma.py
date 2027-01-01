"""気象庁の予報JSON取得と解析。

出典データ: https://www.jma.go.jp/bosai/forecast/data/forecast/{office}.json
気象庁が発表した予報をそのまま表示する用途。形式・URLは予告なく
変わる可能性があるため、解析は欠けた項目に寛容にしてある。
"""
from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
FORECAST_URL = "https://www.jma.go.jp/bosai/forecast/data/forecast/{office}.json"
# 地域時系列予報（3時間ごとの天気・気温）
HOURLY_URL = "https://www.jma.go.jp/bosai/jmatile/data/wdist/VPFD/{area}.json"
# アメダス観測値（気温）
AMEDAS_LATEST_URL = "https://www.jma.go.jp/bosai/amedas/data/latest_time.txt"
AMEDAS_POINT_URL = ("https://www.jma.go.jp/bosai/amedas/data/point/"
                    "{code}/{yyyymmdd}_{hh:02d}.json")
USER_AGENT = "suriko-weather-pi/0.1 (+https://github.com/HUKA-CHAN)"


@dataclass
class DayForecast:
    date: datetime
    weather_code: str = ""
    weather: str = ""
    wind: str = ""
    pop: str = ""


@dataclass
class WeeklyDay:
    date: datetime
    weather_code: str = ""
    pop: str = ""
    temp_min: str = ""
    temp_max: str = ""


@dataclass
class Forecast:
    office_name: str
    report_time: datetime
    area_name: str  # 例: 北西部
    days: list[DayForecast] = field(default_factory=list)  # 今日・明日
    pops: list[tuple[datetime, str]] = field(default_factory=list)  # 6時間ごと
    temp_point_name: str = ""  # 例: 千葉
    temps: list[tuple[datetime, str]] = field(default_factory=list)
    weekly_area_name: str = ""  # 例: 千葉県
    weekly: list[WeeklyDay] = field(default_factory=list)
    weekly_temp_point_name: str = ""
    # 地域時系列予報: 3時間ごとの天気（晴れ/くもり/雨…）と気温
    hourly_weather: list[tuple[datetime, str]] = field(default_factory=list)
    hourly_temps: list[tuple[datetime, float]] = field(default_factory=list)
    # アメダス観測気温（地点名・時刻つき）
    observed_temp: float | None = None
    observed_time: datetime | None = None
    observed_point_name: str = ""

    def is_stale(self, now: datetime | None = None, max_age_hours: float = 24) -> bool:
        now = now or datetime.now(JST)
        return now - self.report_time > timedelta(hours=max_age_hours)


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


def _area(series: dict, code: str) -> dict | None:
    for a in series.get("areas", []):
        if a.get("area", {}).get("code") == code:
            return a
    return None


def parse_forecast(data: list, area_code: str = "120010",
                   temp_point_code: str = "45212") -> Forecast:
    """forecast JSON（リスト）を Forecast に変換する。"""
    if not data:
        raise ValueError("気象庁JSONが空です")
    short = data[0]
    fc = Forecast(
        office_name=short.get("publishingOffice", ""),
        report_time=_dt(short["reportDatetime"]),
        area_name="",
    )
    for series in short.get("timeSeries", []):
        times = [_dt(t) for t in series.get("timeDefines", [])]
        area = _area(series, area_code)
        if area is not None:
            fc.area_name = area["area"].get("name", fc.area_name)
            if "weathers" in area:
                for i, t in enumerate(times):
                    fc.days.append(DayForecast(
                        date=t,
                        weather_code=_nth(area.get("weatherCodes"), i),
                        weather=_nth(area.get("weathers"), i),
                        wind=_nth(area.get("winds"), i),
                    ))
            if "pops" in area:
                fc.pops = [(t, _nth(area["pops"], i)) for i, t in enumerate(times)]
            continue
        point = _area(series, temp_point_code)
        if point is not None and "temps" in point:
            fc.temp_point_name = point["area"].get("name", "")
            fc.temps = [(t, _nth(point["temps"], i)) for i, t in enumerate(times)]

    if len(data) > 1:
        weekly = data[1]
        for series in weekly.get("timeSeries", []):
            times = [_dt(t) for t in series.get("timeDefines", [])]
            for area in series.get("areas", []):
                if "weatherCodes" in area and "pops" in area:
                    fc.weekly_area_name = area["area"].get("name", "")
                    fc.weekly = [WeeklyDay(
                        date=t,
                        weather_code=_nth(area.get("weatherCodes"), i),
                        pop=_nth(area.get("pops"), i),
                    ) for i, t in enumerate(times)]
                elif "tempsMin" in area:
                    fc.weekly_temp_point_name = area["area"].get("name", "")
                    for i, day in enumerate(fc.weekly):
                        day.temp_min = _nth(area.get("tempsMin"), i)
                        day.temp_max = _nth(area.get("tempsMax"), i)
    return fc


def _nth(values, i: int) -> str:
    if not values or i >= len(values) or values[i] is None:
        return ""
    return str(values[i])


def _get_json(url: str, timeout: float = 20):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_hourly(data: dict, fc: Forecast) -> Forecast:
    """地域時系列予報JSONを Forecast の hourly_* に取り込む。"""
    area = data.get("areaTimeSeries", {})
    times = [_dt(t["dateTime"]) for t in area.get("timeDefines", [])]
    fc.hourly_weather = [(t, _nth(area.get("weather"), i))
                         for i, t in enumerate(times)]
    point = data.get("pointTimeSeries", {})
    ptimes = [_dt(t["dateTime"]) for t in point.get("timeDefines", [])]
    temps = []
    for i, t in enumerate(ptimes):
        value = _nth(point.get("temperature"), i)
        try:
            temps.append((t, float(value)))
        except ValueError:
            pass
    fc.hourly_temps = temps
    return fc


def parse_amedas(data: dict) -> tuple[datetime, float] | None:
    """アメダス地点JSONから最新の気温（時刻, ℃）を取り出す。"""
    for key in sorted(data.keys(), reverse=True):
        temp = data[key].get("temp")
        if temp and temp[0] is not None:
            when = datetime.strptime(key, "%Y%m%d%H%M%S").replace(tzinfo=JST)
            return when, float(temp[0])
    return None


def fetch_observed(point_code: str, timeout: float = 20):
    """アメダスの最新観測気温。ファイルは3時間単位で分かれている。"""
    req = urllib.request.Request(AMEDAS_LATEST_URL,
                                 headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        latest = _dt(resp.read().decode("utf-8").strip())
    for back in (0, 3):
        t = latest - timedelta(hours=back)
        url = AMEDAS_POINT_URL.format(code=point_code,
                                      yyyymmdd=f"{t:%Y%m%d}",
                                      hh=(t.hour // 3) * 3)
        try:
            found = parse_amedas(_get_json(url, timeout))
        except Exception:
            found = None
        if found:
            return found
    return None


def fetch_forecast(office_code: str = "120000", area_code: str = "120010",
                   temp_point_code: str = "45212", timeout: float = 20) -> Forecast:
    fc = parse_forecast(_get_json(FORECAST_URL.format(office=office_code),
                                  timeout),
                        area_code, temp_point_code)
    # 時系列予報と観測気温は取れなくても予報表示は続ける
    try:
        parse_hourly(_get_json(HOURLY_URL.format(area=area_code), timeout), fc)
    except Exception:
        pass
    try:
        observed = fetch_observed(temp_point_code, timeout)
        if observed:
            fc.observed_time, fc.observed_temp = observed
            fc.observed_point_name = fc.temp_point_name
    except Exception:
        pass
    return fc


def sample_forecast(now: datetime | None = None) -> Forecast:
    """ネットなし・テスト用のサンプル（実在の予報ではない）。"""
    now = (now or datetime.now(JST)).replace(minute=0, second=0, microsecond=0)
    today = now.replace(hour=5)
    fc = Forecast(office_name="サンプル", report_time=today, area_name="北西部",
                  temp_point_name="千葉", weekly_area_name="千葉県",
                  weekly_temp_point_name="銚子")
    fc.days = [
        DayForecast(today, "101", "晴れ　時々　くもり", "北の風　後　西の風"),
        DayForecast(today + timedelta(days=1), "202", "くもり　一時　雨",
                    "南の風　やや強く"),
    ]
    base = today.replace(hour=0)
    fc.pops = [(base + timedelta(hours=6 * i), str(p))
               for i, p in enumerate([10, 0, 0, 0, 30, 50, 40, 20])]
    fc.temps = [(today.replace(hour=0), "2"), (today.replace(hour=9), "8"),
                (today + timedelta(days=1), "2"),
                (today + timedelta(days=1, hours=9), "11")]
    words = ["くもり", "くもり", "晴れ", "晴れ", "晴れ", "晴れ", "晴れ", "晴れ"]
    curve = [3, 3, 2, 4, 7, 8, 8, 7]
    for d in range(2):
        for i in range(8):
            t = base + timedelta(days=d, hours=3 * i)
            fc.hourly_weather.append((t, words[i]))
            fc.hourly_temps.append((t, float(curve[i])))
    fc.observed_temp = 5.7
    fc.observed_time = now.replace(minute=50)
    fc.observed_point_name = "千葉"
    codes = ["101", "202", "100", "101", "202", "202", "101"]
    pops = ["10", "50", "10", "10", "50", "60", "20"]
    fc.weekly = [WeeklyDay(today + timedelta(days=i), codes[i], pops[i],
                           str(2 + i % 3), str(10 + i % 4)) for i in range(7)]
    return fc


# --- 警報・注意報 ---------------------------------------------------------
# 出典データ: https://www.jma.go.jp/bosai/warning/data/r8/{office}.json
# 2026-05-29 の運用切替後の形式で、大雨・土砂・暴風・波浪などの
# 電文ごとに1要素の配列。各電文の warning.class10Items が一次細分区域
# （北西部など）、class20Items が市町村等（千葉市など）。
# 旧 warning/data/warning/ は2026-05-28で更新が止まったまま
# HTTP 200を返すため使わない。
# コード対応は気象庁「警戒レベル等対応コード表」に従う
# （2026-05-29 の運用切替後のレベル付き名称）。
WARNING_URL = "https://www.jma.go.jp/bosai/warning/data/r8/{office}.json"
# 最新電文がこれより古い場合は、取得先の更新停止を疑って表示しない。
# 警報・注意報は変化がないと電文が更新されないため、短すぎると
# 静かな日を誤って「古い情報」にしてしまう。48時間はその余裕。
WARNING_MAX_AGE_HOURS = 48

WARNING_NAMES = {
    "02": "暴風雪警報", "03": "レベル3大雨警報", "04": "洪水警報",
    "05": "暴風警報", "06": "大雪警報", "07": "波浪警報",
    "08": "レベル3高潮警報", "09": "レベル3土砂災害警報",
    "10": "レベル2大雨注意報", "12": "大雪注意報", "13": "風雪注意報",
    "14": "雷注意報", "15": "強風注意報", "16": "波浪注意報",
    "17": "融雪注意報", "18": "洪水注意報", "19": "レベル2高潮注意報",
    "20": "濃霧注意報", "21": "乾燥注意報", "22": "なだれ注意報",
    "23": "低温注意報", "24": "霜注意報", "25": "着氷注意報",
    "26": "着雪注意報", "27": "その他の注意報",
    "29": "レベル2土砂災害注意報",
    "32": "暴風雪特別警報", "33": "レベル5大雨特別警報",
    "35": "暴風特別警報", "36": "大雪特別警報", "37": "波浪特別警報",
    "38": "レベル5高潮特別警報", "39": "レベル5土砂災害特別警報",
    "43": "レベル4大雨危険警報", "48": "レベル4高潮危険警報",
    "49": "レベル4土砂災害危険警報",
}

# 千葉県の一次細分区域（表示用。未知のコードはそのまま出す）
WARNING_AREA_NAMES = {"120010": "北西部", "120020": "北東部",
                      "120030": "南部"}


def warning_severity(name: str) -> int:
    """特別警報4 > 危険警報3 > 警報2 > 注意報1。"""
    if "特別警報" in name:
        return 4
    if "危険警報" in name:
        return 3
    if name.endswith("警報"):
        return 2
    if name.endswith("注意報"):
        return 1
    return 0


@dataclass
class WarningItem:
    code: str
    name: str
    status: str = ""  # 発表 / 継続 など

    @property
    def severity(self) -> int:
        return warning_severity(self.name)

    @property
    def kind_label(self) -> str:
        return {4: "特別警報", 3: "危険警報", 2: "警報",
                1: "注意報"}.get(self.severity, "")


@dataclass
class Warnings:
    office_name: str
    report_time: datetime
    headline: str = ""
    city_name: str = "千葉市"
    city_items: list[WarningItem] = field(default_factory=list)
    area_name: str = ""  # 一次細分区域（例: 北西部）
    area_items: list[WarningItem] = field(default_factory=list)
    # 県内全域の和集合（区域名つき。千葉市に無くても県内にあるもの用）
    pref_items: list[tuple[str, WarningItem]] = field(default_factory=list)
    # 最新電文が古すぎる（取得先の更新停止の疑い）。このとき項目は空で、
    # 描画側は「取得できません／古い情報」を出す。
    stale: bool = False

    @property
    def max_severity(self) -> int:
        items = self.city_items or self.area_items
        return max((i.severity for i in items), default=0)


def _warning_items(kinds: list) -> list[WarningItem]:
    """電文1件分の kinds から、発表中のものだけを取り出す。"""
    items = []
    for w in kinds or []:
        if not isinstance(w, dict):
            continue
        code = str(w.get("code", ""))
        status = str(w.get("status", ""))
        # codeなし・00は「発表警報・注意報はなし」。解除も発表中ではない。
        if code in ("", "00") or status == "解除" or "はなし" in status:
            continue
        name = WARNING_NAMES.get(code, f"警報・注意報（コード{code}）")
        items.append(WarningItem(code, name, status))
    items.sort(key=lambda i: (-i.severity, i.code))
    return items


def parse_warnings(data: list, area_code: str = "120010",
                   city_code: str = "1210000",
                   city_name: str = "千葉市",
                   now: datetime | None = None,
                   max_age_hours: float = WARNING_MAX_AGE_HOURS) -> Warnings:
    """警報・注意報JSON（r8形式の電文配列）を Warnings に変換する。

    電文は現象ごとに分かれているため、全電文を統合する。同じ区域・
    同じコードが複数電文に出たら、発表時刻の新しい方を採用する。
    解除と「発表警報・注意報はなし」は発表中として扱わない。

    最新電文が max_age_hours より古い場合は stale=True とし、項目を
    空にする。取得先が更新停止したまま古い警報を「発表中」と
    出し続けないため。
    """
    if not isinstance(data, list) or not data:
        raise ValueError("警報・注意報JSONが電文配列ではありません")
    reports = [(_dt(r["reportDatetime"]), r) for r in data
               if isinstance(r, dict) and r.get("reportDatetime")]
    if not reports:
        raise ValueError("警報・注意報JSONに発表時刻がありません")
    latest_time, latest_report = max(reports, key=lambda x: x[0])
    now = now or datetime.now(JST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=JST)
    stale = now - latest_time > timedelta(hours=max_age_hours)

    ws = Warnings(
        office_name=latest_report.get("publishingOffice", ""),
        report_time=latest_time,
        city_name=city_name,
        area_name=WARNING_AREA_NAMES.get(area_code, ""),
        stale=stale,
    )
    if stale:
        return ws

    # code -> (発表時刻, 項目, 見出し文)
    city_by_code: dict[str, tuple[datetime, WarningItem, str]] = {}
    area_by_code: dict[str, tuple[datetime, WarningItem, str]] = {}
    pref_by_key: dict[tuple[str, str],
                      tuple[datetime, WarningItem, str]] = {}

    def put(store, key, value):
        old = store.get(key)
        if old is None or value[0] >= old[0]:
            store[key] = value

    for report_time, report in reports:
        headline = (report.get("headlineText") or "").strip()
        warning = report.get("warning") or {}
        for item in warning.get("class10Items", []) or []:
            if not isinstance(item, dict):
                continue
            code = str(item.get("areaCode", ""))
            region = WARNING_AREA_NAMES.get(code, code)
            for warning_item in _warning_items(item.get("kinds", [])):
                value = (report_time, warning_item, headline)
                put(pref_by_key, (region, warning_item.code), value)
                if code == area_code:
                    put(area_by_code, warning_item.code, value)
        for item in warning.get("class20Items", []) or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("areaCode", "")) != city_code:
                continue
            for warning_item in _warning_items(item.get("kinds", [])):
                put(city_by_code, warning_item.code,
                    (report_time, warning_item, headline))

    city_values = sorted(city_by_code.values(),
                         key=lambda v: (-v[1].severity, v[1].code))
    area_values = sorted(area_by_code.values(),
                         key=lambda v: (-v[1].severity, v[1].code))
    pref_values = sorted(
        ((region, value) for (region, _), value in pref_by_key.items()),
        key=lambda p: (-p[1][1].severity, p[1][1].code, p[0]))
    ws.city_items = [v[1] for v in city_values]
    ws.area_items = [v[1] for v in area_values]
    ws.pref_items = [(region, v[1]) for region, v in pref_values]

    active_values = city_values + area_values + [v for _, v in pref_values]
    if active_values:
        ws.report_time = max(v[0] for v in active_values)
        # 見出しは、千葉市・一次細分区域に効いている電文のものを
        # 発表順に並べる。解除だけの見出しは発表中表示に混ぜない。
        headlines = []
        for report_time, _, headline in sorted(
                city_values + area_values, key=lambda v: v[0]):
            if (headline and headline not in headlines
                    and "解除" not in headline
                    and "はなし" not in headline):
                headlines.append(headline)
        ws.headline = "".join(headlines)
    return ws


def fetch_warnings(office_code: str = "120000", area_code: str = "120010",
                   city_code: str = "1210000", city_name: str = "千葉市",
                   timeout: float = 20) -> Warnings:
    return parse_warnings(
        _get_json(WARNING_URL.format(office=office_code), timeout),
        area_code, city_code, city_name)

def sample_warnings(now: datetime | None = None) -> Warnings:
    """ネットなし・テスト用のサンプル（実在の発表ではない）。"""
    now = (now or datetime.now(JST)).replace(minute=0, second=0,
                                            microsecond=0)
    items = [WarningItem(code, WARNING_NAMES[code], "発表")
             for code in ("14", "15", "20", "16")]
    return Warnings(
        office_name="サンプル", report_time=now,
        headline="千葉県では、強風や高波、濃霧による視程障害に"
                 "注意してください。",
        city_name="千葉市", city_items=list(items),
        area_name="北西部", area_items=list(items),
        pref_items=[("北西部", i) for i in items])
