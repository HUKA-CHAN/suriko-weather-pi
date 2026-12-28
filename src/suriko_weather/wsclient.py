"""標準ライブラリだけの最小 WebSocket クライアント。

P2P地震情報（wss://api.p2pquake.net/v2/ws）と Wolfx
（wss://ws-api.wolfx.jp/jma_eew）の購読用。追加依存を増やさないため
RFC 6455 のクライアント側に必要な範囲だけ実装する:
ハンドシェイク、テキスト受信（断片化対応）、ping への pong 返信、
テキスト送信（マスク付き）、close。
"""
from __future__ import annotations

import base64
import json
import os
import socket
import ssl
import struct
import sys
import threading
import time
from urllib.parse import urlparse

from .jma import USER_AGENT

_OP_CONT, _OP_TEXT, _OP_BINARY, _OP_CLOSE, _OP_PING, _OP_PONG = 0, 1, 2, 8, 9, 10


class WebSocketError(Exception):
    pass


def encode_frame(opcode: int, payload: bytes, mask_key: bytes | None = None) -> bytes:
    """クライアント→サーバー用フレーム（マスク必須）。テスト用に分離。"""
    mask_key = mask_key or os.urandom(4)
    header = bytearray([0x80 | opcode])
    n = len(payload)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header += struct.pack(">H", n)
    else:
        header.append(0x80 | 127)
        header += struct.pack(">Q", n)
    header += mask_key
    masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    return bytes(header) + masked


class WebSocketClient:
    def __init__(self, url: str, timeout: float = 90):
        self.url = url
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._file = None
        self._send_lock = threading.Lock()

    def connect(self) -> "WebSocketClient":
        u = urlparse(self.url)
        if u.scheme not in ("ws", "wss"):
            raise WebSocketError(f"未対応のスキーム: {u.scheme}")
        host = u.hostname or ""
        port = u.port or (443 if u.scheme == "wss" else 80)
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        raw = socket.create_connection((host, port), timeout=20)
        if u.scheme == "wss":
            raw = ssl.create_default_context().wrap_socket(
                raw, server_hostname=host)
        raw.settimeout(self.timeout)
        self._sock = raw
        self._file = raw.makefile("rb")
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            f"User-Agent: {USER_AGENT}\r\n"
            "\r\n"
        )
        raw.sendall(req.encode())
        status = self._file.readline(8192).decode("latin-1").strip()
        if " 101" not in status:
            self.close()
            raise WebSocketError(f"ハンドシェイク失敗: {status}")
        while True:  # ヘッダを読み飛ばす
            line = self._file.readline(8192)
            if line in (b"\r\n", b"\n", b""):
                break
        return self

    def _read_exact(self, n: int) -> bytes:
        data = self._file.read(n)
        if data is None or len(data) < n:
            raise WebSocketError("接続が閉じられました")
        return data

    def _recv_frame(self) -> tuple[bool, int, bytes]:
        b0, b1 = self._read_exact(2)
        fin = bool(b0 & 0x80)
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        if length == 126:
            length = struct.unpack(">H", self._read_exact(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", self._read_exact(8))[0]
        mask_key = self._read_exact(4) if masked else b""
        payload = self._read_exact(length) if length else b""
        if masked:
            payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
        return fin, opcode, payload

    def send_text(self, text: str) -> None:
        with self._send_lock:
            if self._sock is None:
                raise WebSocketError("未接続")
            self._sock.sendall(encode_frame(_OP_TEXT, text.encode()))

    def _send_pong(self, payload: bytes) -> None:
        with self._send_lock:
            if self._sock is not None:
                self._sock.sendall(encode_frame(_OP_PONG, payload))

    def messages(self, stop: threading.Event | None = None):
        """テキストメッセージを順に返す。close・切断で終了/例外。"""
        fragments: list[bytes] = []
        while stop is None or not stop.is_set():
            fin, opcode, payload = self._recv_frame()
            if opcode == _OP_PING:
                self._send_pong(payload)
                continue
            if opcode == _OP_PONG:
                continue
            if opcode == _OP_CLOSE:
                return
            if opcode in (_OP_TEXT, _OP_BINARY, _OP_CONT):
                fragments.append(payload)
                if fin:
                    data = b"".join(fragments)
                    fragments = []
                    yield data.decode("utf-8", "replace")

    def close(self) -> None:
        try:
            if self._file is not None:
                self._file.close()
        except OSError:
            pass
        try:
            if self._sock is not None:
                self._sock.close()
        except OSError:
            pass
        self._file = None
        self._sock = None


def run_websocket(url: str, on_message, stop: threading.Event,
                  name: str = "websocket", on_connect=None) -> None:
    """再接続付きで購読し続ける（別スレッドで使う想定）。

    on_message には JSON をパースした dict を渡す。再接続間隔は
    5秒から最大60秒まで延ばす（接続を張り直しすぎない）。
    """
    backoff = 5.0
    while not stop.is_set():
        client = WebSocketClient(url)
        try:
            client.connect()
            print(f"{name}: WebSocket接続しました", file=sys.stderr)
            backoff = 5.0
            if on_connect is not None:
                on_connect(client)
            for text in client.messages(stop):
                if stop.is_set():
                    break
                try:
                    data = json.loads(text)
                except ValueError:
                    continue
                if isinstance(data, dict):
                    on_message(data)
        except Exception as e:  # 切断・タイムアウト等は再接続で回復
            if not stop.is_set():
                print(f"{name}: 切断（{e}）。{backoff:.0f}秒後に再接続",
                      file=sys.stderr)
        finally:
            client.close()
        stop.wait(backoff)
        backoff = min(backoff * 2, 60.0)
