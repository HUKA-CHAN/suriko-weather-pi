import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from suriko_weather import protocol as P
from suriko_weather.encoder import encode_image, split_annexb
from suriko_weather.jma import parse_forecast, sample_forecast
from suriko_weather.quake import (intensity_label, intensity_rank,
                                  parse_quake_list, sample_quakes,
                                  should_alert)
from suriko_weather.render import HEIGHT, WIDTH, render_pages, render_quake
from suriko_weather.transport import FileTransport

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


class TestRender(unittest.TestCase):
    def test_pages_size(self):
        pages = render_pages(sample_forecast())
        self.assertEqual(len(pages), 3)
        for page in pages:
            self.assertEqual(page.size, (WIDTH, HEIGHT))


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
        self.assertEqual(len(pages), 4)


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


if __name__ == "__main__":
    unittest.main()
