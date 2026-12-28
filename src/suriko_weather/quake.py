"""気象庁の地震情報JSON取得と解析。

出典データ: https://www.jma.go.jp/bosai/quake/data/list.json
（気象庁ホームページが読み込んでいるJSON。仕様書のある公開APIでは
ないため、形式・URLは予告なく変わる可能性がある。解析は欠けた項目に
寛容にしてある。）

一覧には同一の地震（eid）について「震度速報」「震源に関する情報」
「震源・震度情報」が別々に並ぶため、eidごとに1件へ統合する。

注意: これは発表済み情報のポーリング表示であり、緊急地震速報の
代わりにはならない。
"""
from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .jma import JST, USER_AGENT

QUAKE_LIST_URL = "https://www.jma.go.jp/bosai/quake/data/list.json"

# 都道府県コード（JIS X 0401）→ 名前。一覧JSONの int[].code に対応。
PREF_NAMES = {
    "01": "北海道", "02": "青森県", "03": "岩手県", "04": "宮城県",
    "05": "秋田県", "06": "山形県", "07": "福島県", "08": "茨城県",
    "09": "栃木県", "10": "群馬県", "11": "埼玉県", "12": "千葉県",
    "13": "東京都", "14": "神奈川県", "15": "新潟県", "16": "富山県",
    "17": "石川県", "18": "福井県", "19": "山梨県", "20": "長野県",
    "21": "岐阜県", "22": "静岡県", "23": "愛知県", "24": "三重県",
    "25": "滋賀県", "26": "京都府", "27": "大阪府", "28": "兵庫県",
    "29": "奈良県", "30": "和歌山県", "31": "鳥取県", "32": "島根県",
    "33": "岡山県", "34": "広島県", "35": "山口県", "36": "徳島県",
    "37": "香川県", "38": "愛媛県", "39": "高知県", "40": "福岡県",
    "41": "佐賀県", "42": "長崎県", "43": "熊本県", "44": "大分県",
    "45": "宮崎県", "46": "鹿児島県", "47": "沖縄県",
}

# 震度表記（"1"〜"7"、"5-"/"5+" 等）の強さ順位。比較・閾値判定用。
_INTENSITY_RANK = {
    "1": 1, "2": 2, "3": 3, "4": 4,
    "5-": 5, "5+": 6, "6-": 7, "6+": 8, "7": 9,
}
_INTENSITY_LABEL = {
    "5-": "5弱", "5+": "5強", "6-": "6弱", "6+": "6強",
}


def intensity_rank(value: str) -> int:
    """震度表記の順位。未知・空は0。"""
    return _INTENSITY_RANK.get((value or "").strip(), 0)


def intensity_label(value: str) -> str:
    """表示用震度（"5-"→"5弱"）。空は"―"。"""
    value = (value or "").strip()
    if not value:
        return "―"
    return _INTENSITY_LABEL.get(value, value)


@dataclass
class PrefIntensity:
    code: str
    name: str
    max_intensity: str


@dataclass
class Earthquake:
    event_id: str
    report_time: datetime | None = None
    origin_time: datetime | None = None
    title: str = ""            # 例: 震源・震度情報
    hypocenter: str = ""       # 例: 茨城県沖
    magnitude: str = ""
    max_intensity: str = ""    # 例: "3", "5-"
    depth_km: float | None = None
    latitude: float | None = None
    longitude: float | None = None
    prefs: list[PrefIntensity] = field(default_factory=list)

    def local_intensity(self, pref_code: str = "12") -> str:
        """指定都道府県の最大震度。観測がなければ空文字。"""
        for p in self.prefs:
            if p.code == pref_code:
                return p.max_intensity
        return ""

    @property
    def depth_label(self) -> str:
        if self.depth_km is None:
            return ""
        if self.depth_km <= 0:
            return "ごく浅い"
        return f"{self.depth_km:.0f}km"


def _dt(s) -> datetime | None:
    try:
        return datetime.fromisoformat(str(s))
    except (ValueError, TypeError):
        return None


_COD_RE = re.compile(r"([+-][\d.]+)([+-][\d.]+)([+-][\d.]+)/")


def _parse_cod(cod: str) -> tuple[float | None, float | None, float | None]:
    """cod（例 "+36.4+140.7-50000/"）→ (緯度, 経度, 深さkm)。"""
    m = _COD_RE.match(cod or "")
    if not m:
        return None, None, None
    lat, lon, depth_m = (float(m.group(i)) for i in (1, 2, 3))
    return lat, lon, abs(depth_m) / 1000.0


def _merge_entry(eq: Earthquake, entry: dict) -> None:
    """同一eidの別発表（震度速報など）の項目を補完する。"""
    rdt = _dt(entry.get("rdt"))
    if rdt and (eq.report_time is None or rdt > eq.report_time):
        eq.report_time = rdt
        eq.title = entry.get("ttl", eq.title) or eq.title
    eq.origin_time = eq.origin_time or _dt(entry.get("at"))
    eq.hypocenter = eq.hypocenter or entry.get("anm", "") or ""
    eq.magnitude = eq.magnitude or str(entry.get("mag", "") or "")
    maxi = str(entry.get("maxi", "") or "")
    if intensity_rank(maxi) > intensity_rank(eq.max_intensity):
        eq.max_intensity = maxi
    if eq.latitude is None and entry.get("cod"):
        eq.latitude, eq.longitude, eq.depth_km = _parse_cod(entry["cod"])
    for item in entry.get("int", []) or []:
        code = str(item.get("code", "")).zfill(2)
        maxi = str(item.get("maxi", "") or "")
        if not maxi:
            continue
        for p in eq.prefs:
            if p.code == code:
                if intensity_rank(maxi) > intensity_rank(p.max_intensity):
                    p.max_intensity = maxi
                break
        else:
            eq.prefs.append(PrefIntensity(
                code=code, name=PREF_NAMES.get(code, code),
                max_intensity=maxi))


def parse_quake_list(data: list) -> list[Earthquake]:
    """list.json（配列）を地震ごとに統合し、発生時刻の新しい順に返す。"""
    by_id: dict[str, Earthquake] = {}
    for entry in data or []:
        eid = str(entry.get("eid", "") or "")
        if not eid:
            continue
        eq = by_id.setdefault(eid, Earthquake(event_id=eid))
        _merge_entry(eq, entry)
    quakes = [q for q in by_id.values() if q.origin_time is not None]
    for q in quakes:
        q.prefs.sort(key=lambda p: (-intensity_rank(p.max_intensity), p.code))
    quakes.sort(key=lambda q: q.origin_time, reverse=True)
    return quakes


def fetch_quakes(timeout: float = 20) -> list[Earthquake]:
    req = urllib.request.Request(QUAKE_LIST_URL,
                                 headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return parse_quake_list(data)


def should_alert(seen: dict[str, int], quake: Earthquake,
                 min_rank: int, now: datetime | None = None,
                 max_age_minutes: float = 30) -> bool:
    """割り込み表示すべき新しい地震かどうか。

    seen は event_id → 既知の最大震度順位。未見、または既知より
    震度が上がって閾値以上になった場合に True。発生から時間が
    経ちすぎたもの（起動直後の古い地震など）は対象外。
    """
    now = now or datetime.now(JST)
    rank = intensity_rank(quake.max_intensity)
    if rank < min_rank or quake.origin_time is None:
        return False
    if now - quake.origin_time > timedelta(minutes=max_age_minutes):
        return False
    return rank > seen.get(quake.event_id, 0)


def sample_quakes(now: datetime | None = None) -> list[Earthquake]:
    """ネットなし・テスト用のサンプル（実在の地震ではない）。"""
    now = (now or datetime.now(JST)).replace(second=0, microsecond=0)
    latest = Earthquake(
        event_id="sample-1",
        report_time=now - timedelta(minutes=3),
        origin_time=now - timedelta(minutes=6),
        title="震源・震度情報（サンプル）",
        hypocenter="茨城県沖",
        magnitude="3.8",
        max_intensity="3",
        depth_km=50,
        latitude=36.4,
        longitude=140.7,
        prefs=[
            PrefIntensity("08", "茨城県", "3"),
            PrefIntensity("09", "栃木県", "2"),
            PrefIntensity("07", "福島県", "1"),
            PrefIntensity("10", "群馬県", "1"),
            PrefIntensity("11", "埼玉県", "1"),
            PrefIntensity("12", "千葉県", "1"),
        ],
    )
    older = Earthquake(
        event_id="sample-2",
        report_time=now - timedelta(hours=2),
        origin_time=now - timedelta(hours=2, minutes=3),
        title="震源・震度情報（サンプル）",
        hypocenter="石川県能登地方",
        magnitude="2.4",
        max_intensity="1",
        depth_km=10,
        prefs=[PrefIntensity("17", "石川県", "1")],
    )
    return [latest, older]
