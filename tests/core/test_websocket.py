"""`qgis_puppeteer._websocket`（標準ライブラリだけの WebSocket クライアント）のテスト。

正しい相手とのやりとりは、``websockets`` ライブラリのサーバーを相手に確かめる
（ADR-0008 D6）。決まりに反する相手は、生のソケットで立てる。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import struct
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest
from qgis_puppeteer import _websocket as ws
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed as LibraryConnectionClosed

ORIGIN = "http://localhost"


def _server_frame(opcode: int, payload: bytes, *, fin: bool = True, first_bits: int = 0) -> bytes:
    """サーバーから送るフレーム（マスクしない）。"""
    head = bytes([(0x80 if fin else 0) | first_bits | opcode])
    n = len(payload)
    if n < 126:
        return head + bytes([n]) + payload
    if n < 1 << 16:
        return head + bytes([126]) + struct.pack("!H", n) + payload
    return head + bytes([127]) + struct.pack("!Q", n) + payload


def _drain(parser: ws.FrameParser) -> list[ws.Frame]:
    frames = []
    while (frame := parser.next_frame()) is not None:
        frames.append(frame)
    return frames


@asynccontextmanager
async def _library_server(
    handler: Callable[[ServerConnection], Awaitable[None]], **options: Any
) -> AsyncIterator[int]:
    async with serve(handler, "127.0.0.1", 0, **options) as server:
        yield server.sockets[0].getsockname()[1]


@asynccontextmanager
async def _raw_server(
    after_handshake: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]],
    *,
    response: bytes | None = None,
) -> AsyncIterator[int]:
    """接続の切り替えだけ正しく済ませ（``response`` があればそれを返し）、あとは任せる。"""

    async def on_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError, asyncio.IncompleteReadError):
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            key = head.split("Sec-WebSocket-Key: ")[1].split("\r\n")[0]
            guid = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
            accept = base64.b64encode(hashlib.sha1((key + guid).encode()).digest())
            ok = b"HTTP/1.1 101 OK\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n"
            writer.write(ok if response is None else response)
            await writer.drain()
            await after_handshake(reader, writer)
        writer.close()

    server = await asyncio.start_server(on_connect, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()


async def _connect(port: int, **options: Any) -> ws.Connection:
    options = {"origin": ORIGIN, "open_timeout": 5, **options}
    return await ws.connect("127.0.0.1", port, **options)


class TestFrameParser:
    @pytest.mark.parametrize("size", [0, 1, 125, 126, 65535, 65536])
    def test_reads_every_length_form_even_byte_by_byte(self, size: int) -> None:
        data = _server_frame(ws.OP_TEXT, b"a" * size)
        whole = ws.FrameParser()
        whole.feed(data)
        assert _drain(whole) == [ws.Frame(ws.OP_TEXT, "a" * size)]
        if size <= 126:
            slow = ws.FrameParser()
            got = []
            for i in range(len(data)):
                slow.feed(data[i : i + 1])
                got += _drain(slow)
            assert got == [ws.Frame(ws.OP_TEXT, "a" * size)]

    def test_joins_fragments_split_inside_a_character_and_passes_a_ping_between(self) -> None:
        text = "地図".encode()
        parser = ws.FrameParser()
        parser.feed(_server_frame(ws.OP_TEXT, text[:2], fin=False))
        parser.feed(_server_frame(ws.OP_PING, b"x"))
        parser.feed(_server_frame(ws.OP_CONTINUATION, text[2:]))
        parser.feed(_server_frame(ws.OP_TEXT, b"next"))
        assert _drain(parser) == [
            ws.Frame(ws.OP_PING, b"x"),
            ws.Frame(ws.OP_TEXT, "地図"),
            ws.Frame(ws.OP_TEXT, "next"),
        ]

    @pytest.mark.parametrize(
        ("data", "code"),
        [
            (b"\x81\x80\x00\x00\x00\x00", ws.CLOSE_PROTOCOL_ERROR),  # マスクしたフレーム
            (_server_frame(ws.OP_TEXT, b"a", first_bits=0x40), ws.CLOSE_PROTOCOL_ERROR),
            (_server_frame(0x3, b"a"), ws.CLOSE_PROTOCOL_ERROR),
            (_server_frame(0xB, b"a"), ws.CLOSE_PROTOCOL_ERROR),
            (_server_frame(ws.OP_CONTINUATION, b"a"), ws.CLOSE_PROTOCOL_ERROR),
            (_server_frame(ws.OP_PING, b"a", fin=False), ws.CLOSE_PROTOCOL_ERROR),
            (_server_frame(ws.OP_PING, b"a" * 126), ws.CLOSE_PROTOCOL_ERROR),
            (
                _server_frame(ws.OP_TEXT, b"a", fin=False) + _server_frame(ws.OP_TEXT, b"b"),
                ws.CLOSE_PROTOCOL_ERROR,
            ),
            (_server_frame(ws.OP_TEXT, b"\xff\xfe"), ws.CLOSE_INVALID_DATA),
        ],
    )
    def test_refuses_what_the_rfc_forbids(self, data: bytes, code: int) -> None:
        parser = ws.FrameParser()
        parser.feed(data)
        with pytest.raises(ws.ConnectionClosed) as e:
            _drain(parser)
        assert e.value.code == code

    def test_refuses_a_large_message_by_its_header_alone(self) -> None:
        parser = ws.FrameParser(max_message_bytes=1000)
        parser.feed(b"\x81\x7f" + struct.pack("!Q", 1 << 40))
        with pytest.raises(ws.ConnectionClosed) as e:
            parser.next_frame()
        assert e.value.code == ws.CLOSE_TOO_BIG

    def test_counts_all_fragments_towards_the_limit(self) -> None:
        parser = ws.FrameParser(max_message_bytes=1000)
        parser.feed(_server_frame(ws.OP_TEXT, b"a" * 600, fin=False))
        assert parser.next_frame() is None
        parser.feed(_server_frame(ws.OP_CONTINUATION, b"a" * 600))
        with pytest.raises(ws.ConnectionClosed) as e:
            parser.next_frame()
        assert e.value.code == ws.CLOSE_TOO_BIG


class TestHandshake:
    def test_refuses_a_line_break_in_the_origin(self) -> None:
        with pytest.raises(ValueError):
            ws.build_request("h", 1, key="k", origin="http://x\r\nEvil: 1")

    @pytest.mark.parametrize(
        "response",
        [
            b"HTTP/1.1 403 Forbidden\r\n\r\n",
            b"HTTP/1.1 101 OK\r\nSec-WebSocket-Accept: wrong\r\n\r\n",
            b"220 mail.example ESMTP\r\n\r\n",
            b"HTTP/1.1 101 OK\r\nX: " + b"a" * 40000 + b"\r\n\r\n",
            b"HTTP/1.1 101 OK\r\n",  # 途中で切れる
        ],
        ids=["refused", "wrong_accept", "not_http", "endless_header", "cut_short"],
    )
    async def test_a_server_that_is_not_a_websocket_is_an_error(self, response: bytes) -> None:
        async def nothing(_r: asyncio.StreamReader, _w: asyncio.StreamWriter) -> None:
            return

        async with _raw_server(nothing, response=response) as port:
            with pytest.raises(OSError):
                await _connect(port)

    async def test_a_silent_server_times_out(self) -> None:
        async def hang(_r: asyncio.StreamReader, _w: asyncio.StreamWriter) -> None:
            await asyncio.sleep(5)

        async with _raw_server(hang, response=b"") as port:
            with pytest.raises(asyncio.TimeoutError):
                await _connect(port, open_timeout=0.3)

    async def test_sends_the_origin(self) -> None:
        seen: list[str | None] = []

        async def handler(conn: ServerConnection) -> None:
            assert conn.request is not None
            seen.append(conn.request.headers.get("Origin"))

        async with _library_server(handler) as port:
            conn = await _connect(port, origin="http://example.test")
            await conn.close()
        assert seen == ["http://example.test"]


class TestWithLibraryServer:
    async def test_echoes_messages_of_every_size(self) -> None:
        async def echo(conn: ServerConnection) -> None:
            async for message in conn:
                await conn.send(message)

        async with _library_server(echo, max_size=None) as port:
            conn = await _connect(port)
            for text in ("", "地図", "a" * 125, "a" * 126, "a" * 65536, "地" * 2_000_000):
                await conn.send(text)
                assert await asyncio.wait_for(conn.recv(), 10) == text
            await conn.close()

    async def test_reads_fragments_and_binary(self) -> None:
        async def handler(conn: ServerConnection) -> None:
            await conn.send(["地", "図", "a" * 70000])
            await conn.send(b"\x00\xff")
            await conn.wait_closed()

        async with _library_server(handler) as port:
            conn = await _connect(port)
            assert await conn.recv() == "地図" + "a" * 70000
            assert await conn.recv() == b"\x00\xff"
            await conn.close()

    async def test_answers_a_ping_while_nobody_receives(self) -> None:
        answered = asyncio.Event()

        async def handler(conn: ServerConnection) -> None:
            await (await conn.ping())
            answered.set()
            await conn.wait_closed()

        async with _library_server(handler) as port:
            conn = await _connect(port)
            await asyncio.wait_for(answered.wait(), 5)
            await conn.close()

    async def test_close_tells_the_server_it_was_normal(self) -> None:
        codes: list[int | None] = []
        done = asyncio.Event()

        async def handler(conn: ServerConnection) -> None:
            await conn.wait_closed()
            codes.append(conn.close_code)
            done.set()

        async with _library_server(handler) as port:
            conn = await _connect(port)
            await conn.close()
            await conn.close()  # 2 度目は何もしない
            await asyncio.wait_for(done.wait(), 5)
            with pytest.raises(ws.ConnectionClosed):
                await conn.send("late")
        assert codes == [1000]

    async def test_close_does_not_wait_for_messages_nobody_reads(self) -> None:
        async def handler(conn: ServerConnection) -> None:
            with contextlib.suppress(LibraryConnectionClosed):
                while True:
                    await conn.send("a" * 1000)

        async with _library_server(handler) as port:
            conn = await _connect(port)
            await asyncio.sleep(0.2)
            await asyncio.wait_for(conn.close(), 4)

    async def test_delivers_what_arrived_before_the_close(self) -> None:
        async def handler(conn: ServerConnection) -> None:
            await conn.send("last words")
            await conn.close(4001, "あとで")

        async with _library_server(handler) as port:
            conn = await _connect(port)
            await asyncio.sleep(0.2)
            assert await conn.recv() == "last words"
            for _ in range(2):
                with pytest.raises(ws.ConnectionClosed) as e:
                    await conn.recv()
                assert (e.value.code, e.value.reason) == (4001, "あとで")
            with pytest.raises(ws.ConnectionClosed):
                await conn.send("x")
            await conn.close()

    async def test_iteration_ends_quietly_on_a_normal_close(self) -> None:
        async def handler(conn: ServerConnection) -> None:
            await conn.send("one")

        async with _library_server(handler) as port:
            conn = await _connect(port)
            assert [m async for m in conn] == ["one"]
            await conn.close()


class TestBadPeers:
    async def test_a_drop_without_close_wakes_the_receiver(self) -> None:
        async def drop(_r: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await asyncio.sleep(0.1)
            writer.transport.abort()

        async with _raw_server(drop) as port:
            conn = await _connect(port)
            with pytest.raises(ws.ConnectionClosed) as e:
                await asyncio.wait_for(conn.recv(), 5)
            assert e.value.code == ws.CLOSE_ABNORMAL
            await conn.close()

    async def test_a_drop_after_writing_is_not_reported_as_unsent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """書いたあとの切断を例外にすると、呼び出し側が同じ操作を送り直してしまう。"""
        received: list[bytes] = []

        async def read_one(reader: asyncio.StreamReader, _w: asyncio.StreamWriter) -> None:
            received.append(await reader.read(100))

        async def lost() -> None:
            raise ConnectionResetError("Connection lost")

        async with _raw_server(read_one) as port:
            conn = await _connect(port)
            monkeypatch.setattr(conn._writer, "drain", lost)
            await conn.send("run this once")
            with pytest.raises(ws.ConnectionClosed):
                await asyncio.wait_for(conn.recv(), 5)
            with pytest.raises(ws.ConnectionClosed):
                await conn.send("never written")
            await conn.close()
        assert len(received[0]) == 2 + 4 + len("run this once")

    async def test_a_bad_frame_closes_with_its_code(self) -> None:
        sent: list[bytes] = []

        async def bad(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            writer.write(_server_frame(ws.OP_TEXT, b"ok") + _server_frame(0x3, b"bad"))
            sent.append(await reader.readexactly(8))

        async with _raw_server(bad) as port:
            conn = await _connect(port)
            assert await conn.recv() == "ok"
            with pytest.raises(ws.ConnectionClosed) as e:
                await asyncio.wait_for(conn.recv(), 5)
            assert e.value.code == ws.CLOSE_PROTOCOL_ERROR
            await conn.close()
        assert sent[0][0] == 0x80 | ws.OP_CLOSE
        # strict= は Python 3.9 に無い（CI の 3.9 の job でも走る）
        code = bytes(a ^ b for a, b in zip(sent[0][6:8], sent[0][2:4]))  # noqa: B905
        assert struct.unpack("!H", code) == (ws.CLOSE_PROTOCOL_ERROR,)

    async def test_a_silent_peer_is_dropped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ws, "_PING_INTERVAL_SECONDS", 0.05)
        monkeypatch.setattr(ws, "_PING_TICK_SECONDS", 0.05)

        async def silent(_r: asyncio.StreamReader, _w: asyncio.StreamWriter) -> None:
            await asyncio.sleep(3)

        async with _raw_server(silent) as port:
            conn = await _connect(port)
            with pytest.raises(ws.ConnectionClosed) as e:
                await asyncio.wait_for(conn.recv(), 2)
            assert e.value.code == ws.CLOSE_KEEPALIVE_TIMEOUT
            await conn.close()

    async def test_a_peer_that_answers_pings_is_kept(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ws, "_PING_INTERVAL_SECONDS", 0.02)
        monkeypatch.setattr(ws, "_PING_TICK_SECONDS", 0.05)

        async def handler(conn: ServerConnection) -> None:
            await asyncio.sleep(1)
            await conn.send("still here")

        async with _library_server(handler, ping_interval=None) as port:
            conn = await _connect(port)
            assert await asyncio.wait_for(conn.recv(), 5) == "still here"
            await conn.close()

    async def test_close_does_not_hang_on_a_peer_that_never_answers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(ws, "_CLOSE_TIMEOUT_SECONDS", 0.2)

        async def silent(_r: asyncio.StreamReader, _w: asyncio.StreamWriter) -> None:
            await asyncio.sleep(3)

        async with _raw_server(silent) as port:
            conn = await _connect(port)
            await asyncio.wait_for(conn.close(), 2)
