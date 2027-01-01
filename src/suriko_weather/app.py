"""CLI 本体。

例:
  # 実機なしでサンプル画像と H.264 を出す
  python -m suriko_weather --sample --once --out-dir out
  # 気象庁から取得してファイルへ（パケットダンプ）
  python -m suriko_weather --once --transport file --out-dir out
  # 実機へ常時表示（Pi 上）
  python -m suriko_weather --transport usb

常時表示では天気5ページ（今日の降水確率／気温、明日の降水確率／気温、週間）＋
警報・注意報＋地震情報＋震度分布地図を切り替える。警報・注意報は
気象庁JSONを10分ごとに確認する。地震情報は
P2P地震情報の WebSocket で即時受信し（HTTP履歴＋気象庁JSONの
ポーリングがフォールバック）、新しい地震（既定: 最大震度3以上）が
あれば地震情報と震度分布地図を交互に割り込み表示する。続報
（震度速報→震源→各地の震度）が届くたびに表示も自動で更新する。
緊急地震速報は Wolfx の WebSocket で受信し、最優先で割り込み表示する。
"""
from __future__ import annotations

import argparse
import queue
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from .encoder import encode_image
from .eew import (WOLFX_EEW_WS_URL, fetch_latest_eew, parse_wolfx_eew,
                  sample_eew)
from .jma import (JST, fetch_forecast, fetch_warnings, sample_forecast,
                  sample_warnings)
from .quake import (P2P_WS_URL, fetch_quakes, intensity_rank, merge_quakes,
                    parse_p2p_message, sample_quakes, should_alert)
from .render import (_slot_key, render_eew, render_message, render_pages,
                     render_quake, render_quake_map, render_warnings)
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
    p.add_argument("--city-code", default="1210000",
                   help="警報・注意報の市町村コード（千葉市=1210000）")
    p.add_argument("--city-name", default="千葉市",
                   help="警報・注意報ページの市町村名")
    p.add_argument("--no-warning", action="store_true",
                   help="警報・注意報ページを表示しない")
    p.add_argument("--warning-seconds", type=float, default=600,
                   help="警報・注意報の確認間隔（秒）")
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


def _load_warnings(args):
    """警報・注意報。取得失敗時は None（ページは「取得できません」）。"""
    if args.no_warning:
        return None
    if args.sample:
        return sample_warnings()
    try:
        warnings = fetch_warnings(args.office_code, args.area_code,
                                  args.city_code, args.city_name)
        if warnings.stale:
            print("警報・注意報が古いため表示しません: "
                  f"最新電文 {warnings.report_time:%Y-%m-%d %H:%M}",
                  file=sys.stderr)
        else:
            names = "、".join(i.name for i in warnings.city_items)
            print("警報・注意報: "
                  f"{warnings.report_time:%Y-%m-%d %H:%M}発表 "
                  f"{args.city_name} {names or '発表なし'}",
                  file=sys.stderr)
        return warnings
    except Exception as e:
        print(f"警報・注意報の取得に失敗: {e}", file=sys.stderr)
        return None


def _load_weather_pages(args):
    if args.sample:
        fc = sample_forecast()
    else:
        fc = fetch_forecast(args.office_code, args.area_code,
                            args.temp_point_code)
    warnings = _load_warnings(args)
    pages = render_pages(fc, warnings=warnings,
                         include_warnings=not args.no_warning)
    return fc, pages, warnings


# 天気取得に失敗したときの再試行間隔（秒）。Pi 再起動直後は DNS が
# まだ引けず初回取得が落ちることがあるため、常駐では終了せず
# 短い間隔から再試行し、最大でも 30 秒間隔で回復を待つ。
WEATHER_RETRY_DELAYS = (5.0, 10.0, 20.0, 30.0)


def _weather_retry_delay(attempt: int) -> float:
    """attempt 回目の失敗（0 始まり）後の再試行までの秒数。"""
    return WEATHER_RETRY_DELAYS[min(max(attempt, 0),
                                     len(WEATHER_RETRY_DELAYS) - 1)]


def _load_initial_weather_pages(args):
    """起動時の天気取得。常駐モードでは失敗しても落ちない。

    戻り値は (予報 or None, ページ一覧, 取得済みか, 警報・注意報)。
    取得できなければ待機ページを返し、ループ側が短間隔で再試行する。
    --once では従来どおり例外を上げて失敗を呼び出し側へ伝える。
    """
    try:
        fc, pages, warnings = _load_weather_pages(args)
        return fc, pages, True, warnings
    except Exception as e:
        if args.once:
            raise
        print(f"天気予報の初回取得に失敗（待機表示で再試行します）: {e}",
              file=sys.stderr)
        waiting = render_message("天気予報", "取得中です。ネットワーク接続を待っています")
        return None, [waiting], False, None


def _open_transport(transport, first_frame, retry: bool,
                    sleep=time.sleep) -> None:
    """送信先を開く。常駐モードでは USB 列挙待ち等で落ちず再試行する。"""
    attempt = 0
    while True:
        try:
            transport.open(first_frame)
            return
        except Exception as e:
            if not retry:
                raise
            delay = _weather_retry_delay(attempt)
            attempt += 1
            print(f"モニター接続に失敗（{delay:.0f}秒後に再試行）: {e}",
                  file=sys.stderr)
            try:
                transport.close()
            except Exception:
                pass
            sleep(delay)


def _load_quakes(args):
    """地震一覧。取得失敗時は空リスト（表示は「取得できません」）。"""
    if args.sample:
        return sample_quakes()
    try:
        return fetch_quakes()
    except Exception as e:
        print(f"地震情報の取得に失敗: {e}", file=sys.stderr)
        return []


def _quake_pages(args, quakes, alert=False):
    """地震情報＋震度分布地図の2ページ。"""
    latest = quakes[0] if quakes else None
    return [render_quake(latest, recent=quakes,
                         local_pref_code=args.quake_local_pref_code,
                         alert=alert),
            render_quake_map(latest, alert=alert)]


def _quake_frames(args, quakes, alert=False):
    return [encode_image(p) for p in _quake_pages(args, quakes, alert)]


def run(args) -> int:
    if args.probe_usb:
        print(probe_usb())
        return 0
    out = Path(args.out_dir)
    fc, pages, weather_ready, warnings = _load_initial_weather_pages(args)
    quakes = [] if args.no_quake else _load_quakes(args)
    if not args.no_quake:
        pages = pages + _quake_pages(args, quakes)
    if not args.no_eew and args.sample:
        pages = pages + [render_eew(sample_eew())]
        print("緊急地震速報: サンプルページを追加")
    if fc is not None:
        print(f"予報: {fc.office_name} {fc.report_time:%Y-%m-%d %H:%M}発表 "
              f"千葉県{fc.area_name} / ページ{len(pages)}枚")
    else:
        print(f"予報: 取得待ち / ページ{len(pages)}枚")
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
    _open_transport(transport, frames[0], retry=not args.once)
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
        return _loop(args, transport, frames, quakes,
                     weather_ready=weather_ready, fc=fc,
                     warnings=warnings)
    finally:
        transport.close()


def _loop(args, transport, frames, quakes,
          weather_ready: bool = True, fc=None, warnings=None) -> int:
    """1fps で現在のページを送り続け、切替・予報更新・地震確認を行う。

    frames は天気＋警報・注意報＋地震情報＋震度分布地図の順
    （--no-warning / --no-quake でそれぞれ省略）。
    新しい地震が閾値以上なら、地震情報と震度分布地図（割り込み版）を
    --quake-alert-seconds の間交互に表示してから通常切替へ戻る。
    割り込み中の続報（震源・各地の震度）では表示を更新して少し延長する。
    """
    start = time.monotonic()
    # 時系列パネルは現在時刻の3時間枠から並ぶ。枠が変わったら
    # 再取得を待たず手元の予報で描き直してズラす（日付替わりも含む）。
    rendered_slot = _slot_key(datetime.now(JST))
    # 天気がまだ取れていなければ通常の更新間隔（30分）を待たず、
    # 5秒後から短間隔で再試行する。取得済みでも更新に失敗したら
    # 同じ短間隔リトライへ切り替える（下の更新処理参照）。
    weather_attempt = 0 if weather_ready else 1  # 初回失敗を1回目と数える
    next_weather_at = (start + args.refresh_minutes * 60 if weather_ready
                       else start + _weather_retry_delay(0))
    # 起動直後に地震が取れていなければ、60秒待たず10秒後に再確認する
    last_quake_check = start
    if not quakes and not args.no_quake and not args.sample:
        last_quake_check = start - max(
            0.0, args.quake_seconds - min(10.0, args.quake_seconds))
    # 天気ページの後ろに付く枚数（警報1枚＋地震2枚）。天気の再描画で
    # 後ろを落とさないために使う
    tail_count = ((0 if args.no_warning else 1)
                  + (0 if args.no_quake else 2))

    # 警報・注意報は天気（30分）より短い間隔で確認する。
    # 初回取得に失敗していたら60秒後に再試行する
    next_warning_at = start + (args.warning_seconds
                               if warnings is not None or args.no_warning
                               or args.sample else 60)
    page_index = 0
    next_page_at = start + args.page_seconds
    alert_until = 0.0
    alert_frames: list = []
    alert_index = 0
    next_alert_page_at = 0.0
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
            alert_frames = _quake_frames(args, quakes, alert=True)
            alert_index = 0
            next_alert_page_at = start + args.page_seconds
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
                    frames[-2:] = _quake_frames(args, quakes)
                    latest = quakes[0]
                    if should_alert(seen, latest, min_rank):
                        alert_frames = _quake_frames(args, quakes,
                                                     alert=True)
                        alert_index = 0
                        next_alert_page_at = now + args.page_seconds
                        alert_until = now + args.quake_alert_seconds
                        print(f"新しい地震: {latest.hypocenter} "
                              f"最大震度{latest.max_intensity}")
                    elif now < alert_until and alert_frames:
                        # 割り込み中の続報: 震度速報→震源→各地の震度と
                        # 情報が増えるたびに表示を差し替え、少し延長する
                        alert_frames = _quake_frames(args, quakes,
                                                     alert=True)
                        alert_until = max(
                            alert_until,
                            now + min(args.page_seconds * 2,
                                      args.quake_alert_seconds))
                        print(f"地震情報の続報: {latest.title} "
                              f"{latest.hypocenter} "
                              f"最大震度{latest.max_intensity}")
                    for q in quakes:
                        rank = intensity_rank(q.max_intensity)
                        if rank > seen.get(q.event_id, 0):
                            seen[q.event_id] = rank
            if now >= next_weather_at:
                try:
                    fc, pages, warnings = _load_weather_pages(args)
                    weather = [encode_image(p) for p in pages]
                    frames = weather + ([] if args.no_quake else frames[-2:])
                    next_warning_at = now + args.warning_seconds
                    page_index = 0
                    rendered_slot = _slot_key(datetime.now(JST))
                    weather_ready = True
                    weather_attempt = 0
                    next_weather_at = now + args.refresh_minutes * 60
                    print("予報を更新しました")
                except Exception as e:
                    # 取得失敗時は前の表示を続け、通常間隔を待たず
                    # 5→10→20→30秒間隔で再試行する
                    delay = _weather_retry_delay(weather_attempt)
                    weather_attempt += 1
                    next_weather_at = now + delay
                    print(f"予報更新に失敗（表示継続、{delay:.0f}秒後に"
                          f"再試行）: {e}", file=sys.stderr)
            current_slot = _slot_key(datetime.now(JST))
            if fc is not None and current_slot != rendered_slot:
                # 3時間枠が変わった: 時系列をズラして描き直す。
                # 再取得が失敗していても手元の予報で進める。
                try:
                    weather = [encode_image(p) for p in render_pages(
                        fc, warnings=warnings,
                        include_warnings=not args.no_warning)]
                    frames = weather + ([] if args.no_quake
                                        else frames[-2:])
                    page_index %= len(frames)
                    rendered_slot = current_slot
                    print("時系列を更新しました")
                except Exception as e:
                    rendered_slot = current_slot
                    print(f"時系列の再描画に失敗（表示継続）: {e}",
                          file=sys.stderr)
            if weather_ready and not args.no_warning and not args.sample \
                    and now >= next_warning_at:
                fresh_warnings = _load_warnings(args)
                if fresh_warnings is not None:
                    warnings = fresh_warnings
                    index = len(frames) - tail_count
                    frames[index] = encode_image(render_warnings(warnings))
                    next_warning_at = now + args.warning_seconds
                    print("警報・注意報を更新しました")
                else:
                    next_warning_at = now + 60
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
                        frames[-2:] = _quake_frames(args, quakes)
                        if now < alert_until and alert_frames:
                            alert_frames = _quake_frames(args, quakes,
                                                         alert=True)
                    latest = quakes[0]
                    if should_alert(seen, latest, min_rank):
                        alert_frames = _quake_frames(args, quakes,
                                                     alert=True)
                        alert_index = 0
                        next_alert_page_at = now + args.page_seconds
                        alert_until = now + args.quake_alert_seconds
                        print(f"新しい地震: {latest.hypocenter} "
                              f"最大震度{latest.max_intensity}")
                    for q in quakes:
                        rank = intensity_rank(q.max_intensity)
                        if rank > seen.get(q.event_id, 0):
                            seen[q.event_id] = rank
            if now < eew_until and eew_frame is not None:
                frame = eew_frame
            elif now < alert_until and alert_frames:
                if now >= next_alert_page_at:
                    alert_index = (alert_index + 1) % len(alert_frames)
                    next_alert_page_at = now + args.page_seconds
                frame = alert_frames[alert_index]
            else:
                if now >= next_page_at:
                    page_index = (page_index + 1) % len(frames)
                    next_page_at = now + args.page_seconds
                frame = frames[page_index]
            pts_ns = int((now - start) * 1_000_000_000)
            try:
                transport.send_frame(frame, pts_ns)
            except Exception as e:
                # USB再列挙等で送信が尽きても常駐を終了させない。
                # 少し待って握手からやり直し、次の周回で送り直す
                # （watchdog の5分待ちにしない）。
                print(f"フレーム送信に失敗（再接続します）: {e}",
                      file=sys.stderr)
                time.sleep(5.0)
                try:
                    transport.close()
                except Exception:
                    pass
                try:
                    transport.open(frame)
                except Exception as e2:
                    print(f"モニター再接続に失敗（次周回で再試行）: {e2}",
                          file=sys.stderr)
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
