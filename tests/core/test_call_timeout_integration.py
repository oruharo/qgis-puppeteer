"""30 秒を超える処理の結果を受け取れるか。Hub と、遅い偽の Worker で確かめる。

待つ時間は、client が ``timeout_ms`` を Hub に渡し、Hub がその時間で切る。client は
それより少し長く待つ。Worker は受け取ったときに期限を見るだけで、途中では止めない。
既定の 30 秒をそのまま待つと遅いので、既定を 0.5 秒にした client を使う。

本物の Hub は PyQt が要る。無い環境でも client と gateway の側を見られるように、同じ
時間切れをする偽の Hub でも流す。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from pytest_qgis_puppeteer.automation_client import E2EAutomationClient
from qgis_puppeteer.client import AutomationClient, RequestError
from qgis_puppeteer.gateways.connection import GatewayContext
from qgis_puppeteer.gateways.mcp import build_gateway

from tests.core import test_client
from tests.core._handshake_helpers import register_raw
from tests.core._mcp_helpers import sdk_client

_HAS_QT = any(importlib.util.find_spec(name) for name in ("PyQt5", "PyQt6"))

pytestmark = pytest.mark.parametrize(
    "hub",
    [
        "fake",
        pytest.param(
            "real",
            marks=[
                pytest.mark.integration,
                pytest.mark.skipif(not _HAS_QT, reason="the Hub needs PyQt"),
            ],
        ),
    ],
)

DEFAULT_S = 0.5
WORK_S = 1.5


class _TimingHub(test_client.FakeHub):
    """転送し、``timeout_ms`` が過ぎたら本物と同じく ``instance_timeout`` を返す偽の Hub。"""

    async def _handle(self, ws: Any, data: dict[str, Any]) -> None:
        await super()._handle(ws, data)
        if data["type"] == "request":
            self._expiry = asyncio.create_task(self._expire(ws, data))

    async def _expire(self, ws: Any, data: dict[str, Any]) -> None:
        await asyncio.sleep(data["timeout_ms"] / 1000)
        if self.inflight.pop(data["id"], None) is not None:
            error = {"code": "instance_timeout", "message": "QGIS did not reply"}
            await ws.send(
                json.dumps({"type": "response", "id": data["id"], "ok": False, "error": error})
            )


@asynccontextmanager
async def _hub_with_slow_worker(hub: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """Hub を立て、届いた要求に ``WORK_S`` 秒かけて答える Worker をつなぐ。"""
    if hub == "fake":
        monkeypatch.setattr(test_client, "FakeHub", _TimingHub)
        async with test_client.fake_hub_server() as (_, url), _slow_worker(url):
            yield
    else:
        from tests.core.test_integration_hub_client import _get_free_port, _hub_subprocess

        port = _get_free_port()
        with _hub_subprocess(port):
            async with _slow_worker(f"ws://127.0.0.1:{port}"):
                yield


@asynccontextmanager
async def _slow_worker(url: str) -> AsyncIterator[None]:
    ws, ack = await register_raw(url, id="w", role="worker", pid=1, label="slow")
    assert ack["ok"] is True, ack

    async def answer() -> None:
        async for raw in ws:
            request = json.loads(raw)
            if request["type"] == "request":
                await asyncio.sleep(WORK_S)
                result = {"success": True, "result_set": True, "result": 42}
                await ws.send(
                    json.dumps(
                        {"type": "response", "id": request["id"], "ok": True, "result": result}
                    )
                )

    task = asyncio.create_task(answer())
    try:
        yield
    finally:
        task.cancel()
        await ws.close()


def test_mcp_gets_the_result_when_told_to_wait_longer(
    hub: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    @asynccontextmanager
    async def lifespan(_server: Any) -> AsyncIterator[GatewayContext]:
        async with AutomationClient(request_timeout_s=DEFAULT_S) as client:
            yield GatewayContext(client=client)

    async def run() -> list[dict[str, Any]]:
        async with (
            _hub_with_slow_worker(hub, monkeypatch),
            sdk_client(build_gateway(lifespan=lifespan)) as session,
        ):
            results = [
                await session.call_tool("qgis_execute_python", {"code": "x", **args})
                for args in ({}, {"timeout_s": 20})
            ]
            return [json.loads(r.content[0].text) for r in results]  # type: ignore[union-attr]

    too_short, long_enough = asyncio.run(run())
    assert too_short["error"]["code"] == "instance_timeout"
    assert long_enough["result"] == 42


def test_pytest_gets_the_result_when_told_to_wait_longer(
    hub: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def use_client() -> None:
        qgis = E2EAutomationClient()
        qgis.connect()
        try:
            assert qgis._client is not None
            qgis._client._request_timeout = DEFAULT_S
            with pytest.raises(RequestError, match="instance_timeout"):
                qgis.execute_python("x")
            assert qgis.execute_python("x", timeout_s=20) == 42
        finally:
            qgis.close()

    async def run() -> None:
        async with _hub_with_slow_worker(hub, monkeypatch):
            await asyncio.to_thread(use_client)

    asyncio.run(run())
