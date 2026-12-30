"""ffmpeg で 1 枚の画像を H.264 キーフレームにする。

モニタへは AVCC 形式（4バイト長さ付き NAL の並び）で送るため、
Annex B 出力を分解して SPS/PPS から avcC を組み立てる。
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass

from PIL import Image


@dataclass
class EncodedFrame:
    avcc: bytes        # SPS/PPS を含む avcC レコード
    sample: bytes      # 4バイト長さ付き NAL（SPS/PPS/SEI/AUD 除外）
    annexb: bytes      # 元の Annex B（ファイル保存・確認用）
    width: int
    height: int


def split_annexb(data: bytes) -> list[bytes]:
    nals, start, i = [], None, 0
    while i + 3 <= len(data):
        if data[i:i + 4] == b"\x00\x00\x00\x01":
            if start is not None:
                nals.append(data[start:i].rstrip(b"\x00"))
            start, i = i + 4, i + 4
        elif data[i:i + 3] == b"\x00\x00\x01":
            if start is not None:
                nals.append(data[start:i].rstrip(b"\x00"))
            start, i = i + 3, i + 3
        else:
            i += 1
    if start is not None:
        nals.append(data[start:])
    return [n for n in nals if n]


def build_avcc(sps: bytes, pps: bytes) -> bytes:
    return (bytes([1, sps[1], sps[2], sps[3], 0xFF, 0xE1])
            + len(sps).to_bytes(2, "big") + sps
            + bytes([1]) + len(pps).to_bytes(2, "big") + pps)


def encode_image(img: Image.Image, ffmpeg: str = "ffmpeg",
                 bitrate: str = "800k") -> EncodedFrame:
    if shutil.which(ffmpeg) is None:
        raise RuntimeError(
            f"{ffmpeg} が見つかりません。Raspberry Pi では "
            "`sudo apt install ffmpeg` で入れてください")
    img = img.convert("RGB")
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{img.width}x{img.height}", "-r", "1", "-i", "-",
           "-frames:v", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
           # 実機 (Elfcast) は High プロファイルのフレームで
           # デコーダが落ちて USB ごと再列挙する (2026-12-30 実機確認)。
           # Baseline / Level 3.0 なら連続送信できる。
           "-profile:v", "baseline", "-level", "3.0", "-b:v", bitrate,
           # 1枚だけのABRではIDRが20KB超になり、実機が受け付けず
           # USBごと再列挙する。CRFでIDRを約10KB以下に抑える
           # (2026-12-30 実機確認: CRF30の9.8KBは可、CRF28の11KBは不可)。
           "-crf", "32",
           "-g", "1", "-x264-params", "keyint=1:min-keyint=1:scenecut=0",
           "-f", "h264", "-"]
    proc = subprocess.run(cmd, input=img.tobytes(), capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg 失敗: {proc.stderr.decode(errors='replace')[:500]}")
    nals = split_annexb(proc.stdout)
    sps = next((n for n in nals if n[0] & 0x1F == 7), None)
    pps = next((n for n in nals if n[0] & 0x1F == 8), None)
    if sps is None or pps is None:
        raise RuntimeError("H.264 出力に SPS/PPS がありません")
    sample = b"".join(
        len(n).to_bytes(4, "big") + n
        for n in nals if (n[0] & 0x1F) not in (6, 7, 8, 9))
    if not sample:
        raise RuntimeError("H.264 出力に映像 NAL がありません")
    return EncodedFrame(build_avcc(sps, pps), sample, proc.stdout,
                        img.width, img.height)
