import shutil
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from types import SimpleNamespace
from unittest import mock

from suriko_weather import app as app_module
from suriko_weather import protocol as P
from suriko_weather.eew import parse_wolfx_eew, sample_eew
from suriko_weather.encoder import encode_image, split_annexb
from suriko_weather.jma import (parse_amedas, parse_forecast, parse_hourly,
                               parse_warnings, sample_forecast,
                               sample_warnings, warning_severity)
from suriko_weather.quake import (intensity_label, intensity_rank,
                                  parse_p2p_history, parse_p2p_message,
                                  parse_quake_list, sample_quakes,
                                  scale_to_intensity, should_alert)
from suriko_weather.render import (HEIGHT, PREF_CENTROIDS, WIDTH,
                                   _JAPAN_OUTLINES, _area_latlon,
                                   _badge_style, _hourly_slots, _pop_slots,
                                   _slot_key, _square_badge, _text_w,
                                   _quake_viewport, _weather_text_layout,
                                   render_eew,
                                   render_warnings,
                                   render_forecast_page, render_pages,
                                   render_quake, render_quake_map,
                                   weather_label)
from suriko_weather.transport import FileTransport
from suriko_weather.wsclient import encode_frame

SAMPLE_JSON = [
    {
        "publishingOffice": "銚子地方気象台",
        "reportDatetime": "2026-12-27T05:00:00+09:00",
        "timeSeries": [
            {"timeDefines": ["2026-12-27T05:00:00+09:00", "2026-12-28T00:00:00+09:00"],
             "areas": [{"area": {"name": "北西部", "code": "120010"},
                        "weatherCodes": ["100", "202"],
                        "weathers": ["晴れ", "くもり　一時　雨"],
                        "winds": ["北の風", "南の風"]}]},
            {"timeDefines": ["2026-12-27T06:00:00+09:00"],
             "areas": [{"area": {"name": "北西部", "code": "120010"}, "pops": ["0"]}]},
            {"timeDefines": ["2026-12-27T09:00:00+09:00"],
             "areas": [{"area": {"name": "千葉", "code": "45212"}, "temps": ["8"]}]},
        ],
    },
    {
        "publishingOffice": "銚子地方気象台",
        "reportDatetime": "2026-12-26T17:00:00+09:00",
        "timeSeries": [
            {"timeDefines": ["2026-12-27T00:00:00+09:00"],
             "areas": [{"area": {"name": "千葉県", "code": "120000"},
                        "weatherCodes": ["100"], "pops": ["10"]}]},
            {"timeDefines": ["2026-12-27T00:00:00+09:00"],
             "areas": [{"area": {"name": "銚子", "code": "45148"},
                        "tempsMin": ["2"], "tempsMax": ["11"]}]},
        ],
    },
]


class TestJma(unittest.TestCase):
    def test_parse(self):
        fc = parse_forecast(SAMPLE_JSON)
        self.assertEqual(fc.area_name, "北西部")
        self.assertEqual([d.weather for d in fc.days], ["晴れ", "くもり　一時　雨"])
        self.assertEqual(fc.pops[0][1], "0")
        self.assertEqual(fc.temp_point_name, "千葉")
        self.assertEqual(fc.weekly[0].temp_max, "11")

    def test_parse_hourly_and_amedas(self):
        fc = parse_forecast(SAMPLE_JSON)
        parse_hourly({
            "areaTimeSeries": {
                "timeDefines": [{"dateTime": "2026-12-27T00:00:00+09:00"},
                                {"dateTime": "2026-12-27T03:00:00+09:00"}],
                "weather": ["くもり", "晴れ"]},
            "pointTimeSeries": {
                "timeDefines": [{"dateTime": "2026-12-27T00:00:00+09:00"},
                                {"dateTime": "2026-12-27T03:00:00+09:00"}],
                "temperature": [3, 2]},
        }, fc)
        self.assertEqual([w for _, w in fc.hourly_weather], ["くもり", "晴れ"])
        self.assertEqual([v for _, v in fc.hourly_temps], [3.0, 2.0])
        observed = parse_amedas({
            "20261226175000": {"temp": [5.7, 0]},
            "20261226174000": {"temp": [5.9, 0]},
        })
        self.assertEqual(observed[1], 5.7)
        self.assertEqual(observed[0].strftime("%H:%M"), "17:50")

    def test_weather_label(self):
        self.assertEqual(weather_label("100"), "晴")
        self.assertEqual(weather_label("101"), "晴時々曇")
        self.assertEqual(weather_label("212"), "曇後一時雨")


class TestRender(unittest.TestCase):
    def test_pages_size(self):
        # 今日（降水確率・気温）→明日（降水確率・気温）→週間
        pages = render_pages(sample_forecast())
        self.assertEqual(len(pages), 5)
        for page in pages:
            self.assertEqual(page.size, (WIDTH, HEIGHT))

    def test_tomorrow_falls_back_to_weekly(self):
        # 深夜（17時発表の翌0〜5時）は明日の降水確率が
        # 短期予報に無いので、週間予報で補って描けること
        from datetime import datetime, timedelta, timezone
        now = datetime(2026, 12, 31, 2, 52,
                       tzinfo=timezone(timedelta(hours=9)))
        fc = sample_forecast(now)
        tomorrow = now.date() + timedelta(days=1)
        fc.days = [d for d in fc.days if d.date.date() != tomorrow]
        fc.pops = [(t, p) for t, p in fc.pops if t.date() != tomorrow]
        fc.temps = [(t, v) for t, v in fc.temps if t.date() != tomorrow]
        fc.hourly_weather = [(t, w) for t, w in fc.hourly_weather
                             if t.date() != tomorrow]
        fc.hourly_temps = [(t, v) for t, v in fc.hourly_temps
                           if t.date() != tomorrow]
        pages = render_pages(fc, now=now)
        self.assertEqual(len(pages), 5)
        for page in pages:
            self.assertEqual(page.size, (WIDTH, HEIGHT))

    def test_hourly_slots_slide_with_time(self):
        # 今日の時系列は現在時刻の3時間枠から24時間分並び、
        # 過ぎた時間が空白にならず翌日にまたがってズレていく
        from datetime import datetime, timedelta, timezone
        jst = timezone(timedelta(hours=9))
        now = datetime(2026, 12, 31, 23, 59, tzinfo=jst)
        fc = sample_forecast(now)
        slots = _hourly_slots(fc, now.date(), now)
        self.assertEqual([t.hour for t in slots],
                         [21, 0, 3, 6, 9, 12, 15, 18])
        self.assertEqual(slots[1].date(), now.date() + timedelta(days=1))
        # 明日ページは暦日の0〜21時のまま
        tomorrow = now.date() + timedelta(days=1)
        slots = _hourly_slots(fc, tomorrow, now)
        self.assertEqual([t.hour for t in slots],
                         [0, 3, 6, 9, 12, 15, 18, 21])
        self.assertTrue(all(t.date() == tomorrow for t in slots))
        # 降水確率（6時間ごと）も現在の枠からズレる
        pops = _pop_slots(fc, now.date(), now)
        self.assertEqual([t.hour for t in pops], [18, 0, 6, 12])
        self.assertEqual(_slot_key(now).hour, 21)
        # 今日・明日とも降水確率／気温ページが描ける
        for target in (now.date(), tomorrow):
            for mode in ("pop", "temp"):
                page = render_forecast_page(fc, mode, now, target)
                self.assertEqual(page.size, (WIDTH, HEIGHT))

    def test_hourly_slots_skip_unannounced_current_slot(self):
        # 発表直後（17時発表で時系列は18時から）は、現在の枠が
        # 空白にならないよう次の枠から並べる
        from datetime import datetime, timedelta, timezone
        jst = timezone(timedelta(hours=9))
        now = datetime(2026, 12, 31, 17, 10, tzinfo=jst)
        fc = sample_forecast(now)
        start = now.replace(hour=18, minute=0)
        fc.hourly_weather = [(t, w) for t, w in fc.hourly_weather
                             if t >= start]
        fc.hourly_temps = [(t, v) for t, v in fc.hourly_temps
                           if t >= start]
        fc.pops = [(t, p) for t, p in fc.pops if t >= start]
        slots = _hourly_slots(fc, now.date(), now)
        self.assertEqual([t.hour for t in slots],
                         [18, 21, 0, 3, 6, 9, 12, 15])
        pops = _pop_slots(fc, now.date(), now)
        self.assertEqual([t.hour for t in pops], [18, 0, 6, 12])


QUAKE_JSON = [
    # 同一eid: 震源・震度情報 / 震源に関する情報 / 震度速報
    {"eid": "20261228000330", "rdt": "2026-12-28T00:06:00+09:00",
     "ttl": "震源・震度情報", "at": "2026-12-28T00:03:00+09:00",
     "anm": "茨城県沖", "cod": "+36.4+140.7-50000/", "mag": "3.8",
     "maxi": "3",
     "int": [{"code": "08", "maxi": "3", "city": []},
             {"code": "12", "maxi": "1", "city": []}]},
    {"eid": "20261228000330", "rdt": "2026-12-28T00:05:00+09:00",
     "ttl": "震度速報", "at": "2026-12-28T00:03:00+09:00",
     "anm": "", "cod": "", "mag": "", "maxi": "3",
     "int": [{"code": "08", "maxi": "3", "city": []}]},
    {"eid": "20261227221501", "rdt": "2026-12-27T22:18:00+09:00",
     "ttl": "震源・震度情報", "at": "2026-12-27T22:15:00+09:00",
     "anm": "熊本県天草・芦北地方", "cod": "+32.4+130.5+0/", "mag": "2.8",
     "maxi": "3", "int": [{"code": "43", "maxi": "3", "city": []}]},
]


WARNING_NOW = datetime(2027, 1, 1, 0, 30,
                       tzinfo=timezone(timedelta(hours=9)))

# r8形式: 現象ごとの電文配列。解除・発表なし・古い電文が混ざる。
WARNING_JSON = [
    {
        "reportDatetime": "2026-12-31T23:10:00+09:00",
        "publishingOffice": "銚子地方気象台",
        "headlineText": "千葉県では、強風に注意してください。",
        "dataTypeCode": "VPWW58",
        "warning": {
            "class10Items": [
                {"areaCode": "120010", "kinds": [
                    {"code": "15", "status": "継続"}]},
                {"areaCode": "120020", "kinds": [
                    {"status": "発表警報・注意報はなし"}]},
                {"areaCode": "120030", "kinds": [
                    {"status": "発表警報・注意報はなし"}]},
            ],
            "class20Items": [
                {"areaCode": "1210000", "kinds": [
                    {"code": "14", "status": "発表"},
                    {"code": "15", "status": "継続"}]},
                {"areaCode": "1220200", "kinds": [
                    {"code": "15", "status": "継続"}]},
            ],
        },
    },
    {
        "reportDatetime": "2026-12-31T22:00:00+09:00",
        "publishingOffice": "銚子地方気象台",
        "headlineText": "千葉県では、大雨に注意してください。",
        "dataTypeCode": "VPWW55",
        "warning": {
            "class10Items": [
                {"areaCode": "120010", "kinds": [
                    {"code": "03", "status": "発表"}]},
                {"areaCode": "120020", "kinds": [
                    {"code": "16", "status": "発表"}]},
                {"areaCode": "120030", "kinds": [
                    {"status": "発表警報・注意報はなし"}]},
            ],
            "class20Items": [
                {"areaCode": "1210000", "kinds": [
                    {"status": "発表警報・注意報はなし"}]},
            ],
        },
    },
    {
        "reportDatetime": "2026-12-31T23:05:00+09:00",
        "publishingOffice": "銚子地方気象台",
        "headlineText": "注意報を解除します。",
        "dataTypeCode": "VPWW61",
        "warning": {
            "class10Items": [
                {"areaCode": "120010", "kinds": [
                    {"code": "20", "status": "解除"}]},
            ],
            "class20Items": [
                {"areaCode": "1210000", "kinds": [
                    {"code": "20", "status": "解除"}]},
            ],
        },
    },
]

class TestWarnings(unittest.TestCase):
    def test_parse_city_area_and_pref(self):
        ws = parse_warnings(WARNING_JSON, now=WARNING_NOW)
        # 千葉市が主。解除は除き、深刻度順に並ぶ
        self.assertEqual([i.name for i in ws.city_items],
                         ["雷注意報", "強風注意報"])
        self.assertEqual(ws.area_name, "北西部")
        self.assertEqual([i.name for i in ws.area_items],
                         ["レベル3大雨警報", "強風注意報"])
        self.assertEqual(ws.max_severity, 1)  # 千葉市基準
        self.assertFalse(ws.stale)
        # 電文ごとの見出しを統合し、解除の見出しは混ぜない
        self.assertIn("大雨に注意", ws.headline)
        self.assertIn("強風に注意", ws.headline)
        self.assertNotIn("解除", ws.headline)
        # 県内一覧は一次細分区域のみ（市町村は重ねない）
        self.assertIn(("北東部", "16"),
                      [(r, i.code) for r, i in ws.pref_items])
        self.assertNotIn("南部", [r for r, _ in ws.pref_items])
        self.assertGreater(warning_severity("大雨特別警報"),
                           warning_severity("レベル4大雨危険警報"))
        self.assertGreater(warning_severity("暴風警報"),
                           warning_severity("強風注意報"))

    def test_parse_none(self):
        data = [{
            "reportDatetime": "2026-12-31T23:10:00+09:00",
            "publishingOffice": "銚子地方気象台",
            "headlineText": "注意報を解除します。",
            "warning": {
                "class10Items": [
                    {"areaCode": "120010", "kinds": [
                        {"status": "発表警報・注意報はなし"}]}],
                "class20Items": [
                    {"areaCode": "1210000", "kinds": [
                        {"code": "20", "status": "解除"}]}],
            },
        }]
        ws = parse_warnings(data, now=WARNING_NOW)
        self.assertEqual(ws.city_items, [])
        self.assertEqual(ws.headline, "")
        self.assertFalse(ws.stale)
        self.assertEqual(ws.max_severity, 0)

    def test_parse_stale_reports_are_not_shown_as_active(self):
        # 最新電文から48時間を過ぎたら、発表中として出さない
        fresh = parse_warnings(
            WARNING_JSON,
            now=WARNING_NOW + timedelta(hours=46))
        self.assertFalse(fresh.stale)
        self.assertTrue(fresh.city_items)
        stale = parse_warnings(
            WARNING_JSON,
            now=WARNING_NOW + timedelta(hours=49))
        self.assertTrue(stale.stale)
        self.assertEqual(stale.city_items, [])
        self.assertEqual(stale.area_items, [])
        self.assertEqual(stale.pref_items, [])
        self.assertEqual(stale.headline, "")
        self.assertEqual(render_warnings(stale).size, (WIDTH, HEIGHT))
    def test_render_warnings_and_page_order(self):
        ws = parse_warnings(WARNING_JSON, now=WARNING_NOW)
        none_ws = sample_warnings()
        none_ws.city_items = []
        none_ws.area_items = []
        none_ws.pref_items = []
        none_ws.headline = ""
        for img in (render_warnings(ws), render_warnings(none_ws),
                    render_warnings(sample_warnings()),
                    render_warnings(None)):
            self.assertEqual(img.size, (WIDTH, HEIGHT))
        # 天気5＋警報・注意報＋地震2 = 8ページ、警報は週間(5枚目)の次
        pages = render_pages(sample_forecast(), quakes=sample_quakes(),
                             warnings=ws, include_warnings=True)
        self.assertEqual(len(pages), 8)
        # 警報ページの最下行も丸角の安全幅内（モカちゃんは右下の絵）
        px = pages[5].load()
        xs = [x for y in range(266, HEIGHT) for x in range(160)
              if sum(px[x, y]) > 300]
        self.assertTrue(xs)
        self.assertGreaterEqual(min(xs), 30)


class TestQuake(unittest.TestCase):
    def test_parse_merges_same_event(self):
        quakes = parse_quake_list(QUAKE_JSON)
        self.assertEqual(len(quakes), 2)
        latest = quakes[0]
        self.assertEqual(latest.hypocenter, "茨城県沖")
        self.assertEqual(latest.magnitude, "3.8")
        self.assertEqual(latest.max_intensity, "3")
        self.assertEqual(latest.depth_km, 50)
        self.assertEqual(latest.local_intensity("12"), "1")
        self.assertEqual(latest.prefs[0].name, "茨城県")
        self.assertEqual(quakes[1].depth_label, "ごく浅い")

    def test_intensity_rank_and_label(self):
        self.assertLess(intensity_rank("4"), intensity_rank("5-"))
        self.assertLess(intensity_rank("5-"), intensity_rank("5+"))
        self.assertEqual(intensity_label("5-"), "5弱")
        self.assertEqual(intensity_label(""), "―")

    def test_should_alert(self):
        from datetime import timedelta
        quake = sample_quakes()[0]
        now = quake.origin_time + timedelta(minutes=5)
        self.assertTrue(should_alert({}, quake, 3, now=now))
        self.assertFalse(should_alert({quake.event_id: 3}, quake, 3, now=now))
        self.assertFalse(should_alert({}, quake, 4, now=now))
        old = quake.origin_time + timedelta(hours=2)
        self.assertFalse(should_alert({}, quake, 3, now=old))

    def test_render_quake_size(self):
        quakes = sample_quakes()
        for img in (render_quake(quakes[0], recent=quakes),
                    render_quake(quakes[0], alert=True),
                    render_quake(None)):
            self.assertEqual(img.size, (WIDTH, HEIGHT))
        pages = render_pages(sample_forecast(), quakes=quakes)
        # 天気5（今日→明日→週間）＋地震情報＋震度分布地図
        self.assertEqual(len(pages), 7)

    def test_render_quake_map(self):
        quakes = sample_quakes()
        for img in (render_quake_map(quakes[0]),
                    render_quake_map(quakes[0], alert=True),
                    render_quake_map(None)):
            self.assertEqual(img.size, (WIDTH, HEIGHT))
        self.assertEqual(len(PREF_CENTROIDS), 47)
        # 海岸線は実データ（Natural Earth 簡略化）で島ごとに分かれている
        self.assertGreater(len(_JAPAN_OUTLINES), 100)
        self.assertGreater(sum(len(o) for o in _JAPAN_OUTLINES), 3000)
        honshu = max(_JAPAN_OUTLINES, key=len)
        lons = [lon for lon, _ in honshu]
        lats = [lat for _, lat in honshu]
        self.assertTrue(130 < min(lons) < 132 and 141 < max(lons) < 143)
        self.assertTrue(33 < min(lats) < 34 and 41 < max(lats) < 42)
        # 震源が遠方でも描ける
        far = sample_quakes()[0]
        far.latitude, far.longitude = 20.0, 155.0
        self.assertEqual(render_quake_map(far).size, (WIDTH, HEIGHT))
        # 全国表示ではなく震源周辺の拡大表示（緯度幅は数度程度）
        lat_min, lat_max, lon_min, lon_max = _quake_viewport(
            [(36.3, 140.4)], (36.4, 140.7))
        self.assertLess(lat_max - lat_min, 6)
        self.assertTrue(lat_min < 36.4 < lat_max)
        self.assertTrue(lon_min < 140.7 < lon_max)
        # バッジ配色（記事写真: 1=白、2=水色、3=青、5-=黄、5+=橙）
        self.assertEqual(_badge_style("1")[0], (245, 245, 245))
        self.assertEqual(_badge_style("3")[0], (35, 105, 220))
        self.assertEqual(_badge_style("5-")[0], (255, 225, 0))
        self.assertEqual(_badge_style("5+")[0], (255, 145, 0))
        # 地域名の方角で代表点がずれる（北部は南部より北）
        north = _area_latlon("08", "茨城県北部")
        south = _area_latlon("08", "茨城県南部")
        self.assertGreater(north[0], south[0])

    def test_badge_digit_centered(self):
        # 震度バッジの数字はインク範囲がバッジ中央に来る
        # （アセンダ基準で置くと下にずれる回帰の防止）
        from PIL import Image, ImageDraw
        for value in ("1", "2", "4", "5-", "5+"):
            img = Image.new("RGB", (60, 60), (0, 0, 0))
            _square_badge(ImageDraw.Draw(img), 30, 30, value)
            _, text_color = _badge_style(value)
            px = img.load()
            pts = [(x, y) for y in range(22, 39) for x in range(22, 39)
                   if sum(abs(a - b) for a, b in zip(px[x, y], text_color))
                   < 320]
            cx = (min(p[0] for p in pts) + max(p[0] for p in pts)) / 2
            cy = (min(p[1] for p in pts) + max(p[1] for p in pts)) / 2
            self.assertAlmostEqual(cx, 30, delta=1.0, msg=value)
            self.assertAlmostEqual(cy, 30, delta=1.0, msg=value)

    def test_bottom_text_inside_rounded_corners(self):
        # 最下行の文字は丸角パネルで切れないよう左右32px内側に収める
        # （震度分布図の発生日時＋出典、天気・週間・地震情報の出典）
        quakes = sample_quakes()
        pages = render_pages(sample_forecast(), quakes=quakes)
        for img in pages:
            px = img.load()
            xs = [x for y in range(266, HEIGHT) for x in range(WIDTH)
                  if sum(px[x, y]) > 300]
            self.assertTrue(xs)
            self.assertGreaterEqual(min(xs), 30)
            self.assertLessEqual(max(xs), WIDTH - 31)

    def test_long_weather_text_wraps_inside_width(self):
        # 長い予報文は左右にはみ出さず2行に折り返す
        # （2027-01-01実機で「くもり 夜晴れ 所により 夕方まで
        # 雨で雷を伴う」がはみ出した回帰の防止）
        from PIL import Image, ImageDraw
        draw = ImageDraw.Draw(Image.new("RGB", (WIDTH, HEIGHT)))
        long_text = "くもり 夜晴れ 所により 夕方まで雨で雷を伴う"
        font, lines = _weather_text_layout(draw, long_text, WIDTH - 28)
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertLessEqual(_text_w(draw, line, font), WIDTH - 28)
        # 短い文は従来どおり1行
        font, lines = _weather_text_layout(draw, "晴れ 時々 くもり",
                                           WIDTH - 28)
        self.assertEqual(lines, ["晴れ 時々 くもり"])
        # 実描画でも予報文の帯（y=120〜162）の文字が左右14px内側に収まる
        fc = sample_forecast()
        fc.days[0].weather = long_text.replace(" ", "　")
        img = render_forecast_page(fc, "pop")
        px = img.load()
        xs = [x for y in range(120, 163) for x in range(WIDTH)
              if sum(px[x, y]) > 500]
        self.assertTrue(xs)
        self.assertGreaterEqual(min(xs), 13)
        self.assertLessEqual(max(xs), WIDTH - 14)
        # 2行目と時系列パネル（y=172）の間には余白がある
        # （2027-01-01に2行目がパネル上端へ被った回帰の防止）
        gap = [sum(px[x, y]) for y in range(163, 172)
               for x in range(WIDTH)]
        self.assertLess(max(gap), 100)


P2P_JSON = [
    # 同一地震の続報: 震度速報（震源なし）→ 震源・震度情報
    {"id": "aaa", "code": 551,
     "earthquake": {"time": "2026/12/28 00:03:00", "maxScale": 30,
                    "hypocenter": {"name": "", "magnitude": -1, "depth": -1}},
     "issue": {"type": "ScalePrompt", "time": "2026/12/28 00:04:00"},
     "points": [{"pref": "茨城県", "addr": "茨城県北部", "scale": 30,
                 "isArea": True}]},
    {"id": "bbb", "code": 551,
     "earthquake": {"time": "2026/12/28 00:03:00", "maxScale": 45,
                    "hypocenter": {"name": "茨城県沖", "magnitude": 4.1,
                                   "depth": 60, "latitude": 36.4,
                                   "longitude": 140.7}},
     "issue": {"type": "DetailScale", "time": "2026/12/28 00:06:00"},
     "points": [{"pref": "茨城県", "addr": "水戸市", "scale": 45,
                 "isArea": False},
                {"pref": "千葉県", "addr": "千葉市", "scale": 20,
                 "isArea": False}]},
    {"id": "bbb", "code": 551,  # 同一電文の重複配信
     "earthquake": {"time": "2026/12/28 00:03:00", "maxScale": 45,
                    "hypocenter": {"name": "茨城県沖", "magnitude": 4.1,
                                   "depth": 60}},
     "issue": {"type": "DetailScale", "time": "2026/12/28 00:06:00"},
     "points": []},
]

WOLFX_EEW_JSON = {
    "type": "jma_eew", "Title": "緊急地震速報（警報）",
    "EventID": "20261228000330", "Serial": 3,
    "AnnouncedTime": "2026/12/28 00:03:50",
    "OriginTime": "2026/12/28 00:03:21",
    "Hypocenter": "茨城県沖", "Magnitude": 5.2, "Depth": 50,
    "MaxIntensity": "5弱", "isWarn": True, "isFinal": False,
    "isCancel": False, "isTraining": False,
    "WarnArea": [{"Chiiki": "茨城県北部", "Shindo1": "5弱",
                  "Shindo2": "4", "Type": "警報", "Arrive": "到達予測"}],
}


class TestP2pQuake(unittest.TestCase):
    def test_scale_to_intensity(self):
        self.assertEqual(scale_to_intensity(10), "1")
        self.assertEqual(scale_to_intensity(45), "5-")
        self.assertEqual(scale_to_intensity(50), "5+")
        self.assertEqual(scale_to_intensity(70), "7")
        self.assertEqual(scale_to_intensity(-1), "")

    def test_history_merges_followups_and_dedupes(self):
        quakes = parse_p2p_history(P2P_JSON)
        self.assertEqual(len(quakes), 1)
        q = quakes[0]
        self.assertEqual(q.hypocenter, "茨城県沖")
        self.assertEqual(q.magnitude, "4.1")
        self.assertEqual(q.max_intensity, "5-")
        self.assertEqual(q.depth_km, 60)
        self.assertEqual(q.local_intensity("12"), "2")
        # 震度速報の地域単位震度が、震源・震度情報へマージ後も残る
        self.assertEqual([(a.pref_code, a.name, a.max_intensity)
                          for a in q.areas],
                         [("08", "茨城県北部", "3")])
        self.assertEqual(q.title, "震源・震度情報")
        self.assertIn("P2P地震情報", q.source)

    def test_non_quake_message_ignored(self):
        self.assertIsNone(parse_p2p_message({"code": 552}))
        self.assertIsNone(parse_p2p_message({"code": 551, "earthquake": {}}))


class TestWolfxEew(unittest.TestCase):
    def test_parse(self):
        eew = parse_wolfx_eew(WOLFX_EEW_JSON)
        self.assertEqual(eew.hypocenter, "茨城県沖")
        self.assertEqual(eew.max_intensity, "5-")
        self.assertEqual(eew.serial, 3)
        self.assertTrue(eew.is_warn)
        self.assertTrue(eew.is_active)
        self.assertEqual(eew.warn_areas[0].shindo_label, "4〜5弱")

    def test_heartbeat_and_final(self):
        self.assertIsNone(parse_wolfx_eew({"type": "heartbeat"}))
        final = parse_wolfx_eew({**WOLFX_EEW_JSON, "isFinal": True})
        self.assertFalse(final.is_active)

    def test_render_eew_size(self):
        for img in (render_eew(sample_eew()),
                    render_eew(parse_wolfx_eew(WOLFX_EEW_JSON))):
            self.assertEqual(img.size, (WIDTH, HEIGHT))


class TestStartupRetry(unittest.TestCase):
    """Pi再起動直後のDNS未解決等で常駐が落ちないこと。"""

    def test_retry_delay_backoff_capped(self):
        delays = [app_module._weather_retry_delay(i) for i in range(6)]
        self.assertEqual(delays, [5.0, 10.0, 20.0, 30.0, 30.0, 30.0])

    def test_initial_weather_failure_waits_in_daemon(self):
        dns_error = OSError("Temporary failure in name resolution")
        with mock.patch.object(app_module, "_load_weather_pages",
                               side_effect=dns_error):
            fc, pages, ready, warnings = \
                app_module._load_initial_weather_pages(
                    SimpleNamespace(once=False))
        self.assertIsNone(fc)
        self.assertFalse(ready)
        self.assertIsNone(warnings)
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0].size, (WIDTH, HEIGHT))

    def test_initial_weather_failure_raises_in_once(self):
        with mock.patch.object(app_module, "_load_weather_pages",
                               side_effect=OSError("DNS")):
            with self.assertRaises(OSError):
                app_module._load_initial_weather_pages(
                    SimpleNamespace(once=True))

    def test_open_transport_retries_in_daemon(self):
        transport = mock.Mock()
        transport.open.side_effect = [RuntimeError("no device"),
                                      RuntimeError("no device"), None]
        sleeps = []
        app_module._open_transport(transport, object(), retry=True,
                                   sleep=sleeps.append)
        self.assertEqual(transport.open.call_count, 3)
        self.assertEqual(sleeps, [5.0, 10.0])

    def test_open_transport_no_retry_in_once(self):
        transport = mock.Mock()
        transport.open.side_effect = RuntimeError("no device")
        with self.assertRaises(RuntimeError):
            app_module._open_transport(transport, object(), retry=False,
                                       sleep=lambda s: None)
        self.assertEqual(transport.open.call_count, 1)


class TestWebSocketFrame(unittest.TestCase):
    def test_encode_frame_masked(self):
        frame = encode_frame(1, b"ping", mask_key=b"\x01\x02\x03\x04")
        self.assertEqual(frame[0], 0x81)
        self.assertEqual(frame[1], 0x80 | 4)
        payload = bytes(b ^ b"\x01\x02\x03\x04"[i % 4]
                        for i, b in enumerate(frame[6:]))
        self.assertEqual(payload, b"ping")


class TestProtocol(unittest.TestCase):
    def test_ping_and_tags(self):
        self.assertEqual(P.describe(P.PING), "ping")
        pkt = P.cwpa_packet(0x1234, 0x5678)
        self.assertEqual(P.describe(pkt), "sync/cwpa")
        self.assertEqual(int.from_bytes(pkt[:4], "little"), len(pkt))
        self.assertEqual(P.read_u64(pkt, 20), 0x1234)

    def test_feed_packet_length(self):
        pkt = P.feed_packet(0x99, b"\x00\x00\x00\x01\x65\x88", 0, 240, 296)
        self.assertEqual(P.describe(pkt), "asyn/feed")
        self.assertEqual(int.from_bytes(pkt[:4], "little"), len(pkt))


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg が必要")
class TestEncodeAndFileTransport(unittest.TestCase):
    def test_encode_and_dump(self):
        import tempfile
        page = render_pages(sample_forecast())[0]
        frame = encode_image(page)
        self.assertTrue(frame.avcc)
        self.assertTrue(frame.sample)
        nal_types = [n[0] & 0x1F for n in split_annexb(frame.annexb)]
        self.assertIn(7, nal_types)  # SPS
        self.assertIn(5, nal_types)  # IDR
        with tempfile.TemporaryDirectory() as td:
            dump = Path(td) / "packets.bin"
            t = FileTransport(dump)
            t.open(frame)
            t.send_frame(frame, 0)
            t.close()
            data = dump.read_bytes()
            self.assertGreater(len(data), len(frame.sample))
            self.assertEqual(data[:len(P.PING)], P.PING)

class TestBadgeCentering(unittest.TestCase):
    def test_warning_badge_text_centered(self):
        # 警報バッジの文字はインク範囲がバッジ中央に来る
        # （アセンダ基準で置くと下にずれる回帰の防止。震度バッジと同じ）
        def ink_center(img, box):
            px = img.load()
            pts = [(x, y) for y in range(box[1], box[3] + 1)
                   for x in range(box[0], box[2] + 1)
                   if min(px[x, y]) > 180]  # 白文字の芯だけ拾う
            self.assertTrue(pts)
            return ((min(p[0] for p in pts) + max(p[0] for p in pts)) / 2,
                    (min(p[1] for p in pts) + max(p[1] for p in pts)) / 2)

        # 警報: 1行目バッジは x 17〜69 / y 85〜104（中心 43, 94.5）
        warning = render_warnings(sample_warnings())
        cx, cy = ink_center(warning, (17, 85, 69, 104))
        self.assertAlmostEqual(cx, 43, delta=1.0)
        self.assertAlmostEqual(cy, 94.5, delta=1.0)


if __name__ == "__main__":
    unittest.main()
