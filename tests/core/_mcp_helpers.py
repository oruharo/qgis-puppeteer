"""gateway に、公式の SDK（``mcp``）のクライアントからつなぐテスト用の道具。

SDK の型の付いたメッセージを、本物の stdio と同じ 1 行 1 メッセージの JSON にして
`MCPServer.serve` とやりとりする。プロセスを起こさないだけで、通信の中身は本物と同じ。
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio
from mcp import Client
from mcp.shared.memory import create_client_server_memory_streams
from mcp.shared.message import SessionMessage
from mcp.types import jsonrpc_message_adapter
from qgis_puppeteer.gateways._mcp_server import MCPServer


@asynccontextmanager
async def _transport(server: MCPServer) -> AsyncIterator[Any]:
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        from_client, to_client = server_streams
        outgoing: asyncio.Queue[bytes | None] = asyncio.Queue()

        async def receive() -> bytes | None:
            try:
                item = await from_client.receive()
            except (anyio.EndOfStream, anyio.ClosedResourceError):
                return None
            assert isinstance(item, SessionMessage)
            text = item.message.model_dump_json(by_alias=True, exclude_none=True)
            return text.encode("utf-8")

        async def forward() -> None:
            while (line := await outgoing.get()) is not None:
                message = jsonrpc_message_adapter.validate_json(line)
                with contextlib.suppress(anyio.BrokenResourceError, anyio.ClosedResourceError):
                    await to_client.send(SessionMessage(message))

        serving = asyncio.create_task(server.serve(receive, outgoing.put_nowait))
        forwarding = asyncio.create_task(forward())
        try:
            yield client_streams
        finally:
            await client_streams[1].aclose()
            await serving
            outgoing.put_nowait(None)
            await forwarding


def sdk_client(server: MCPServer) -> Client:
    """``server`` につながる、公式の SDK のクライアント。"""
    return Client(_transport(server))
