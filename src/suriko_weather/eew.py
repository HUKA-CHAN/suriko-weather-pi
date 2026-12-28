"""Wolfx 経由の緊急地震速報（気象庁発表）の受信と解析。

接続先（Wolfx 公式ドキュメント https://wolfx.jp/docs/open-api /
https://wolfx.jp/docs/websocket ）:
  WebSocket: wss://ws-api.wolfx.jp/jma_eew
    - 接続時と以降1分ごとに heartbeat（type="heartbeat"）が届く。
      返信は不要。テキスト "ping" を送ると "pong" が返る。
    - キャッシュ済み最新電文は接続後に "query_jmaeew" を送ると取れる。
    - 接続は使い回し、短時間の再接続を繰り返さないこと。
  HTTP: https://api.wolfx.jp/jma_eew.json （最新電文1件）

利用規約（https://wolfx.jp/legal/terms ）の要点:
  - 商用・非商用とも無料。データを他者へ提供する場合は出典として
    Wolfx Project を明記する（本プロジェクトは画面フッターに表示）。
  - 気象庁等の発表については Wolfx は配信経路であり、発表元と
    区別すること。
  - 自分・家庭内向けの表示は個別許可不要。中央受信したデータを
    元に、他者へ継続的に速報を配信する独立サービスや、代替となる
    公開API/ミラーを作る場合は事前許可が必要。
  - 非公式プロジェクトであり、遅延・欠落・誤りの可能性がある。
    公式警報・避難情報の代わりにはならない。

注意: 緊急地震速報は続報で内容が変わり、取消・最終報もある。
訓練電文（isTraining）は通常表示しない。
"""
from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .jma import JST, USER_AGENT

WOLFX_EEW_WS_URL = "wss://ws-api.wolfx.jp/jma_eew"
WOLFX_EEW_HTTP_URL = "https://api.wolfx.jp/jma_eew.json"

_INTENSITY_NORMALIZE = {
    "5弱": "5-", "5強": "5+", "6弱": "6-", "6強": "6+",
    "不明": "", "": "",
}


def normalize_intensity(value) -> str:
    """Wolfx の "5弱" 等を内部表記 "5-" へ。未知は空文字。"""
    s = str(value or "").strip()
    return _INTENSITY_NORMALIZE.get(s, s)


@dataclass
class WarnArea:
    name: str
    shindo1: str = ""   # 予測震度の上限
    shindo2: str = ""   # 予測震度の下限
    kind: str = ""      # 予報 / 警報
    arrive: str = ""    # 到達予測の説明

    @property
    def shindo_label(self) -> str:
        from .quake import intensity_label
        hi = intensity_label(normalize_intensity(self.shindo1))
        lo = normalize_intensity(self.shindo2)
        if lo and lo != normalize_intensity(self.shindo1):
            return f"{intensity_label(lo)}〜{hi}"
        return hi


@dataclass
class Eew:
    event_id: str
    serial: int = 0
    title: str = ""             # 緊急地震速報（警報）等
    announced_time: datetime | None = None
    origin_time: datetime | None = None
    hypocenter: str = ""
    magnitude: str = ""
    depth_km: float | None = None
    max_intensity: str = ""     # 内部表記 "5-" 等（予測）
    is_warn: bool = False
    is_final: bool = False
    is_cancel: bool = False
    is_training: bool = False
    is_assumption: bool = False
    warn_areas: list[WarnArea] = field(default_factory=list)

    @property
    def is_active(self) -> bool:
        """表示を続けるべき速報か（最終報・取消・訓練は除く）。"""
        return not (self.is_final or self.is_cancel or self.is_training)

    @property
    def depth_label(self) -> str:
        if self.depth_km is None:
            return ""
        return f"{self.depth_km:.0f}km"

    def is_recent(self, now: datetime | None = None,
                  max_age_minutes: float = 3) -> bool:
        now = now or datetime.now(JST)
        t = self.announced_time or self.origin_time
        return t is not None and now - t <= timedelta(minutes=max_age_minutes)


def _dt(s) -> datetime | None:
    """Wolfx の "2026/12/28 00:04:12"（JST）を datetime へ。"""
    try:
        return datetime.strptime(str(s).strip(), "%Y/%m/%d %H:%M:%S") \
            .replace(tzinfo=JST)
    except (ValueError, TypeError):
        return None


def parse_wolfx_eew(data: dict) -> Eew | None:
    """Wolfx jma_eew の JSON 1件を解析。heartbeat 等は None。"""
    if not isinstance(data, dict):
        return None
    if data.get("type") in ("heartbeat", "pong"):
        return None
    if not data.get("EventID") and not data.get("Title"):
        return None
    mag = data.get("Magnitude", data.get("Magunitude"))
    try:
        mag_f = float(mag)
        # 0=不明、仮定震源では1.0固定（実測値ではない）
        magnitude = "" if mag_f == 0 or data.get("isAssumption") else f"{mag_f:.1f}"
    except (TypeError, ValueError):
        magnitude = ""
    try:
        depth = float(data.get("Depth"))
        depth_km = depth if depth > 0 else None
    except (TypeError, ValueError):
        depth_km = None
    areas = []
    for a in data.get("WarnArea") or []:
        if not isinstance(a, dict) or not a.get("Chiiki"):
            continue
        areas.append(WarnArea(
            name=str(a["Chiiki"]),
            shindo1=str(a.get("Shindo1", "") or ""),
            shindo2=str(a.get("Shindo2", "") or ""),
            kind=str(a.get("Type", "") or ""),
            arrive=str(a.get("Arrive", "") or ""),
        ))
    try:
        serial = int(data.get("Serial") or 0)
    except (TypeError, ValueError):
        serial = 0
    return Eew(
        event_id=str(data.get("EventID", "") or ""),
        serial=serial,
        title=str(data.get("Title", "") or ""),
        announced_time=_dt(data.get("AnnouncedTime")),
        origin_time=_dt(data.get("OriginTime")),
        hypocenter=str(data.get("Hypocenter", "") or ""),
        magnitude=magnitude,
        depth_km=depth_km,
        max_intensity=normalize_intensity(data.get("MaxIntensity")),
        is_warn=bool(data.get("isWarn")),
        is_final=bool(data.get("isFinal")),
        is_cancel=bool(data.get("isCancel")),
        is_training=bool(data.get("isTraining")),
        is_assumption=bool(data.get("isAssumption")),
        warn_areas=areas,
    )


def fetch_latest_eew(timeout: float = 15) -> Eew | None:
    req = urllib.request.Request(WOLFX_EEW_HTTP_URL,
                                 headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return parse_wolfx_eew(data)


def sample_eew(now: datetime | None = None) -> Eew:
    """ネットなし・テスト用のサンプル（実在の速報ではない）。"""
    now = (now or datetime.now(JST)).replace(second=0, microsecond=0)
    return Eew(
        event_id="sample-eew",
        serial=3,
        title="緊急地震速報（警報）",
        announced_time=now - timedelta(seconds=20),
        origin_time=now - timedelta(seconds=35),
        hypocenter="茨城県沖（サンプル）",
        magnitude="5.2",
        depth_km=50,
        max_intensity="5-",
        is_warn=True,
        warn_areas=[
            WarnArea("茨城県北部", "5弱", "4", "警報", "到達予測"),
            WarnArea("茨城県南部", "4", "4", "警報", "到達予測"),
            WarnArea("千葉県北東部", "4", "3", "警報", ""),
            WarnArea("福島県浜通り", "4", "3", "予報", ""),
        ],
    )
