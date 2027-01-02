"""標準ライブラリだけで書いた WebSocket のクライアント（RFC 6455）。

Hub につなぐ側（``AutomationClient`` と ``hub_probe``）だけが使う。Hub と Worker は
Qt の WebSocket を使う（ADR-0008 D2）。QGIS の Python に無いパッケージに頼らず、
QGIS プラグインの中の MCP gateway を動かすために持つ。

相手はいつも Hub なので、要る分だけを持つ：文字とバイナリのメッセージ、分割、
ping / pong、close、TLS。圧縮・拡張・サブプロトコル・proxy は持たない。

- ``build_request`` / ``check_response`` / ``encode_frame`` / ``FrameParser`` は通信を
  しない部分で、同期の ``hub_probe`` も使う
- ``connect`` / ``Connection`` は asyncio のクライアント
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import logging
import os
import ssl
import struct
from dataclasses import dataclass

logger = logging.getLogger("qgis_puppeteer.websocket")

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_HEADER_BYTES = 16 * 1024
# スクリーンショットは base64 の文字で届くので、大きめに取る
DEFAULT_MAX_MESSAGE_BYTES = 64 * 1024 * 1024

OP_CONTINUATION = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA

CLOSE_NORMAL = 1000
CLOSE_GOING_AWAY = 1001
CLOSE_PROTOCOL_ERROR = 1002
CLOSE_NO_STATUS = 1005  # 通信には載らない（close に番号が無かった）
CLOSE_ABNORMAL = 1006  # 通信には載らない（close なしで切れた）
CLOSE_INVALID_DATA = 1007
CLOSE_TOO_BIG = 1009
CLOSE_KEEPALIVE_TIMEOUT = 1011

# 黙って消えた相手（別の機械の Hub の電源が落ちた、など）に気づくための ping
_PING_INTERVAL_SECONDS = 20.0
_PING_TICK_SECONDS = 5.0
_PING_TICKS = 4
_CLOSE_TIMEOUT_SECONDS = 5.0
_READ_CHUNK_BYTES = 64 * 1024
_MAX_QUEUED_MESSAGES = 16


class HandshakeError(ConnectionError):
    """相手が WebSocket の接続を受け入れなかった（断った・WebSocket でない）。"""


class ConnectionClosed(ConnectionError):
    """WebSocket の接続が閉じた。``code`` は RFC 6455 の番号。"""

    def __init__(self, code: int, reason: str = "") -> None:
        super().__init__(f"connection closed (code {code})" + (f": {reason}" if reason else ""))
        self.code = code
        self.reason = reason


# ============================================================
# 通信をしない部分
# ============================================================


@dataclass(frozen=True)
class Frame:
    """受け取った 1 つのまとまり。``data`` は文字のメッセージなら str、ほかは bytes。

    分割されたメッセージは、つないでから 1 つの ``OP_TEXT`` / ``OP_BINARY`` として出す。
    """

    opcode: int
    data: str | bytes


def generate_key() -> str:
    """``Sec-WebSocket-Key`` に入れる乱数。"""
    return base64.b64encode(os.urandom(16)).decode("ascii")


def build_request(host: str, port: int, *, key: str, origin: str) -> bytes:
    """接続を WebSocket に切り替える HTTP の要求。"""
    host_header = f"[{host}]" if ":" in host else host
    if any(c in "\r\n" for c in host_header + origin):
        raise ValueError("line break in the host or the origin")
    return (
        "GET / HTTP/1.1\r\n"
        f"Host: {host_header}:{port}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        f"Origin: {origin}\r\n"
        "\r\n"
    ).encode("latin-1")


def check_response(head: bytes, key: str) -> None:
    """要求への応答（空行の前まで）を確かめる。

    Raises:
        HandshakeError: 101 でない・``Sec-WebSocket-Accept`` が合わない
    """
    lines = head.decode("latin-1").split("\r\n")
    status = lines[0].split()
    if len(status) < 2 or not status[0].startswith("HTTP/") or status[1] != "101":
        raise HandshakeError(f"WebSocket handshake refused: {lines[0][:200]!r}")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    expected = base64.b64encode(
        hashlib.sha1((key + _GUID).encode("ascii"), usedforsecurity=False).digest()  # RFC 6455
    ).decode("ascii")
    if headers.get("sec-websocket-accept") != expected:
        raise HandshakeError("WebSocket handshake: bad Sec-WebSocket-Accept")


def _mask(payload: bytes, key: bytes) -> bytes:
    """payload を 4 バイトの key と XOR する（大きな整数にして一度に計算する）。"""
    n = len(payload)
    if n == 0:
        return b""
    repeated = (key * (n // 4 + 1))[:n]
    return (int.from_bytes(payload, "big") ^ int.from_bytes(repeated, "big")).to_bytes(n, "big")


def encode_frame(opcode: int, payload: bytes) -> bytes:
    """クライアントから送る、分割しないフレーム（必ずマスクする）。"""
    length = len(payload)
    header = bytearray([0x80 | opcode])
    if length < 126:
        header.append(0x80 | length)
    elif length < 1 << 16:
        header.append(0x80 | 126)
        header += struct.pack("!H", length)
    else:
        header.append(0x80 | 127)
        header += struct.pack("!Q", length)
    key = os.urandom(4)
    return bytes(header) + key + _mask(payload, key)


def encode_close(code: int, reason: str = "") -> bytes:
    """close のフレーム。理由は、制御フレームの上限（125 バイト）に収まる分だけ送る。"""
    text = reason.encode("utf-8")[:123].decode("utf-8", "ignore").encode("utf-8")
    return encode_frame(OP_CLOSE, struct.pack("!H", code) + text)


def parse_close(payload: bytes) -> tuple[int, str]:
    """close のフレームの中身を (番号, 理由) にする。"""
    if len(payload) < 2:
        return CLOSE_NO_STATUS, ""
    (code,) = struct.unpack("!H", payload[:2])
    return code, payload[2:].decode("utf-8", "replace")


class FrameParser:
    """サーバーから届いたバイト列を ``Frame`` にする。

    決まりに反するもの・大きすぎるものは ``ConnectionClosed`` を投げる（その番号で
    接続を閉じること）。長さはフレームの頭で確かめ、中身を溜める前に断る。
    """

    def __init__(self, *, max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES) -> None:
        self._max = max_message_bytes
        self._buf = bytearray()
        self._parts: list[bytes] = []
        self._parts_size = 0
        self._opcode: int | None = None  # 分割の途中のメッセージの種類

    def feed(self, data: bytes) -> None:
        self._buf += data

    def next_frame(self) -> Frame | None:
        """次のまとまり。まだ足りなければ None。"""
        while True:
            raw = self._next_raw()
            if raw is None:
                return None
            fin, opcode, payload = raw
            if opcode >= OP_CLOSE:
                return Frame(opcode, payload)
            if opcode != OP_CONTINUATION:
                self._opcode = opcode
            self._parts.append(payload)
            self._parts_size += len(payload)
            if not fin:
                continue
            whole, kind = b"".join(self._parts), self._opcode
            self._parts, self._parts_size, self._opcode = [], 0, None
            if kind == OP_BINARY:
                return Frame(OP_BINARY, whole)
            try:
                return Frame(OP_TEXT, whole.decode("utf-8"))
            except UnicodeDecodeError as e:
                raise ConnectionClosed(CLOSE_INVALID_DATA, "text is not UTF-8") from e

    def _next_raw(self) -> tuple[bool, int, bytes] | None:
        buf = self._buf
        if len(buf) < 2:
            return None
        first, second = buf[0], buf[1]
        fin, opcode, length = bool(first & 0x80), first & 0x0F, second & 0x7F
        self._check_header(first, second, opcode, fin, length)
        start = 2
        if length == 126:
            start = 4
            if len(buf) < start:
                return None
            (length,) = struct.unpack_from("!H", buf, 2)
        elif length == 127:
            start = 10
            if len(buf) < start:
                return None
            (length,) = struct.unpack_from("!Q", buf, 2)
        if opcode < OP_CLOSE and self._parts_size + length > self._max:
            raise ConnectionClosed(CLOSE_TOO_BIG, f"message larger than {self._max} bytes")
        if len(buf) < start + length:
            return None
        payload = bytes(memoryview(buf)[start : start + length])
        del buf[: start + length]
        return fin, opcode, payload

    def _check_header(self, first: int, second: int, opcode: int, fin: bool, length: int) -> None:
        problem = ""
        if first & 0x70:
            problem = "reserved bits are set"
        elif second & 0x80:
            problem = "the server masked a frame"
        elif opcode in (OP_CLOSE, OP_PING, OP_PONG):
            if not fin or length > 125:
                problem = "fragmented or oversized control frame"
        elif opcode == OP_CONTINUATION:
            if self._opcode is None:
                problem = "continuation without a message"
        elif opcode not in (OP_TEXT, OP_BINARY):
            problem = f"unexpected opcode {opcode}"
        elif self._opcode is not None:
            problem = "new message inside a fragmented one"
        if problem:
            raise ConnectionClosed(CLOSE_PROTOCOL_ERROR, problem)


# ============================================================
# asyncio のクライアント
# ============================================================


class Connection:
    """つながった WebSocket。``connect`` が返す。

    受け取りは裏のタスクが続けるので、誰も ``recv`` していなくても ping に答え、
    切断に気づく。
    """

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._parser = FrameParser(max_message_bytes=max_message_bytes)
        self._messages: asyncio.Queue[str | bytes | None] = asyncio.Queue(_MAX_QUEUED_MESSAGES)
        self._closed: ConnectionClosed | None = None
        self._close_sent = False
        self._heard = False
        self._reading = asyncio.create_task(self._read_all(), name="WebSocket.read")
        self._pinging = asyncio.create_task(self._keep_alive(), name="WebSocket.ping")

    def peer_certificate(self) -> bytes | None:
        """TLS の相手の証明書（DER）。平文なら None。"""
        ssl_object = self._writer.get_extra_info("ssl_object")
        return None if ssl_object is None else ssl_object.getpeercert(binary_form=True)

    async def send(self, text: str) -> None:
        """文字のメッセージを送る。

        例外になるのは、何も書いていないときだけ。書いたあとで切れたら、相手に届いた
        かもしれないので例外にはしない（切断は ``recv`` の側で分かる）。呼び出し側が
        「届いていない」と思って送り直すと、QGIS で同じ操作が 2 度走ってしまう。

        Raises:
            ConnectionClosed: 閉じた（閉じかけの）接続
        """
        self.write(text)
        with contextlib.suppress(OSError):
            await self._writer.drain()

    def write(self, text: str) -> None:
        """``send`` の、相手が受け取るのを待たない形。

        Raises:
            ConnectionClosed: 閉じた（閉じかけの）接続
        """
        if self._closed is not None:
            raise ConnectionClosed(self._closed.code, self._closed.reason)
        if self._close_sent or self._writer.is_closing():
            raise ConnectionClosed(CLOSE_ABNORMAL, "the connection is closing")
        self._writer.write(encode_frame(OP_TEXT, text.encode("utf-8")))

    async def recv(self) -> str | bytes:
        """次のメッセージ。届いた分を渡し終えて、接続が閉じていれば ConnectionClosed。"""
        if self._closed is not None and self._messages.empty():
            raise ConnectionClosed(self._closed.code, self._closed.reason)
        message = await self._messages.get()
        if message is None:
            closed = self._closed or ConnectionClosed(CLOSE_ABNORMAL)
            raise ConnectionClosed(closed.code, closed.reason)
        return message

    def __aiter__(self) -> Connection:
        return self

    async def __anext__(self) -> str | bytes:
        try:
            return await self.recv()
        except ConnectionClosed as e:
            if e.code in (CLOSE_NORMAL, CLOSE_GOING_AWAY):
                raise StopAsyncIteration from None
            raise

    async def close(self) -> None:
        """close を送り、相手の close を少し待ってから切る。何度呼んでもよい。"""
        self._send_close(CLOSE_NORMAL)
        # 誰も読まないメッセージで受け取りが止まっていると、相手の close まで進めない
        self._discard_messages()
        await asyncio.wait([self._reading], timeout=_CLOSE_TIMEOUT_SECONDS)
        for task in (self._reading, self._pinging):
            task.cancel()
        await asyncio.gather(self._reading, self._pinging, return_exceptions=True)
        self._writer.close()
        try:
            await asyncio.wait_for(self._writer.wait_closed(), _CLOSE_TIMEOUT_SECONDS)
        except (OSError, asyncio.TimeoutError):
            self._writer.transport.abort()

    def _send_close(self, code: int, reason: str = "") -> None:
        if self._close_sent or self._closed is not None:
            return
        self._close_sent = True
        with contextlib.suppress(OSError, RuntimeError):
            self._writer.write(encode_close(code, reason))

    def _discard_messages(self) -> None:
        while not self._messages.empty():
            self._messages.get_nowait()

    async def _read_all(self) -> None:
        closed = ConnectionClosed(CLOSE_ABNORMAL, "no close frame")
        try:
            while data := await self._reader.read(_READ_CHUNK_BYTES):
                self._heard = True
                self._parser.feed(data)
                while (frame := self._parser.next_frame()) is not None:
                    if isinstance(frame.data, str) or frame.opcode == OP_BINARY:
                        if not self._close_sent:
                            await self._messages.put(frame.data)
                    elif frame.opcode == OP_PING:
                        if not self._close_sent:
                            self._writer.write(encode_frame(OP_PONG, frame.data))
                    elif frame.opcode == OP_CLOSE:
                        code, reason = parse_close(frame.data)
                        self._send_close(CLOSE_NORMAL if code == CLOSE_NO_STATUS else code)
                        closed = ConnectionClosed(code, reason)
                        return
        except ConnectionClosed as e:  # 相手が決まりに反した
            self._send_close(e.code, e.reason)
            closed = e
        except OSError as e:
            closed = ConnectionClosed(CLOSE_ABNORMAL, f"{type(e).__name__}: {e}")
        finally:
            self._finish(closed)

    def _finish(self, closed: ConnectionClosed) -> None:
        """閉じたことを記録し、``recv`` で待っている人を起こす。"""
        if self._closed is None:
            self._closed = closed
        self._pinging.cancel()
        self._writer.close()
        # 満杯なら、待っている人はいない（次の recv は残りを渡してから _closed を見る）
        with contextlib.suppress(asyncio.QueueFull):
            self._messages.put_nowait(None)

    async def _keep_alive(self) -> None:
        """時々 ping を送り、何も届かなくなった接続を切る。

        待つ時間は細かく刻んで数える。イベントループがしばらく止まっていても（同期の
        テストが呼び出しの間だけ回す、など）、減るのは 1 刻みだけで、届いていた返事を
        読む前に切ってしまうことがない。
        """
        while True:
            await asyncio.sleep(_PING_INTERVAL_SECONDS)
            self._heard = False
            with contextlib.suppress(OSError):
                self._writer.write(encode_frame(OP_PING, b""))
            for _ in range(_PING_TICKS):
                await asyncio.sleep(_PING_TICK_SECONDS)
                if self._heard or self._messages.full():
                    break
            else:
                logger.info("No answer to the WebSocket ping; dropping the connection")
                self._closed = ConnectionClosed(CLOSE_KEEPALIVE_TIMEOUT, "keepalive ping timeout")
                self._writer.transport.abort()
                return


async def connect(
    host: str,
    port: int,
    *,
    origin: str,
    open_timeout: float,
    ssl_context: ssl.SSLContext | None = None,
    max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
) -> Connection:
    """``host:port`` に WebSocket でつなぐ。``ssl_context`` を渡せば TLS でつなぐ。

    Raises:
        asyncio.TimeoutError: ``open_timeout`` 秒でつながらない
        HandshakeError: 相手が WebSocket の接続を受け入れなかった
        OSError: つながらない・TLS の失敗
    """
    return await asyncio.wait_for(
        _connect(host, port, origin, ssl_context, max_message_bytes), open_timeout
    )


async def _connect(
    host: str,
    port: int,
    origin: str,
    ssl_context: ssl.SSLContext | None,
    max_message_bytes: int,
) -> Connection:
    key = generate_key()
    request = build_request(host, port, key=key, origin=origin)
    reader, writer = await asyncio.open_connection(
        host, port, ssl=ssl_context, limit=MAX_HEADER_BYTES
    )
    try:
        writer.write(request)
        await writer.drain()
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except asyncio.LimitOverrunError as e:
            raise HandshakeError("WebSocket handshake response too large") from e
        except asyncio.IncompleteReadError as e:
            raise HandshakeError("the connection closed during the WebSocket handshake") from e
        check_response(head[:-4], key)
        return Connection(reader, writer, max_message_bytes=max_message_bytes)
    except BaseException:
        writer.transport.abort()
        raise
