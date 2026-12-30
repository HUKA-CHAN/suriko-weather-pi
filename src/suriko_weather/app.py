"""CLI 本体。

例:
  # 実機なしでサンプル画像と H.264 を出す
  python -m suriko_weather --sample --once --out-dir out
  # 気象庁から取得してファイルへ（パケットダンプ）
  python -m suriko_weather --once --transport file --out-dir out
  # 実機へ常時表示（Pi 上）
  python -m suriko_weather --transport usb

常時表示では天気3ページ＋地震ページを切り替える。地震情報は
P2P地震情報の WebSocket で即時受信し（HTTP履歴＋気象庁JSONの
ポーリングがフォールバック）、新しい地震（既定: 最大震度3以上）が
あれば地震ページを割り込み表示する。緊急地震速報は Wolfx の
WebSocket で受信し、最優先で割り込み表示する。
"""
from __future__ import annotations

import argparse
import queue
import sys
import threading
import time
from pathlib import Path

from .encoder import encode_image
from .eew import (WOLFX_EEW_WS_URL, fetch_latest_eew, parse_wolfx_eew,
                  sample_eew)
from .jma import fetch_forecast, sample_forecast
from .quake import (P2P_WS_URL, fetch_quakes, intensity_rank, merge_quakes,
                    parse_p2p_message, sample_quakes, should_alert)
from .render import render_eew, render_pages, render_quake
from .transport import FileTransport, UsbTransport, probe_usb
from .wsclient import run_websocket


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="suriko-weather",
        description="3COINSスマホ用サブモニターをお天気・地震モニターにする")
    p.add_argument("--transport", choices=["usb", "file"], default="file",
                   help="送信先（既定 file。実機へ送るときは usb）")
    p.add_argument("--out-dir", default="out", help="PNG/H.264/ダンプの出力先")
    p.add_argument("--sample", action="store_true",
                   help="気象庁へ行かずサンプル予報・地震で描く")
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
    p.add_argument("--no-quake", action="store_true",
                   help="地震ページを表示しない")
    p.add_argument("--quake-seconds", type=float, default=60,
                   help="地震情報の確認間隔（秒）")
    p.add_argument("--quake-alert-min-intensity", default="3",
                   help="割り込み表示する最大震度の下限（例 3, 4, 5-）")
    p.add_argument("--quake-alert-seconds", type=float, default=60,
                   help="新しい地震の割り込み表示時間（秒）")
    p.add_argument("--quake-local-pref-code", default="12",
                   help="地元として表示する都道府県コード（千葉=12）")
    p.add_argument("--no-eew", action="store_true",
                   help="緊急地震速報（Wolfx）を受信・表示しない")
    p.add_argument("--eew-seconds", type=float, default=60,
                   help="緊急地震速報の割り込み表示時間（秒、続報で延長）")
    p.add_argument("--no-realtime", action="store_true",
                   help="WebSocket購読をせずポーリングのみにする")
    return p


def _load_weather_pages(args):
    if args.sample:
        fc = sample_forecast()
    else:
        fc = fetch_forecast(args.office_code, args.area_code,
                            args.temp_point_code)
    return fc, render_pages(fc)


def _load_quakes(args):
    """地震一覧。取得失敗時は空リスト（表示は「取得できません」）。"""
    if args.sample:
        return sample_quakes()
    try:
        return fetch_quakes()
    except Exception as e:
        print(f"地震情報の取得に失敗: {e}", file=sys.stderr)
        return []


def _quake_frame(args, quakes, alert=False):
    page = render_quake(quakes[0] if quakes else None, recent=quakes,
                        local_pref_code=args.quake_local_pref_code,
                        alert=alert)
    return encode_image(page)


def run(args) -> int:
    if args.probe_usb:
        print(probe_usb())
        return 0
    out = Path(args.out_dir)
    fc, pages = _load_weather_pages(args)
    quakes = [] if args.no_quake else _load_quakes(args)
    if not args.no_quake:
        pages = pages + [render_quake(
            quakes[0] if quakes else None, recent=quakes,
            local_pref_code=args.quake_local_pref_code)]
    if not args.no_eew and args.sample:
        pages = pages + [render_eew(sample_eew())]
        print("緊急地震速報: サンプルページを追加")
    print(f"予報: {fc.office_name} {fc.report_time:%Y-%m-%d %H:%M}発表 "
          f"千葉県{fc.area_name} / ページ{len(pages)}枚")
    if quakes:
        q = quakes[0]
        print(f"地震: {q.origin_time:%Y-%m-%d %H:%M} {q.hypocenter} "
              f"M{q.magnitude} 最大震度{q.max_intensity}（{q.source}）")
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
                # PTS (1秒刻み) に合わせて実時間でも間隔を空ける。
                # 一気に送ると実機側のキューが溢れて落ちることがある。
                if i + 1 < len(frames):
                    time.sleep(1.0)
            print(f"送信完了（{args.transport}）")
            return 0
        return _loop(args, transport, frames, quakes)
    finally:
        transport.close()


def _loop(args, transport, frames, quakes) -> int:
    """1fps で現在のページを送り続け、切替・予報更新・地震確認を行う。

    frames の末尾が地震ページ（--no-quake 時は天気のみ）。
    新しい地震が閾値以上なら、地震ページ（割り込み版）を
    --quake-alert-seconds の間だけ表示し続けてから通常切替へ戻る。
    """
    start = time.monotonic()
    last_refresh = start
    last_quake_check = start
    page_index = 0
    next_page_at = start + args.page_seconds
    alert_until = 0.0
    alert_frame = None
    eew_until = 0.0
    eew_frame = None
    eew_key: tuple[str, int] | None = None
    min_rank = intensity_rank(args.quake_alert_min_intensity)
    # リアルタイム購読（P2P地震情報 / Wolfx EEW）。受信はキュー経由で
    # メインループへ渡し、描画・送信はメインスレッドだけが行う。
    events: queue.Queue = queue.Queue()
    stop = threading.Event()
    if not args.sample and not args.no_realtime:
        if not args.no_quake:
            seen_p2p_ids: set[str] = set()

            def on_p2p(data):
                mid = str(data.get("id", "") or "")
                if mid and mid in seen_p2p_ids:
                    return
                seen_p2p_ids.add(mid)
                quake = parse_p2p_message(data)
                if quake is not None:
                    events.put(("quake", quake))

            threading.Thread(
                target=run_websocket,
                args=(P2P_WS_URL, on_p2p, stop, "P2P地震情報"),
                daemon=True).start()
        if not args.no_eew:
            def on_wolfx(data):
                eew = parse_wolfx_eew(data)
                if eew is not None:
                    events.put(("eew", eew))

            threading.Thread(
                target=run_websocket,
                args=(WOLFX_EEW_WS_URL, on_wolfx, stop, "Wolfx"),
                kwargs={"on_connect": lambda c: c.send_text("query_jmaeew")},
                daemon=True).start()
            # 起動時点で発表直後の速報があれば表示する
            try:
                latest_eew = fetch_latest_eew()
                if (latest_eew is not None and latest_eew.is_active
                        and latest_eew.is_recent()):
                    events.put(("eew", latest_eew))
            except Exception as e:
                print(f"緊急地震速報の初期取得に失敗: {e}", file=sys.stderr)
    # 起動時点の地震は既知として扱う（古い地震で割り込まない）。
    # ただし発生直後（10分以内）なら一度だけ割り込む。
    seen: dict[str, int] = {}
    if quakes and not args.no_quake:
        for q in quakes:
            seen[q.event_id] = intensity_rank(q.max_intensity)
        latest = quakes[0]
        seen[latest.event_id] = 0
        if should_alert(seen, latest, min_rank, max_age_minutes=10):
            alert_frame = _quake_frame(args, quakes, alert=True)
            alert_until = start + args.quake_alert_seconds
            print(f"新しい地震: {latest.hypocenter} "
                  f"最大震度{latest.max_intensity}")
        seen[latest.event_id] = intensity_rank(latest.max_intensity)
    print("常時表示中（Ctrl-C で終了）")
    try:
        while True:
            now = time.monotonic()
            # リアルタイム受信（EEW最優先、次に地震情報）
            while True:
                try:
                    kind, payload = events.get_nowait()
                except queue.Empty:
                    break
                if kind == "eew":
                    eew = payload
                    if eew.is_training:
                        continue
                    key = (eew.event_id, eew.serial)
                    if key == eew_key and not eew.is_cancel:
                        continue
                    # 古い最終報（接続直後のキャッシュ等）では割り込まない
                    if not eew.is_recent(max_age_minutes=10):
                        continue
                    eew_key = key
                    eew_frame = encode_image(render_eew(eew))
                    eew_until = now + (min(args.eew_seconds, 15)
                                       if eew.is_cancel or eew.is_final
                                       else args.eew_seconds)
                    print(f"緊急地震速報: {eew.title} 第{eew.serial}報 "
                          f"{eew.hypocenter} 最大予測震度{eew.max_intensity}")
                elif kind == "quake" and not args.no_quake:
                    quakes = merge_quakes(quakes, payload)
                    frames[-1] = _quake_frame(args, quakes)
                    latest = quakes[0]
                    if should_alert(seen, latest, min_rank):
                        alert_frame = _quake_frame(args, quakes, alert=True)
                        alert_until = now + args.quake_alert_seconds
                        print(f"新しい地震: {latest.hypocenter} "
                              f"最大震度{latest.max_intensity}")
                    for q in quakes:
                        rank = intensity_rank(q.max_intensity)
                        if rank > seen.get(q.event_id, 0):
                            seen[q.event_id] = rank
            if now - last_refresh >= args.refresh_minutes * 60:
                last_refresh = now
                try:
                    _, pages = _load_weather_pages(args)
                    weather = [encode_image(p) for p in pages]
                    frames = weather + ([] if args.no_quake else [frames[-1]])
                    page_index = 0
                    print("予報を更新しました")
                except Exception as e:  # 取得失敗時は前の予報を表示し続ける
                    print(f"予報更新に失敗（表示継続）: {e}", file=sys.stderr)
            if (not args.no_quake
                    and now - last_quake_check >= args.quake_seconds):
                last_quake_check = now
                fresh = _load_quakes(args)
                if fresh:
                    changed = (not quakes
                               or fresh[0].event_id != quakes[0].event_id
                               or fresh[0].report_time != quakes[0].report_time)
                    quakes = fresh
                    if changed:
                        frames[-1] = _quake_frame(args, quakes)
                    latest = quakes[0]
                    if should_alert(seen, latest, min_rank):
                        alert_frame = _quake_frame(args, quakes, alert=True)
                        alert_until = now + args.quake_alert_seconds
                        print(f"新しい地震: {latest.hypocenter} "
                              f"最大震度{latest.max_intensity}")
                    for q in quakes:
                        rank = intensity_rank(q.max_intensity)
                        if rank > seen.get(q.event_id, 0):
                            seen[q.event_id] = rank
            if now < eew_until and eew_frame is not None:
                frame = eew_frame
            elif now < alert_until and alert_frame is not None:
                frame = alert_frame
            else:
                if now >= next_page_at:
                    page_index = (page_index + 1) % len(frames)
                    next_page_at = now + args.page_seconds
                frame = frames[page_index]
            pts_ns = int((now - start) * 1_000_000_000)
            transport.send_frame(frame, pts_ns)
            time.sleep(1.0 / max(args.fps, 1))
    except KeyboardInterrupt:
        print("終了します")
        return 0
    finally:
        stop.set()


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except Exception as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
