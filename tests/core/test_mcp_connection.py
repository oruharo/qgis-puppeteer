"""MCP gateway が Hub への接続を 1 つだけ持ち、並行の呼び出しで正しく分け合うか。

接続は偽物で、gateway の側（``GatewayContext`` と ``_with_client``）は本物。公式の SDK を
使わないので、CI の Python 3.9 の job でも走る。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from qgis_puppeteer.client import NotConnectedError, RequestNotSentError
from qgis_puppeteer.gateways import connection, recording
from qgis_puppeteer.gateways._mcp_server import Context, _Session
from qgis_puppeteer.gateways.connection import GatewayContext
from qgis_puppeteer.gateways.mcp import build_gateway

SERVER = build_gateway()


class _Hub:
    """偽の接続を作る側。作った接続を ``made`` に残す。"""

    def __init__(self) -> None:
        self.made: list[_Connection] = []
        self.refuse: list[BaseException] = []
        self.connect_s = 0.02


class _Connection:
    """``AutomationClient`` の代わり。切れると、応答を待っている呼び出しも失敗する。"""

    address = "127.0.0.1:1"
    hub_package_version = "0"

    def __init__(self, hub: _Hub) -> None:
        self.hub = hub
        self.lost = False
        self.closed = False
        self.sent: list[str] = []
        self.waiting: dict[str, asyncio.Future[Any]] = {}
        hub.made.append(self)

    async def connect(self) -> None:
        await asyncio.sleep(self.hub.connect_s)
        if self.hub.refuse:
            raise self.hub.refuse.pop(0)

    async def close(self) -> None:
        self.closed = True
        self.drop("client closed")
        await asyncio.sleep(0.01)

    def drop(self, reason: str) -> None:
        self.lost = True
        for future in self.waiting.values():
            if not future.done():
                future.set_exception(NotConnectedError(reason))

    async def call(
        self, command: str, params: dict[str, Any], *, instance: Any = None, timeout_ms: Any = None
    ) -> Any:
        if self.lost:
            raise RequestNotSentError("connection to the Hub was lost")
        self.sent.append(command)
        self.waiting[command] = asyncio.get_running_loop().create_future()
        return await self.waiting[command]

    def answer(self, command: str) -> None:
        self.waiting[command].set_result({"success": True, "command": command})

    def fail(self, command: str, exc: BaseException) -> None:
        self.waiting[command].set_exception(exc)


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> _Hub:
    made = _Hub()
    monkeypatch.setattr(connection, "AutomationClient", lambda **_kwargs: _Connection(made))
    return made


def _context() -> GatewayContext:
    return GatewayContext(hub_file=Path("no-such-hub.json"))


def _start(ctx: GatewayContext, tool: str, **arguments: Any) -> asyncio.Task[Any]:
    params = {"name": tool, "arguments": arguments}
    # 壊れたときに、テストが止まったままにならないようにする
    handled = asyncio.wait_for(SERVER.handle("tools/call", params, Context(ctx)), 5)
    return asyncio.ensure_future(handled)


async def _until(condition: Callable[[], Any]) -> None:
    for _ in range(500):
        if condition():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("the condition was not met")


def _text(result: dict[str, Any]) -> str:
    return result["content"][0]["text"]


def _code(result: dict[str, Any]) -> str:
    assert result["isError"], result
    return json.loads(_text(result))["error"]["code"]


# ============================================================
# つなぐのは 1 回だけ
# ============================================================


async def test_calls_at_once_share_one_connection(hub: _Hub) -> None:
    ctx = _context()
    tools = ["qgis_list_layers", "qgis_get_canvas_extent", "qgis_get_whitelist"]
    calls = [_start(ctx, tool) for tool in tools]
    await _until(lambda: hub.made and len(hub.made[0].sent) == 3)
    for tool in tools:
        hub.made[0].answer(tool)
    results = await asyncio.gather(*calls)
    assert [r["isError"] for r in results] == [False] * 3
    assert len(hub.made) == 1
    await ctx.close()
    assert hub.made[0].closed


async def test_a_failed_attempt_is_shared_and_the_next_call_tries_again(hub: _Hub) -> None:
    """順番に 1 つずつつなぎ直すと、あとの呼び出しほど長く待つ。"""
    ctx = _context()
    hub.refuse = [ConnectionRefusedError("no Hub")]
    results = await asyncio.gather(*(_start(ctx, "qgis_list_layers") for _ in range(3)))
    assert [_code(r) for r in results] == ["hub_unreachable"] * 3
    assert len(hub.made) == 1
    again = _start(ctx, "qgis_list_layers")
    await _until(lambda: len(hub.made) == 2 and hub.made[1].sent)
    hub.made[1].answer("qgis_list_layers")
    assert not (await again)["isError"]


async def test_cancelling_the_call_that_connects_leaves_the_others_connected(hub: _Hub) -> None:
    ctx = _context()
    first, second = _start(ctx, "qgis_list_layers"), _start(ctx, "qgis_get_whitelist")
    await _until(lambda: hub.made)
    first.cancel()
    await _until(lambda: hub.made[0].sent)
    hub.made[0].answer("qgis_get_whitelist")
    assert not (await second)["isError"]
    with pytest.raises(asyncio.CancelledError):
        await first
    assert len(hub.made) == 1


async def test_closing_while_connecting_leaves_no_connection(hub: _Hub) -> None:
    ctx = _context()
    call = _start(ctx, "qgis_list_layers")
    await _until(lambda: hub.made)
    await ctx.close()
    assert _code(await call) == "hub_unreachable"
    assert ctx.client is None
    # 終わったあとの呼び出しは、閉じる相手のいない接続を作らない
    assert _code(await _start(ctx, "qgis_list_layers")) == "hub_unreachable"
    assert len(hub.made) == 1


# ============================================================
# 捨てるのは、切れた接続だけ
# ============================================================


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (asyncio.TimeoutError(), "request_timeout"),
        (
            UnicodeEncodeError("utf-8", "x", 0, 1, "surrogates not allowed"),
            "gateway_internal_error",
        ),
        (TypeError("not JSON serializable"), "gateway_internal_error"),
        (PermissionError("something else"), "connection_lost"),
    ],
)
async def test_one_failure_does_not_take_the_others_result(
    hub: _Hub, exc: BaseException, code: str
) -> None:
    ctx = _context()
    slow, failing = _start(ctx, "qgis_render_map"), _start(ctx, "qgis_list_layers")
    await _until(lambda: hub.made and len(hub.made[0].sent) == 2)
    hub.made[0].fail("qgis_list_layers", exc)
    assert _code(await failing) == code
    hub.made[0].answer("qgis_render_map")
    assert not (await slow)["isError"]
    assert len(hub.made) == 1
    assert not hub.made[0].closed


async def test_a_late_failure_does_not_close_the_new_connection(hub: _Hub) -> None:
    """Hub が入れ替わった。古い接続の失敗に遅れて気付いても、張り直した接続は使い続ける。"""
    ctx = _context()
    old = await ctx.get_client()
    hub.made[0].drop("the Hub restarted")
    new = _start(ctx, "qgis_click_widget", selector={"object_name": "ok"})
    await _until(lambda: len(hub.made) == 2 and hub.made[1].sent)
    await ctx.reset_client(old)
    hub.made[1].answer("qgis_click_widget")
    assert not (await new)["isError"]
    assert ctx.client is hub.made[1]
    assert not hub.made[1].closed
    assert hub.made[0].closed


async def test_calls_that_lose_the_hub_together_connect_again_once(hub: _Hub) -> None:
    ctx = _context()
    await ctx.get_client()
    hub.made[0].drop("the Hub restarted")
    calls = [_start(ctx, t) for t in ("qgis_list_layers", "qgis_get_whitelist")]
    await _until(lambda: len(hub.made) == 2 and len(hub.made[1].sent) == 2)
    for command in list(hub.made[1].sent):
        hub.made[1].answer(command)
    assert [r["isError"] for r in await asyncio.gather(*calls)] == [False, False]
    assert len(hub.made) == 2


async def test_a_call_cut_off_after_sending_is_not_sent_again(hub: _Hub) -> None:
    ctx = _context()
    call = _start(ctx, "qgis_execute_python", code="x")
    await _until(lambda: hub.made and hub.made[0].sent)
    hub.made[0].drop("the Hub restarted")
    assert _code(await call) == "connection_lost"
    assert len(hub.made) == 1
    assert ctx.client is None


# ============================================================
# 片方だけの文字
# ============================================================


@pytest.mark.parametrize(
    "arguments",
    [
        {"selector": {"object_name": "a"}, "value": "cut \ud83d"},
        {"selector": {"text": "\ude00"}, "value": "x"},
        {"selector": {"\ud83d": 1}, "value": "x"},
        {"selector": {"object_name": "a"}, "value": [{"path": ["a", "\ud83d"]}]},
        {"selector": '{"text": "\\ud83d"}', "value": "x"},  # 文字列で来た JSON の中
        {"selector": {"object_name": "a"}, "value": "x", "instance": "\ud83d"},
    ],
)
async def test_half_a_character_is_refused_before_anything_is_sent(
    hub: _Hub, arguments: dict[str, Any]
) -> None:
    result = await _start(_context(), "qgis_fill", **arguments)
    assert result["isError"]
    assert "half of a character" in _text(result)
    assert hub.made == []


async def test_whole_emoji_are_sent(hub: _Hub) -> None:
    call = _start(_context(), "qgis_fill", selector={"text": "😀"}, value="\U0001f600")
    await _until(lambda: hub.made and hub.made[0].sent)
    hub.made[0].answer("qgis_fill")
    assert not (await call)["isError"]


# ============================================================
# 取り消し
# ============================================================


async def test_a_cancelled_call_is_recorded_and_not_answered(hub: _Hub, tmp_path: Path) -> None:
    ctx = _context()
    ctx.recorder = recording.McpRecorder(tmp_path)
    path = Path(ctx.recorder.start("r")["path"])
    received: asyncio.Queue[bytes | None] = asyncio.Queue()
    sent: list[bytes] = []
    session = asyncio.ensure_future(_Session(SERVER, Context(ctx), sent.append).run(received.get))

    def put(message: dict[str, Any]) -> None:
        received.put_nowait(json.dumps({"jsonrpc": "2.0", **message}).encode())

    arguments = {"text": "s3cret", "target": {"object_name": "password"}}
    params = {"name": "qgis_press_key", "arguments": arguments}
    put({"id": 7, "method": "tools/call", "params": params})
    await _until(lambda: hub.made and hub.made[0].sent)
    put({"method": "notifications/cancelled", "params": {"requestId": 7}})
    received.put_nowait(None)
    await session
    ctx.recorder.stop()

    assert sent == []
    written = path.read_text("utf-8")
    [line] = [json.loads(raw) for raw in written.splitlines()]
    assert line["command"] == "qgis_press_key"
    error = json.loads(line["error"]["message"])["error"]
    assert error["code"] == "cancelled"
    assert "may have run" in error["message"]
    # 打った先がパスワード欄だったかは分からないので、文字は残さない
    assert "s3cret" not in written
    # ほかの呼び出しの接続は、そのまま使える
    assert ctx.client is hub.made[0]
    assert not hub.made[0].closed


def test_a_result_with_half_a_character_is_recorded(tmp_path: Path) -> None:
    recorder = recording.McpRecorder(tmp_path)
    path = Path(recorder.start("r")["path"])
    recorder.record(
        command="qgis_list_layers",
        params={},
        result=json.dumps({"name": "\ud83d"}, ensure_ascii=False),
        is_error=False,
        instance=None,
        duration_ms=1.0,
    )
    recorder.stop()
    [line] = [json.loads(raw) for raw in path.read_text("utf-8").splitlines()]
    assert line["result"] == {"name": "\ud83d"}
