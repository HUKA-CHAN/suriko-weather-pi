"""送信部の抽象化。

- FileTransport: パケット列をファイルに書く（実機なしの確認用）
- UsbTransport: PyUSB で実機へ送る（2026-12-30実機確認済み）
"""
from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path

from . import protocol as P
from .encoder import EncodedFrame

VID, PID = 0x05AC, 0x12AD
CORR_AUDIO = 0x00007E1F00000010
CORR_VIDEO = 0x00007E1F00000020
CORR_TIME = 0x00007E1F00000030
DEV_AUDIO_CLOCK = 0x00007E1F00010000
DEV_VIDEO_CLOCK = 0x00007E1F00020000
TIMEBASE_REF = 0x00007E1F00030000


class Transport(ABC):
    @abstractmethod
    def open(self, first: EncodedFrame) -> None:
        """握手する。first は avcC を得るための最初のフレーム。"""

    @abstractmethod
    def send_frame(self, frame: EncodedFrame, pts_ns: int) -> None:
        """H.264 キーフレームを 1 枚送る。"""

    @abstractmethod
    def close(self) -> None:
        ...


class FileTransport(Transport):
    """握手＋feed パケットをそのままファイルへ書く（ダンプ確認用）。"""

    def __init__(self, path: str | Path, fps: int = 1):
        self.path = Path(path)
        self.fps = fps
        self._fh = None
        self._fd = None
        self._first = True
        self.video_ref = 0x00007E1F00020001  # ダンプ用の仮値

    def _write(self, packet: bytes):
        self._fh.write(packet)

    def open(self, first: EncodedFrame) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("wb")
        self._fd = P.video_format_description(first.width, first.height, first.avcc)
        self._write(P.PING)
        self._write(P.cwpa_packet(CORR_AUDIO, DEV_AUDIO_CLOCK))
        self._write(P.cvrp_packet(CORR_VIDEO, DEV_VIDEO_CLOCK,
                                  first.width, first.height, first.avcc))
        self._write(P.sprp_obey(self.video_ref))
        self._write(P.sprp_render(self.video_ref))
        self._write(P.clok_packet(self.video_ref, CORR_VIDEO))
        self._write(P.time_packet(self.video_ref, CORR_TIME))
        self._write(P.tbas_packet(self.video_ref, TIMEBASE_REF))
        self._write(P.tjmp_packet(self.video_ref))
        self._write(P.srat_packet(self.video_ref))

    def send_frame(self, frame: EncodedFrame, pts_ns: int) -> None:
        self._write(P.feed_packet(
            self.video_ref, frame.sample, pts_ns, frame.width, frame.height,
            keyframe=True,
            format_description=self._fd if self._first else None, fps=self.fps))
        self._first = False

    def close(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None


class UsbTransport(Transport):
    """PyUSB 経由で実機へ送る（2026-12-30実機確認済み）。まず --probe-usb と
    README の lsusb 手順でディスクリプタを確認すること。"""

    def __init__(self, fps: int = 1, timeout_ms: int = 3000):
        self.fps = fps
        self.timeout_ms = timeout_ms
        self.dev = None
        self.ep_in = 0x81
        self.ep_out = 0x01
        self.video_ref = 0
        self._fd = None
        self._first = True
        self._reading = False
        self._reader: threading.Thread | None = None
        self._replies: dict[int, list[bytes]] = {}
        self._cond = threading.Condition()

    # -- USB 基本 ------------------------------------------------------
    def _find_device(self):
        try:
            import usb.core
            import usb.util
        except ImportError as e:
            raise RuntimeError(
                "PyUSB がありません。`pip install pyusb` と、"
                "システム側の libusb (`sudo apt install libusb-1.0-0`) が必要です") from e
        dev = usb.core.find(idVendor=VID, idProduct=PID)
        if dev is None:
            raise RuntimeError(
                f"モニタ (USB {VID:04x}:{PID:04x}) が見つかりません。"
                "付属のデータ通信対応ケーブルでつないで電源を入れ、"
                "`lsusb` で 05ac:12ad が見えるか確認してください")
        return dev

    def open(self, first: EncodedFrame) -> None:
        import usb.util
        dev = self._find_device()
        self.dev = dev
        if dev.is_kernel_driver_active(0):
            dev.detach_kernel_driver(0)
        dev.set_configuration()
        usb.util.claim_interface(dev, 0)
        cfg = dev.get_active_configuration()
        intf = cfg[(0, 0)]
        for ep in intf:
            if usb.util.endpoint_type(ep.bmAttributes) != usb.util.ENDPOINT_TYPE_BULK:
                continue
            if usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_IN:
                self.ep_in = ep.bEndpointAddress
            else:
                self.ep_out = ep.bEndpointAddress
        self._reading = True
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

        self._fd = P.video_format_description(first.width, first.height, first.avcc)
        self._send(P.PING)
        self._sync(P.cwpa_packet(CORR_AUDIO, DEV_AUDIO_CLOCK), "cwpa")
        time.sleep(0.3)
        ref = self._sync(P.cvrp_packet(CORR_VIDEO, DEV_VIDEO_CLOCK,
                                       first.width, first.height, first.avcc), "cvrp")
        if ref is None:
            raise RuntimeError("cvrp の返事に映像の宛先 (clockRef) がありません")
        self.video_ref = ref
        self._send(P.sprp_obey(ref))
        self._send(P.sprp_render(ref))
        clock_ref = self._sync(P.clok_packet(ref, CORR_VIDEO), "clok")
        if clock_ref is not None:
            self._sync(P.time_packet(clock_ref, CORR_TIME), "time")
        self._send(P.tbas_packet(ref, TIMEBASE_REF))
        self._send(P.tjmp_packet(ref))
        self._send(P.srat_packet(ref))

    def _send(self, packet: bytes):
        written = self.dev.write(self.ep_out, packet, timeout=self.timeout_ms)
        if written != len(packet):
            raise RuntimeError(f"USB 送信が途中で止まりました ({written}/{len(packet)})")

    def _sync(self, packet: bytes, label: str) -> int | None:
        corr = P.read_u64(packet, 20)
        self._send(packet)
        deadline = time.monotonic() + self.timeout_ms / 1000
        with self._cond:
            while not self._replies.get(corr):
                left = deadline - time.monotonic()
                if left <= 0:
                    raise RuntimeError(f"{label} への返事が来ません")
                self._cond.wait(left)
            reply = self._replies[corr].pop(0)
        return P.read_u64(reply, 20) if len(reply) == 28 else None

    def _read_loop(self):
        import usb.core
        buf = b""
        while self._reading:
            try:
                data = self.dev.read(self.ep_in, 65536, timeout=1000)
            except usb.core.USBTimeoutError:
                continue
            except Exception:
                break
            buf += bytes(data)
            while len(buf) >= 4:
                length = int.from_bytes(buf[:4], "little")
                if length < 8 or length > (16 << 20):
                    buf = b""
                    break
                if len(buf) < length:
                    break
                packet, buf = buf[:length], buf[length:]
                if P.describe(packet) == "rply" and len(packet) >= 16:
                    corr = P.read_u64(packet, 8)
                    with self._cond:
                        self._replies.setdefault(corr, []).append(packet)
                        self._cond.notify_all()

    def send_frame(self, frame: EncodedFrame, pts_ns: int) -> None:
        # 実機はフレーム受信時に USB ごと再列挙することがある
        # (2026-12-30 実機確認。電源容量の可能性も含め原因未特定)。
        # その場合は再列挙を待って握手からやり直し、同じ絵を送り直す。
        last_error: Exception | None = None
        for attempt in range(6):
            try:
                self._send(P.feed_packet(
                    self.video_ref, frame.sample, pts_ns,
                    frame.width, frame.height, keyframe=True,
                    format_description=self._fd if self._first else None,
                    fps=self.fps))
                self._first = False
                return
            except Exception as e:  # USBError 等
                last_error = e
                if attempt == 5:
                    break
                self.close()
                self._wait_device()
                self._first = True
                try:
                    self.open(frame)
                except Exception as e2:
                    last_error = e2
                    self.close()
                    self._wait_device()
        raise RuntimeError(f"USB 送信に繰り返し失敗しました: {last_error}")

    def _wait_device(self, timeout: float = 10.0) -> None:
        import usb.core
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if usb.core.find(idVendor=VID, idProduct=PID) is not None:
                time.sleep(1.0)  # 列挙直後は握手が不安定なことがある
                return
            time.sleep(0.2)

    def close(self) -> None:
        self._reading = False
        if self.dev is not None:
            try:
                import usb.util
                usb.util.release_interface(self.dev, 0)
                usb.util.dispose_resources(self.dev)
            except Exception:
                pass
            self.dev = None


def probe_usb() -> str:
    """実機入手後の確認用。見つかったデバイスの概要を文字列で返す。"""
    try:
        import usb.core
    except ImportError:
        return ("PyUSB がありません。まず `lsusb` と `lsusb -v -d 05ac:12ad` "
                "で確認してください（README 参照）")
    dev = usb.core.find(idVendor=VID, idProduct=PID)
    if dev is None:
        return f"モニタ (USB {VID:04x}:{PID:04x}) は見つかりませんでした"
    lines = [f"見つかりました: {VID:04x}:{PID:04x} "
             f"bus={dev.bus} address={dev.address}"]
    try:
        lines.append(f"  製品名: {dev.product!r} 製造元: {dev.manufacturer!r}")
    except Exception as e:
        lines.append(f"  文字列ディスクリプタ取得失敗: {e}（権限不足の可能性）")
    for cfg in dev:
        for intf in cfg:
            lines.append(
                f"  interface {intf.bInterfaceNumber}: "
                f"class=0x{intf.bInterfaceClass:02x} "
                f"subclass=0x{intf.bInterfaceSubClass:02x} "
                f"protocol=0x{intf.bInterfaceProtocol:02x}")
            for ep in intf:
                lines.append(
                    f"    endpoint 0x{ep.bEndpointAddress:02x} "
                    f"bmAttributes=0x{ep.bmAttributes:02x} "
                    f"maxPacket={ep.wMaxPacketSize}")
    return "\n".join(lines)
