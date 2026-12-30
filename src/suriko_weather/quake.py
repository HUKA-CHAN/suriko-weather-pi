"""地震情報（震度・震源）の取得と解析。

主経路は Touch Lab 第7回と同じく P2P地震情報:
  WebSocket: wss://api.p2pquake.net/v2/ws （code=551 が地震情報）
  HTTP履歴:  https://api.p2pquake.net/v2/history?codes=551&limit=N
  仕様: https://www.p2pquake.net/develop/json_api_v2/
  商用・非商用とも無償。レート制限は /history 60回/分、
  /ws 2接続（いずれもIPごと）。同一電文が複数回届くことがあるため
  id で重複を除く。電文ごとに id は異なるので、同一地震の続報は
  発生時刻（earthquake.time）で束ねる。

フォールバックは気象庁ホームページの地震一覧JSON:
  https://www.jma.go.jp/bosai/quake/data/list.json
（仕様書のある公開APIではないため、形式・URLは予告なく変わる
可能性がある。同一eidの「震度速報」「震源に関する情報」
「震源・震度情報」を1件へ統合する。）

緊急地震速報は eew.py（Wolfx経由）が担当する。
"""
from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .jma import JST, USER_AGENT

QUAKE_LIST_URL = "https://www.jma.go.jp/bosai/quake/data/list.json"
P2P_WS_URL = "wss://api.p2pquake.net/v2/ws"
P2P_HISTORY_URL = "https://api.p2pquake.net/v2/history?codes=551&limit={limit}"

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
class AreaIntensity:
    """地域（一次細分区域など）単位の最大震度。分布図のバッジ用。"""
    pref_code: str
    name: str            # 例: 静岡県西部、茨城県北部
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
    areas: list[AreaIntensity] = field(default_factory=list)
    source: str = "気象庁"     # 表示用出典（例: 気象庁（P2P地震情報経由））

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


def fetch_quakes_jma(timeout: float = 20) -> list[Earthquake]:
    """フォールバック: 気象庁ホームページの地震一覧JSON。"""
    req = urllib.request.Request(QUAKE_LIST_URL,
                                 headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return parse_quake_list(data)


# --- P2P地震情報 -----------------------------------------------------------

_PREF_CODE_BY_NAME = {name: code for code, name in PREF_NAMES.items()}

_P2P_ISSUE_TITLES = {
    "ScalePrompt": "震度速報",
    "Destination": "震源に関する情報",
    "DetailScale": "震源・震度情報",
    "Foreign": "遠地地震に関する情報",
    "Other": "地震情報",
}


def scale_to_intensity(scale) -> str:
    """P2Pの震度スケール（10=震度1 … 45=5弱, 50=5強, 70=7）を内部表記へ。

    -1 等の不明値は空文字。46（5弱以上）等の端数は下側に寄せる。
    """
    try:
        s = int(scale)
    except (TypeError, ValueError):
        return ""
    for threshold, label in ((70, "7"), (60, "6+"), (55, "6-"),
                             (50, "5+"), (45, "5-"), (40, "4"),
                             (30, "3"), (20, "2"), (10, "1")):
        if s >= threshold:
            return label
    return ""


def _p2p_dt(s) -> datetime | None:
    """P2Pの "2026/12/28 15:35:00"（JST。ミリ秒付きもあり）を変換。"""
    s = str(s or "").strip()
    for fmt in ("%Y/%m/%d %H:%M:%S.%f", "%Y/%m/%d %H:%M:%S",
                "%Y/%m/%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=JST)
        except ValueError:
            continue
    return None


def parse_p2p_message(data: dict) -> Earthquake | None:
    """P2P地震情報 code=551 の電文1件を Earthquake へ。

    同一地震の続報は発生時刻が同じなので、event_id は発生時刻から
    作り、merge_quake() で束ねられるようにする。
    """
    if not isinstance(data, dict) or data.get("code") != 551:
        return None
    eq_data = data.get("earthquake") or {}
    origin = _p2p_dt(eq_data.get("time"))
    if origin is None:
        return None
    hypo = eq_data.get("hypocenter") or {}
    issue = data.get("issue") or {}
    try:
        mag_f = float(hypo.get("magnitude"))
        magnitude = f"{mag_f:.1f}" if mag_f > 0 else ""
    except (TypeError, ValueError):
        magnitude = ""
    try:
        depth = float(hypo.get("depth"))
        depth_km = depth if depth >= 0 else None  # -1=不明、0=ごく浅い
    except (TypeError, ValueError):
        depth_km = None
    prefs_by_code: dict[str, PrefIntensity] = {}
    areas_by_key: dict[tuple[str, str], AreaIntensity] = {}
    for point in data.get("points") or []:
        if not isinstance(point, dict):
            continue
        name = str(point.get("pref", "") or "")
        code = _PREF_CODE_BY_NAME.get(name, "")
        inten = scale_to_intensity(point.get("scale"))
        if not code or not inten:
            continue
        cur = prefs_by_code.get(code)
        if cur is None:
            prefs_by_code[code] = PrefIntensity(code, name, inten)
        elif intensity_rank(inten) > intensity_rank(cur.max_intensity):
            cur.max_intensity = inten
        # 震度速報の points は地域（isArea）単位。分布図のバッジに使う。
        # 震源・震度情報の市区町村単位は数が多すぎるので保持しない
        # （地域分は先行する震度速報から merge_quake で引き継がれる）。
        addr = str(point.get("addr", "") or "").strip()
        if point.get("isArea") and addr:
            key = (code, addr)
            cur_area = areas_by_key.get(key)
            if cur_area is None:
                areas_by_key[key] = AreaIntensity(code, addr, inten)
            elif intensity_rank(inten) > intensity_rank(
                    cur_area.max_intensity):
                cur_area.max_intensity = inten
    quake = Earthquake(
        event_id="p2p:" + origin.strftime("%Y%m%d%H%M%S"),
        report_time=_p2p_dt(issue.get("time")) or _p2p_dt(data.get("time")),
        origin_time=origin,
        title=_P2P_ISSUE_TITLES.get(str(issue.get("type", "")), "地震情報"),
        hypocenter=str(hypo.get("name", "") or ""),
        magnitude=magnitude,
        max_intensity=scale_to_intensity(eq_data.get("maxScale")),
        depth_km=depth_km,
        latitude=hypo.get("latitude") if isinstance(
            hypo.get("latitude"), (int, float)) else None,
        longitude=hypo.get("longitude") if isinstance(
            hypo.get("longitude"), (int, float)) else None,
        prefs=sorted(prefs_by_code.values(),
                     key=lambda p: (-intensity_rank(p.max_intensity), p.code)),
        areas=sorted(areas_by_key.values(),
                     key=lambda a: (-intensity_rank(a.max_intensity),
                                    a.pref_code, a.name)),
        source="気象庁（P2P地震情報経由）",
    )
    return quake


def merge_quake(base: Earthquake, incoming: Earthquake) -> Earthquake:
    """同一地震の続報を base へ統合して返す（新しい情報で補完）。"""
    if incoming.report_time and (base.report_time is None
                                 or incoming.report_time >= base.report_time):
        base.report_time = incoming.report_time
        if incoming.title:
            base.title = incoming.title
    base.hypocenter = incoming.hypocenter or base.hypocenter
    base.magnitude = incoming.magnitude or base.magnitude
    if intensity_rank(incoming.max_intensity) > intensity_rank(base.max_intensity):
        base.max_intensity = incoming.max_intensity
    if incoming.depth_km is not None:
        base.depth_km = incoming.depth_km
    if incoming.latitude is not None:
        base.latitude, base.longitude = incoming.latitude, incoming.longitude
    by_code = {p.code: p for p in base.prefs}
    for p in incoming.prefs:
        cur = by_code.get(p.code)
        if cur is None:
            base.prefs.append(p)
            by_code[p.code] = p
        elif intensity_rank(p.max_intensity) > intensity_rank(cur.max_intensity):
            cur.max_intensity = p.max_intensity
    base.prefs.sort(key=lambda p: (-intensity_rank(p.max_intensity), p.code))
    by_area = {(a.pref_code, a.name): a for a in base.areas}
    for a in incoming.areas:
        cur = by_area.get((a.pref_code, a.name))
        if cur is None:
            base.areas.append(a)
            by_area[(a.pref_code, a.name)] = a
        elif intensity_rank(a.max_intensity) > intensity_rank(
                cur.max_intensity):
            cur.max_intensity = a.max_intensity
    base.areas.sort(key=lambda a: (-intensity_rank(a.max_intensity),
                                   a.pref_code, a.name))
    base.source = incoming.source or base.source
    return base


def merge_quakes(quakes: list[Earthquake],
                 incoming: Earthquake) -> list[Earthquake]:
    """incoming を一覧へ統合し、発生時刻の新しい順で返す。"""
    for q in quakes:
        if q.event_id == incoming.event_id:
            merge_quake(q, incoming)
            break
    else:
        quakes = quakes + [incoming]
    quakes.sort(key=lambda q: q.origin_time or datetime.min.replace(tzinfo=JST),
                reverse=True)
    return quakes[:20]


def parse_p2p_history(data: list) -> list[Earthquake]:
    quakes: list[Earthquake] = []
    seen_ids: set[str] = set()
    for entry in data or []:
        if not isinstance(entry, dict):
            continue
        mid = str(entry.get("id", "") or "")
        if mid and mid in seen_ids:
            continue
        seen_ids.add(mid)
        quake = parse_p2p_message(entry)
        if quake is not None:
            quakes = merge_quakes(quakes, quake)
    return quakes


def fetch_quakes_p2p(limit: int = 20, timeout: float = 20) -> list[Earthquake]:
    req = urllib.request.Request(P2P_HISTORY_URL.format(limit=limit),
                                 headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return parse_p2p_history(data)


def fetch_quakes(timeout: float = 20) -> list[Earthquake]:
    """P2P地震情報を主経路とし、失敗時は気象庁JSONへフォールバック。"""
    try:
        quakes = fetch_quakes_p2p(timeout=timeout)
        if quakes:
            return quakes
    except Exception:
        pass
    return fetch_quakes_jma(timeout=timeout)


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
        areas=[
            AreaIntensity("08", "茨城県北部", "3"),
            AreaIntensity("08", "茨城県南部", "2"),
            AreaIntensity("09", "栃木県北部", "2"),
            AreaIntensity("09", "栃木県南部", "1"),
            AreaIntensity("07", "福島県中通り", "1"),
            AreaIntensity("07", "福島県浜通り", "1"),
            AreaIntensity("10", "群馬県南部", "1"),
            AreaIntensity("11", "埼玉県北部", "1"),
            AreaIntensity("12", "千葉県北東部", "1"),
            AreaIntensity("12", "千葉県北西部", "1"),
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
