"""CLI 本体。

例:
  # 実機なしでサンプル画像と H.264 を出す
  python -m suriko_weather --sample --once --out-dir out
  # 気象庁から取得してファイルへ（パケットダンプ）
  python -m suriko_weather --once --transport file --out-dir out
  # 実機へ常時表示（Pi 上）
  python -m suriko_weather --transport usb
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from .encoder import encode_image
from .jma import fetch_forecast, sample_forecast
from .render import render_pages
from .transport import FileTransport, UsbTransport, probe_usb


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="suriko-weather",
        description="3COINSスマホ用サブモニターをお天気モニターにする")
    p.add_argument("--transport", choices=["usb", "file"], default="file",
                   help="送信先（既定 file。実機へ送るときは usb）")
    p.add_argument("--out-dir", default="out", help="PNG/H.264/ダンプの出力先")
    p.add_argument("--sample", action="store_true",
                   help="気象庁へ行かずサンプル予報で描く")
    p.add_argument("--once", action="store_true",
                   help="各ページを1回ずつ送って終了する")
    p.add_argument("--probe-usb", action="store_true",
                   help="USBデバイスの有無とディスクリプタ概要を表示して終了")
    p.add_argument("--office-code", default="120000", help="気象庁の県コード（千葉=120000）")
    p.add_argument("--area-code", default="120010", help="地域コード（千葉県北西部=120010）")
    p.add_argument("--temp-point-code", default="45212", help="気温地点コード（千葉=45212）")
    p.add_argument("--page-seconds", type=float, default=9,
                   help="ページ切替間隔（秒）")
    p.add_argument("--refresh-minutes", type=float, default=30,
                   help="予報の再取得間隔（分）")
    p.add_argument("--fps", type=int, default=1, help="フレーム送信間隔の逆数")
    return p


def _load_pages(args):
    if args.sample:
        fc = sample_forecast()
    else:
        fc = fetch_forecast(args.office_code, args.area_code, args.temp_point_code)
    return fc, render_pages(fc)


def run(args) -> int:
    if args.probe_usb:
        print(probe_usb())
        return 0
    out = Path(args.out_dir)
    fc, pages = _load_pages(args)
    print(f"予報: {fc.office_name} {fc.report_time:%Y-%m-%d %H:%M}発表 "
          f"千葉県{fc.area_name} / ページ{len(pages)}枚")
    frames = []
    for i, page in enumerate(pages):
        out.mkdir(parents=True, exist_ok=True)
        png = out / f"page{i}.png"
        page.save(png)
        frame = encode_image(page)
        (out / f"page{i}.h264").write_bytes(frame.annexb)
        frames.append(frame)
        print(f"  {png} ({page.width}x{page.height}) / "
              f"page{i}.h264 ({len(frame.annexb)} bytes)")

    transport = (UsbTransport(fps=args.fps) if args.transport == "usb"
                 else FileTransport(out / "packets.bin", fps=args.fps))
    transport.open(frames[0])
    try:
        if args.once:
            for i, frame in enumerate(frames):
                transport.send_frame(frame, i * 1_000_000_000)
            print(f"送信完了（{args.transport}）")
            return 0
        return _loop(args, transport, frames)
    finally:
        transport.close()


def _loop(args, transport, frames) -> int:
    """1fps で現在のページを送り続け、ページ切替と予報更新を行う。"""
    start = time.monotonic()
    last_refresh = start
    page_index = 0
    next_page_at = start + args.page_seconds
    print("常時表示中（Ctrl-C で終了）")
    try:
        while True:
            now = time.monotonic()
            if now - last_refresh >= args.refresh_minutes * 60:
                last_refresh = now
                try:
                    _, pages = _load_pages(args)
                    frames = [encode_image(p) for p in pages]
                    page_index = 0
                    print("予報を更新しました")
                except Exception as e:  # 取得失敗時は前の予報を表示し続ける
                    print(f"予報更新に失敗（表示継続）: {e}", file=sys.stderr)
            if now >= next_page_at:
                page_index = (page_index + 1) % len(frames)
                next_page_at = now + args.page_seconds
            pts_ns = int((now - start) * 1_000_000_000)
            transport.send_frame(frames[page_index], pts_ns)
            time.sleep(1.0 / max(args.fps, 1))
    except KeyboardInterrupt:
        print("終了します")
        return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except Exception as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
