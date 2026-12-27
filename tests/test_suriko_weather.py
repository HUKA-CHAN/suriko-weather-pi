import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from suriko_weather import protocol as P
from suriko_weather.encoder import encode_image, split_annexb
from suriko_weather.jma import parse_forecast, sample_forecast
from suriko_weather.render import HEIGHT, WIDTH, render_pages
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
