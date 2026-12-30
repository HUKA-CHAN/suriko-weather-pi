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
