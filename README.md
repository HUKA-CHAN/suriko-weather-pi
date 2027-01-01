# suriko-weather-pi

3COINS「スマホ用サブモニター」（240×296、USB-C、税込3,850円）を、
Raspberry Pi からお天気モニターとして使うための Python プロジェクトです。

Touch Lab の記事「3COINSの『スマホ用サブモニター』をお天気モニターに
してみた」（https://touchlab.jp/2026/12/3coins-sub-monitor-weather/）の
仕組み（気象庁JSONを取得 → 240×296画面を描く → H.264化 → モニターへ
1fps送信）を、ESP32 ではなく Raspberry Pi 向けに作ったものです。

表示内容（約9秒ごとに切替）:

1. 千葉県北西部・今日の天気（予報文そのまま、千葉の最高/最低気温、
   3時間ごとの天気、降水確率）。時系列は現在時刻の3時間枠から
   24時間分を並べ（翌日にまたがる枠は「翌」付き）、過ぎた時間が
   空白にならないよう時間の経過とともにズレていきます。
   降水確率も現在の6時間枠から時刻付きで並びます
2. 今日の気温の推移（上と同じ窓の3時間ごとの気温グラフ）
3. 千葉県北西部・明日の天気（今日と同じ構成。時系列は明日の
   0〜21時）
4. 明日の気温の推移（3時間ごとの気温グラフ）
5. 千葉県の週間天気（天気・降水確率・気温）
6. 警報・注意報（千葉市に発表中のものを深刻度順に、気象庁の見出し文
   つき。発表が無ければ「発表中の警報・注意報はありません」と緑で表示。
   県内の他区域だけに出ているものは補足行で示す。右下にモカちゃんの絵）
7. 最新の地震情報（見出しは発表の段階＝震度速報／震源に関する情報／
   震源・震度情報。発生時刻・震源地・マグニチュード・最大震度・深さ、
   千葉県の震度、各地の最大震度を都道府県単位で表示）
8. 震度分布図（Touch Lab 第7回の写真に寄せた表示。震源周辺を拡大した
   地図＝青い海・グレーの陸地に、地域ごとの震度を色付き四角バッジ
   （1=白、2=水色、3=青、4=白地、5弱=黄色、5強=オレンジ）で表示し、
   震源は赤い×印。下部に最大震度バッジ＋震源地名・M・深さ・発生日時）

深夜（17時発表の翌0〜5時）は明日の降水確率が短期予報に入らない
ため、その間は週間予報の値で補います。

予報は30分ごとに、警報・注意報は10分ごとに気象庁から再取得します
（警報・注意報JSON: https://www.jma.go.jp/bosai/warning/data/r8/120000.json 、
千葉市=1210000。電文ごとの配列を統合し、解除と
「発表警報・注意報はなし」は除きます。旧
warning/data/warning/ は2026年5月28日で更新が止まったため
使いません。最新電文が48時間より古い場合は、古い警報を
発表中として出さず「取得できません／古い情報」と表示します）。
時系列の窓は3時間枠が
変わるたびに手元の予報で描き直すので、再取得に失敗していても
ズレていきます。発表から24時間を過ぎた予報は
表示せず「新しい予報を取得できません」と出します。

地震情報は Touch Lab 第7回と同じ経路で受け取ります。観測された
震度・震源は **P2P地震情報**（WebSocket `wss://api.p2pquake.net/v2/ws`
の code=551 を即時受信。初期表示とフォールバックに HTTP履歴
`https://api.p2pquake.net/v2/history?codes=551`、さらに失敗時は
気象庁ホームページの地震一覧JSONを使います）。新しい地震
（既定: 最大震度3以上）があれば地震情報と震度分布地図を60秒間
交互に割り込み表示します（見出しが赤い「新しい地震」になります）。
割り込み中に続報（震度速報→震源→各地の震度）が届けば表示を
差し替えて少し延長します。同じ地震でも後続発表で震度が上がれば
再び割り込みます。起動時点で古い地震では割り込みません。

**緊急地震速報**は **Wolfx**（WebSocket `wss://ws-api.wolfx.jp/jma_eew`）
から受信し、最優先で割り込み表示します（赤い画面に震源・最大予測
震度・警報/予報対象地域。続報ごとに表示を更新して延長し、最終報・
取消は短く表示して戻ります。訓練電文は表示しません）。

注意: P2P地震情報・Wolfx とも気象庁発表を中継する非公式サービスで、
遅延・欠落・誤りの可能性があります。**公式の警報・避難情報の代わりには
なりません**。緊急時の判断は気象庁・自治体・NHK等の公式発表で行って
ください。震度分布図の海岸線は Natural Earth 1:10m land
（public domain）を日本周辺だけ切り出して簡略化したもので、震度
バッジは地域名から近似した位置に置いており、観測点そのものの
位置ではありません。
地域単位の震度が無い発表では都道府県単位で表示します。

### P2P地震情報・Wolfx の利用条件（2026-12-28確認）

- P2P地震情報: 商用・非商用とも無償
  （https://www.p2pquake.net/develop/json_api_v2/ ）。
  レート制限は HTTP履歴 60回/分、WebSocket 2接続（いずれもIPごと）。
  本プロジェクトは WebSocket 1接続＋60秒ごとの履歴確認のみで、
  同一電文は id で重複を除きます。
- Wolfx: 商用・非商用とも無料（https://wolfx.jp/legal/terms ）。
  データを他者へ提供する場合は出典として Wolfx Project の明記が
  必要で、本プロジェクトは画面フッターに「出典:気象庁（Wolfx経由）」
  と表示します。気象庁発表については Wolfx は配信経路であり、
  発表元と区別します。自分・家庭内向けの表示は個別許可不要ですが、
  中央受信したデータを元に他者へ継続的に速報を配信する独立サービスや、
  代替となる公開API・ミラーを作る場合は事前許可が必要です。
  接続は使い回し、短時間の再接続を繰り返さないでください
  （https://wolfx.jp/docs/websocket ）。

## ⚠ 買う前に読んでください（重要）

- **2026-12-30に実機確認済みです。** Raspberry Pi 4B から天気5ページと
  地震情報を表示し、日本語表示も正常でした。そのまま常駐化
  （crontab の @reboot＋5分watchdog）して運用しています。
  P2P地震情報・Wolfx への接続も確認済みです。
- 実機確認時の教訓: USBケーブル／変換アダプタが悪いと、送信していない
  状態でもUSB切断・再列挙を繰り返します。映らないときはプログラムの前に
  ケーブルと変換アダプタを替えてみてください。H.264 は Baseline /
  Level 3.0 / CRF 32 に落とすと安定しました。
- モニターの公式対応は iPhone 15〜17 のみで、Android・PC・Raspberry Pi
  は対象外です。本来の用途以外の使用はメーカー保証・サポートの対象外に
  なる可能性があります。
- USB 上では Apple の Lightning Digital AV Adapter と同じ ID
  `05ac:12ad`（製品名 `Elfcast`）を名乗ります。通信形式は
  [quicktime_video_hack](https://github.com/danielpaulus/quicktime_video_hack)
  が公開している USB 画面転送形式と同じで、手順は
  [elf-monitor](https://github.com/msonrm/elf-monitor)（Android Chrome /
  Chromebook で動作報告あり）の README に公開されています。本プロジェクトの
  USB 送信部はその仕様説明に基づいて実装し、Linux / Raspberry Pi 4B
  での動作を2026-12-30に確認しました。
- Touch Lab の Mac 版・ESP32 版プログラムは配布されていません。
- 電源はモニター側に無く、USB 接続先から給電されます（定格 DC 5V/1A）。
  Raspberry Pi の USB ポートの給電能力と、データ通信対応ケーブル
  （付属ケーブル推奨）が必要です。充電専用ケーブルでは認識しません。

## 実機を入手したら最初にやること（USBディスクリプタ確認）

2026-12-30の実機では想定どおりでした（`05ac:12ad` Elfcast、
interface class ff / subclass 2a / protocol ff、bulk IN 0x81・
OUT 0x01）。

Pi にモニターをつないで電源を入れ、次を確認してください。

```bash
lsusb
# 05ac:12ad Apple, Inc. Lightning Digital AV Adapter のような行が出るか
lsusb -v -d 05ac:12ad
# インターフェースが1つで class ff / subclass 2a / protocol ff、
# bulk IN 0x81・bulk OUT 0x01（各512バイト）になっているか
```

想定と違う場合（ID・インターフェース・エンドポイントが異なる）は、
`src/suriko_weather/transport.py` の `VID` / `PID` やエンドポイント
探索まわりの修正が必要です。あわせて本プロジェクトの確認用コマンドでも
概要が見られます。

```bash
suriko-weather --probe-usb
```

権限エラーで開けない場合は、同梱の udev ルールを入れてください。

```bash
sudo cp udev/99-suriko-monitor.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules && sudo udevadm trigger
# ケーブルを抜き差ししてから再試行
```

## セットアップ（Raspberry Pi）

```bash
sudo apt update
sudo apt install -y ffmpeg fonts-noto-cjk libusb-1.0-0 python3-venv

git clone <このリポジトリ> suriko-weather-pi
cd suriko-weather-pi
python3 -m venv .venv
.venv/bin/pip install -e '.[usb]'
```

## 使い方

実機なしで描画と H.264 化だけ確認する（サンプル予報）:

```bash
.venv/bin/suriko-weather --sample --once --out-dir out
# out/page0.png 〜 page8.png（page5が警報・注意報、page6が地震情報、
# page7が震度分布地図、page8が緊急地震速報サンプル）、
# page*.h264、packets.bin ができる
```

気象庁から実際に取得して確認する:

```bash
.venv/bin/suriko-weather --once --out-dir out
```

実機へ1回だけ送る／常時表示する:

```bash
.venv/bin/suriko-weather --transport usb --once
.venv/bin/suriko-weather --transport usb
```

主なオプション: `--page-seconds`（ページ切替間隔、既定9秒）、
`--refresh-minutes`（予報再取得間隔、既定30分）、
`--office-code` / `--area-code` / `--temp-point-code`（地域変更。
既定は千葉県・北西部・千葉）、
`--quake-seconds`（地震確認間隔、既定60秒）、
`--quake-alert-min-intensity`（割り込み下限、既定3。`5-` 等も可）、
`--quake-alert-seconds`（割り込み表示時間、既定60秒）、
`--quake-local-pref-code`（地元都道府県、既定12=千葉県）、
`--city-code` / `--city-name`（警報・注意報の市町村、既定1210000=千葉市）、
`--warning-seconds`（警報・注意報の確認間隔、既定600秒）、
`--no-warning`（警報・注意報ページなし）、
`--no-quake`（地震ページなし）、
`--eew-seconds`（緊急地震速報の割り込み表示時間、既定60秒）、
`--no-eew`（緊急地震速報を受信・表示しない）、
`--no-realtime`（WebSocket購読をせずポーリングのみ）。

常駐させる場合は、同梱の `start.sh`（二重起動防止付き）を crontab に
登録する方法（実機で運用中）と、systemd ユニット
（`systemd/suriko-weather.service`。ユーザー名とパスは環境に合わせて変更）
のどちらでも使えます。

```bash
crontab -e
# @reboot sh /home/<user>/suriko-weather-pi/start.sh
# */5 * * * * sh /home/<user>/suriko-weather-pi/start.sh
```

再起動直後で DNS がまだ引けない等、起動時に天気予報が取れなくても
常駐は終了せず、待機画面を表示しながら 5→10→20→30 秒間隔で
再試行します（モニター接続・フレーム送信の失敗時も同様に再接続）。
watchdog は保険として残しておくと安心です。

## 仕組み

```
気象庁JSON ──> jma.py（予報の取得・解析30分ごと、警報・注意報10分ごと）
P2P地震情報 ─> quake.py（震度・震源。WebSocket即時受信＋HTTP履歴、
               │          失敗時は気象庁JSONへフォールバック）
Wolfx ───────> eew.py（緊急地震速報。WebSocket受信、最優先で割り込み）
               wsclient.py（標準ライブラリのみのWebSocketクライアント、
               │          再接続は5〜60秒バックオフ）
               └─> render.py（Pillow で 240×296 を天気5＋警報・注意報＋地震情報＋震度分布地図＋速報描画）
                   └─> encoder.py（ffmpeg / libx264 でキーフレーム化、avcC組み立て）
                       └─> transport.py（FileTransport=ダンプ / UsbTransport=PyUSB）
                           └─> protocol.py（ping→cwpa→cvrp→sprp→clok/time→tbas/tjmp/srat→feed）
```

- 映像は 240×296 の H.264 キーフレームを 1fps で送ります。
- 気象庁の予報は「そのまま転載」として、予報文・地域名・発表時刻・
  出典を画面に表示しています。独自予報に当たる加工はしていません。
  データ形式・URL は予告なく変わる可能性があります。

## テスト

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

気象庁JSON（予報・警報・注意報・地震）・P2P地震情報・Wolfx緊急地震速報の解析、
割り込み判定、描画サイズ、WebSocketフレーム、パケット組み立て、
ffmpeg による H.264 化とファイル送信ダンプを確認します（実機は不要）。

## 参考

- Touch Lab: https://touchlab.jp/2026/12/3coins-sub-monitor-weather/
- Touch Lab 第7回（地震情報モニター）: https://touchlab.jp/2026/12/3coins-sub-monitor-earthquake/
- P2P地震情報 JSON API v2 仕様: https://www.p2pquake.net/develop/json_api_v2/
- Wolfx Open API: https://wolfx.jp/docs/open-api
- Wolfx WebSocket API: https://wolfx.jp/docs/websocket
- Wolfx 利用規約: https://wolfx.jp/legal/terms
- 気象庁 地震情報: https://www.jma.go.jp/bosai/map.html#elem=int&contents=earthquake_map
- elf-monitor: https://github.com/msonrm/elf-monitor
- quicktime_video_hack: https://github.com/danielpaulus/quicktime_video_hack
- 気象庁 天気予報: https://www.jma.go.jp/bosai/forecast/

## ライセンス

MIT
