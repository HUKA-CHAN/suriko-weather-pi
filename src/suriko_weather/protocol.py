"""モニタ (Elfcast, USB 05ac:12ad) 向けパケット組み立て。

形式は quicktime_video_hack が公開している USB 画面転送形式と同じで、
elf-monitor (https://github.com/msonrm/elf-monitor) の README に
手順が公開されている。ここではその仕様説明に基づいて Python で
実装したもので、2026-12-30に実機確認済み。数値はリトルエンディアン、4文字タグは
線上では逆順に並ぶ。
"""
from __future__ import annotations

import struct

NS = 1_000_000_000
PING = bytes([0x10, 0, 0, 0, 0x67, 0x6E, 0x69, 0x70,
              1, 0, 0, 0, 1, 0, 0, 0])
EMPTY_CF_TYPE = 1


def _magic(tag: str) -> bytes:
    return tag.encode("ascii")[::-1]


def _u32(v: int) -> bytes:
    return struct.pack("<I", v)


def _u64(v: int) -> bytes:
    return struct.pack("<Q", v)


def element(tag: str, payload: bytes) -> bytes:
    return _u32(8 + len(payload)) + _magic(tag) + payload


class Num:
    def __init__(self, raw: bytes):
        self.raw = raw


def num_u32(v: int) -> Num:
    return Num(b"\x03" + _u32(v))


def num_u64(v: int) -> Num:
    return Num(b"\x04" + _u64(v))


def num_f64(v: float) -> Num:
    return Num(b"\x06" + struct.pack("<d", v))


class Raw:
    def __init__(self, data: bytes):
        self.data = data


def _serialize_key(k) -> bytes:
    if isinstance(k, int):
        return element("idxk", struct.pack("<H", k))
    return element("strk", str(k).encode())


def _serialize_value(v) -> bytes:
    if isinstance(v, bool):
        return element("bulv", bytes([1 if v else 0]))
    if isinstance(v, Num):
        return element("nmbv", v.raw)
    if isinstance(v, str):
        return element("strv", v.encode())
    if isinstance(v, (bytes, bytearray)):
        return element("datv", bytes(v))
    if isinstance(v, Raw):
        return v.data
    if isinstance(v, list):
        return serialize_dict(v)
    raise TypeError(f"辞書に入れられない型: {type(v)}")


def serialize_dict(entries: list, tag: str = "dict") -> bytes:
    body = b"".join(element("keyv", _serialize_key(k) + _serialize_value(v))
                    for k, v in entries)
    return element(tag, body)


def cmtime(value: int, scale: int = NS, flags: int = 1, epoch: int = 0) -> bytes:
    return struct.pack("<qIIq", value, scale, flags, epoch)


CMTIME_INVALID = cmtime(0, 0, 0, 0)


def _cmtime_dict(value: int, scale: int) -> list:
    return [("flags", num_u32(1)), ("value", num_u64(value)),
            ("timescale", num_u32(scale)), ("epoch", num_u64(0))]


def video_format_description(width: int, height: int, avcc: bytes) -> bytes:
    extensions = [
        (80, "ITU_R_709_2"),
        (75, "IEC_sRGB"),
        (49, [(105, avcc)]),
        (52, "H.264"),
        (71, "ITU_R_709_2"),
        (84, True),
    ]
    return element("fdsc", b"".join([
        element("mdia", _magic("vide")),
        element("vdim", _u32(width) + _u32(height)),
        element("codc", _magic("avc1")),
        serialize_dict(extensions, "extn"),
    ]))


def sync_packet(subtype: str, clock_ref: int, corr: int, payload: bytes = b"") -> bytes:
    return (_u32(28 + len(payload)) + _magic("sync") + _u64(clock_ref)
            + _magic(subtype) + _u64(corr) + payload)


def asyn_packet(subtype: str, header: int, payload: bytes = b"") -> bytes:
    return (_u32(20 + len(payload)) + _magic("asyn") + _u64(header)
            + _magic(subtype) + payload)


def cwpa_packet(corr: int, device_clock_ref: int) -> bytes:
    return sync_packet("cwpa", EMPTY_CF_TYPE, corr, _u64(device_clock_ref))


def cvrp_packet(corr: int, device_clock_ref: int, width: int, height: int,
                avcc: bytes) -> bytes:
    d = serialize_dict([
        ("PreparedQueueHighWaterLevel", _cmtime_dict(5, 30)),
        ("PreparedQueueLowWaterLevel", _cmtime_dict(3, 30)),
        ("FormatDescription", Raw(video_format_description(width, height, avcc))),
    ])
    return sync_packet("cvrp", EMPTY_CF_TYPE, corr, _u64(device_clock_ref) + d)


def clok_packet(clock_ref: int, corr: int) -> bytes:
    return sync_packet("clok", clock_ref, corr)


def time_packet(clock_ref: int, corr: int) -> bytes:
    return sync_packet("time", clock_ref, corr)


def sprp_obey(ref: int) -> bytes:
    return asyn_packet("sprp", ref,
                       serialize_dict([("ObeyEmptyMediaMarkers", True)])[8:])


def sprp_render(ref: int) -> bytes:
    return asyn_packet("sprp", ref,
                       serialize_dict([("RenderEmptyMedia", False)])[8:])


def tbas_packet(ref: int, timebase_ref: int) -> bytes:
    return asyn_packet("tbas", ref, _u64(timebase_ref))


_TJMP_PAYLOAD = bytes.fromhex(
    "0000000000000000000000000000000001000000010000000000000000000000"
    "000000000000000001000000010000000000000000000000")


def tjmp_packet(ref: int) -> bytes:
    return asyn_packet("tjmp", ref, _TJMP_PAYLOAD)


def srat_packet(ref: int) -> bytes:
    return asyn_packet("srat", ref,
                       struct.pack("<ff", 1.0, 1.0) + cmtime(0))


def feed_packet(video_ref: int, sample: bytes, pts_ns: int, width: int,
                height: int, keyframe: bool = True,
                format_description: bytes | None = None, fps: int = 1) -> bytes:
    size_dict = [(46, num_f64(width)), (47, num_f64(height)),
                 (45, num_f64(0)), (44, num_f64(0))]
    attachments = [
        (28, [(46, num_f64(width)), (47, num_f64(width))]),
        (29, num_u32(0)),
        (26, size_dict),
        (27, size_dict),
    ]
    sample_attachments = [(4, False)] if keyframe else [(0, True), (4, True)]
    pts = cmtime(pts_ns)
    body = b"".join([
        element("opts", pts),
        element("stia", cmtime(1, fps) + pts + CMTIME_INVALID),
        element("sdat", sample),
        element("nsmp", _u32(1)),
        element("ssiz", _u32(len(sample))),
        format_description or b"",
        serialize_dict(attachments, "satt"),
        element("sary", serialize_dict(sample_attachments)),
    ])
    return asyn_packet("feed", video_ref, element("sbuf", body))


def fourcc(data: bytes, off: int) -> str:
    return data[off:off + 4][::-1].decode("ascii", errors="replace")


def describe(data: bytes) -> str:
    if len(data) < 8:
        return "?"
    kind = fourcc(data, 4)
    if kind in ("sync", "asyn") and len(data) >= 20:
        return f"{kind}/{fourcc(data, 16)}"
    return kind


def read_u64(data: bytes, off: int) -> int:
    return struct.unpack_from("<Q", data, off)[0]
