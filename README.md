# suriko-weather-pi

3COINS「スマホ用サブモニター」（240×296、USB-C、税込3,850円）を、
Raspberry Pi からお天気モニターとして使うための Python プロジェクトです。

Touch Lab の記事「3COINSの『スマホ用サブモニター』をお天気モニターに
してみた」（https://touchlab.jp/2026/12/3coins-sub-monitor-weather/）の
仕組み（気象庁JSONを取得 → 240×296画面を描く → H.264化 → モニターへ
1fps送信）を、ESP32 ではなく Raspberry Pi 向けに作ったものです。

表示内容（約9秒ごとに切替）:

1. 千葉県北西部・今日の天気（予報文そのまま、千葉の最高/最低気温、降水確率）
2. 千葉県北西部・明日の天気（予報文、風、降水確率）
3. 千葉県の週間天気（天気・降水確率・気温）

予報は30分ごとに気象庁から再取得します。発表から24時間を過ぎた予報は
表示せず「新しい予報を取得できません」と出します。

## ⚠ 買う前に読んでください（重要）

- **実機未確認です。** このプロジェクトはモニター実物を入手する前に
  作成したもので、Raspberry Pi から実際に映ることはまだ確認できて
  いません。買っても映らない可能性があります。
- モニターの公式対応は iPhone 15〜17 のみで、Android・PC・Raspberry Pi
  は対象外です。本来の用途以外の使用はメーカー保証・サポートの対象外に
  なる可能性があります。
- USB 上では Apple の Lightning Digital AV Adapter と同じ ID
  `05ac:12ad`（製品名 `Elfcast`）を名乗ります。通信形式は
  [quicktime_video_hack](https://github.com/danielpaulus/quicktime_video_hack)
  が公開している USB 画面転送形式と同じで、手順は
  [elf-monitor](https://github.com/msonrm/elf-monitor)（Android Chrome /
  Chromebook で動作報告あり）の README に公開されています。本プロジェクトの
  USB 送信部はその仕様説明に基づいて実装しましたが、Linux / Raspberry Pi
  での動作報告はまだ確認できていません。
- Touch Lab の Mac 版・ESP32 版プログラムは配布されていません。
- 電源はモニター側に無く、USB 接続先から給電されます（定格 DC 5V/1A）。
  Raspberry Pi の USB ポートの給電能力と、データ通信対応ケーブル
  （付属ケーブル推奨）が必要です。充電専用ケーブルでは認識しません。

## 実機を入手したら最初にやること（USBディスクリプタ確認）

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
# out/page0.png 〜 page2.png、page*.h264、packets.bin ができる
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
既定は千葉県・北西部・千葉）。

常駐させる場合は同梱の systemd ユニットを調整して使ってください
（`systemd/suriko-weather.service`。ユーザー名とパスは環境に合わせて変更）。

## 仕組み

```
気象庁JSON ──> jma.py（取得・解析、30分ごと）
           └─> render.py（Pillow で 240×296 を3ページ描画）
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

気象庁JSONの解析、描画サイズ、パケット組み立て、ffmpeg による
H.264 化とファイル送信ダンプを確認します（実機は不要）。

## 参考

- Touch Lab: https://touchlab.jp/2026/12/3coins-sub-monitor-weather/
- elf-monitor: https://github.com/msonrm/elf-monitor
- quicktime_video_hack: https://github.com/danielpaulus/quicktime_video_hack
- 気象庁 天気予報: https://www.jma.go.jp/bosai/forecast/

## ライセンス

MIT
