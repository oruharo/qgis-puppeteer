"""`gateways/_mcp_server.py`（標準ライブラリだけの MCP サーバー）のテスト。

公式の SDK（``mcp``）と食い違わないこと（ADR-0008 D6）：

- 同じツールを SDK のサーバーに登録し、ツールの一覧が一致する
- 本物のプロセスを起こし、SDK の stdio クライアントからつなぐ

ほかに、値の確かめと、壊れた入力への答えを確かめる。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import subprocess
import sys
import types
import typing
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal, Union, get_args, get_origin

import anyio
import mcp.types as sdk_types
import pydantic
import pytest
from mcp import Client, MCPError, StdioServerParameters
from mcp.server.mcpserver import Context as SdkContext
from mcp.server.mcpserver import MCPServer as SdkServer
from qgis_puppeteer._version import __version__
from qgis_puppeteer.gateways import _mcp_server as server
from qgis_puppeteer.gateways.mcp import build_gateway
from qgis_puppeteer.hub_file import ENV_HUB_FILE

from tests.core._mcp_helpers import sdk_client

HINTS = server.ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
PACKAGE_DIR = Path(server.__file__).resolve().parent.parent


@asynccontextmanager
async def _no_state(_server: Any) -> AsyncIterator[dict[str, Any]]:
    yield {}


def _make_server(*functions: Any, lifespan: Any = _no_state) -> server.MCPServer:
    made = server.MCPServer(
        name="test",
        title="Test",
        version="1.2.3",
        website_url="https://example.test",
        description="d",
        instructions="i",
        lifespan=lifespan,
    )
    for fn in functions:
        made.tool(title=fn.__name__, annotations=HINTS)(fn)
    return made


# ============================================================
# SDK との一致
# ============================================================


def _to_sdk_type(tp: Any) -> Any:
    """型注釈の中の自前の Field / Context を、SDK（pydantic）のものにする。"""
    if tp is server.Context:
        return SdkContext
    origin, args = get_origin(tp), get_args(tp)
    if origin is Annotated:
        infos = [
            pydantic.Field(
                **{k: v for k, v in vars(a).items() if v is not None}  # type: ignore[arg-type]
            )
            if isinstance(a, server.Field)
            else a
            for a in args[1:]
        ]
        return Annotated[(_to_sdk_type(args[0]), *infos)]
    if origin in (Union, types.UnionType):
        return Union[tuple(_to_sdk_type(a) for a in args)]  # noqa: UP007 - 数が決まらない
    return tp


def _register_on_sdk(sdk: SdkServer, fn: Any, title: str, hints: server.ToolAnnotations) -> None:
    resolved = {
        k: _to_sdk_type(v) for k, v in typing.get_type_hints(fn, include_extras=True).items()
    }

    async def copy(**_kwargs: Any) -> str:
        return ""

    copy.__name__, copy.__doc__ = fn.__name__, fn.__doc__
    copy.__annotations__ = {**resolved, "return": str}
    signature = inspect.signature(fn)
    copy.__signature__ = signature.replace(  # type: ignore[attr-defined]
        parameters=[p.replace(annotation=resolved[n]) for n, p in signature.parameters.items()],
        return_annotation=str,
    )
    annotations = sdk_types.ToolAnnotations(**vars(hints))
    sdk.tool(title=title, annotations=annotations, structured_output=False)(copy)


def test_the_tool_list_is_what_the_sdk_would_send(monkeypatch: pytest.MonkeyPatch) -> None:
    """gateway の全ツールの名前・説明・schema・annotations が、SDK で作ったものと同じ。"""
    sdk = SdkServer(name="sdk")
    original = server.MCPServer.tool

    def tool(self: server.MCPServer, *, title: str, annotations: Any) -> Any:
        ours = original(self, title=title, annotations=annotations)

        def register(fn: Any) -> Any:
            _register_on_sdk(sdk, fn, title, annotations)
            return ours(fn)

        return register

    monkeypatch.setattr(server.MCPServer, "tool", tool)
    gateway = build_gateway(lifespan=_no_state)

    async def listed(client: Client) -> list[dict[str, Any]]:
        async with client:
            tools = (await client.list_tools()).tools
        return [t.model_dump(by_alias=True, exclude_none=True) for t in tools]

    async def run() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return await listed(sdk_client(gateway)), await listed(Client(sdk))

    ours, theirs = asyncio.run(run())
    assert len(ours) > 30
    assert [t["name"] for t in ours] == [t["name"] for t in theirs]
    for mine, reference in zip(ours, theirs, strict=True):
        # 違うのは 1 つだけ：SDK は知らない引数を黙って捨てるが、こちらは断る。捨てると、
        # 頼まれたのと違う動きをしたのに「成功」と返してしまう
        assert mine["inputSchema"].pop("additionalProperties") is False
        assert "additionalProperties" not in reference["inputSchema"]
        # SDK は、docstring の字下げを残す
        reference["description"] = inspect.cleandoc(reference["description"])
        assert mine == reference, mine["name"]


@pytest.mark.parametrize("version", server.PROTOCOL_VERSIONS)
def test_speaks_every_version_it_claims(version: str) -> None:
    async def run() -> dict[str, Any]:
        return await _make_server().handle(
            "initialize", {"protocolVersion": version}, server.Context(None)
        )

    result = asyncio.run(run())
    assert result["protocolVersion"] == version
    # SDK の型で読める（serverInfo の必須の欄など）
    parsed = sdk_types.InitializeResult.model_validate(result)
    assert (parsed.server_info.name, parsed.server_info.version) == ("test", "1.2.3")


def test_offers_its_newest_version_to_an_unknown_one() -> None:
    result = asyncio.run(
        _make_server().handle("initialize", {"protocolVersion": "2099-01-01"}, server.Context(None))
    )
    assert result["protocolVersion"] == server.PROTOCOL_VERSIONS[-1]


# ============================================================
# ツールの呼び出し（SDK のクライアントから）
# ============================================================


async def add(ctx: server.Context, a: int, b: int = 10) -> str:
    """足す。"""
    return f"{ctx.state['prefix']}{a + b}"


async def picture() -> server.CallToolResult:
    """画像。"""
    return server.CallToolResult(
        [server.TextContent("caption"), server.ImageContent(data="AAAA", mime_type="image/png")]
    )


async def broken() -> str:
    """落ちる。"""
    raise RuntimeError("boom")


def _call(made: server.MCPServer, name: str, arguments: dict[str, Any]) -> Any:
    async def run() -> Any:
        async with sdk_client(made) as client:
            return await client.call_tool(name, arguments)

    return asyncio.run(run())


@asynccontextmanager
async def _prefix_state(_server: Any) -> AsyncIterator[dict[str, Any]]:
    yield {"prefix": "合計 "}


class TestCalls:
    def test_gets_the_shared_state_and_the_defaults(self) -> None:
        result = _call(_make_server(add, lifespan=_prefix_state), "add", {"a": 1})
        assert not result.is_error
        assert result.content[0].text == "合計 11"

    def test_returns_an_image(self) -> None:
        result = _call(_make_server(picture), "picture", {})
        text, image = result.content
        assert text.text == "caption"
        assert (image.type, image.data, image.mime_type) == ("image", "AAAA", "image/png")

    def test_bad_arguments_are_a_tool_error_the_model_can_read(self) -> None:
        result = _call(_make_server(add, lifespan=_prefix_state), "add", {"b": "x"})
        assert result.is_error
        assert "a: required" in result.content[0].text
        assert "b: expected an integer, got 'x'" in result.content[0].text

    def test_an_unknown_tool_is_a_tool_error(self) -> None:
        result = _call(_make_server(), "nope", {})
        assert result.is_error
        assert "nope" in result.content[0].text

    def test_an_exception_is_answered(self) -> None:
        async def run() -> None:
            async with sdk_client(_make_server(broken)) as client:
                with pytest.raises(MCPError, match="RuntimeError: boom"):
                    await client.call_tool("broken", {})

        asyncio.run(run())

    def test_a_long_call_says_that_it_is_still_running(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """自分の時間切れで先に切るクライアントのため。頼まれたときだけ送る。"""
        monkeypatch.setattr(server, "_PROGRESS_SECONDS", 0.05)
        heard: list[float] = []

        async def slow() -> str:
            """遅い。"""
            await asyncio.sleep(0.3)
            return "done"

        async def note(progress: float, total: Any, message: Any) -> None:  # noqa: ARG001
            heard.append(progress)

        async def run() -> None:
            async with sdk_client(_make_server(slow)) as client:
                await client.call_tool("slow", {}, progress_callback=note)
                count = len(heard)
                await client.call_tool("slow", {})
                assert len(heard) == count >= 2

        asyncio.run(run())
        assert heard == sorted(set(heard))

    def test_calls_run_side_by_side_and_can_be_cancelled(self) -> None:
        events: list[str] = []

        async def slow() -> str:
            """遅い。"""
            events.append("slow started")
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                events.append("slow cancelled")
                raise
            return "never"

        async def quick() -> str:
            """速い。"""
            return "quick"

        async def run() -> str:
            async with sdk_client(_make_server(slow, quick)) as client:
                with anyio.move_on_after(0.3):
                    await client.call_tool("slow", {})
                result = await client.call_tool("quick", {})
                await asyncio.sleep(0.1)
                return result.content[0].text  # type: ignore[union-attr]

        assert asyncio.run(run()) == "quick"
        assert events == ["slow started", "slow cancelled"]


# ============================================================
# 値の確かめ
# ============================================================

_LIMITED = Annotated[float | None, server.Field(description="秒", gt=0, le=60)]


class TestConvert:
    @pytest.mark.parametrize(
        ("tp", "value", "expected"),
        [
            (str, "5", "5"),
            (int, 5, 5),
            (int, "5", 5),
            (int, 5.0, 5),
            (float, 5, 5.0),
            (float, "1.5", 1.5),
            (bool, "true", True),
            (bool, False, False),
            (Any, {"x": [1]}, {"x": [1]}),
            (Any, "[1]", "[1]"),
            (int | None, None, None),
            (int | None, "null", None),
            (str | None, "null", "null"),
            (str | int, "5", "5"),  # 文字列のまま。数に直さない
            (str | int, 5, 5),
            (bool | int | float | str, 1.5, 1.5),
            (bool | int | float | str, "1", "1"),
            (Literal["a", "b"], "b", "b"),
            (Literal["canvas"] | dict[str, Any], {"role": "x"}, {"role": "x"}),
            (Literal["canvas"] | dict[str, Any], '{"role": "x"}', {"role": "x"}),
            (list[str], '["a", "b"]', ["a", "b"]),
            (list[str | int] | None, ["a", 1], ["a", 1]),
            (list[float], [1, "2"], [1.0, 2.0]),
            (_LIMITED, 60, 60.0),
            (_LIMITED, None, None),
        ],
    )
    def test_accepts(self, tp: Any, value: Any, expected: Any) -> None:
        got = server.convert(tp, value, "x")
        assert got == expected
        assert type(got) is type(expected)

    @pytest.mark.parametrize(
        ("tp", "value"),
        [
            (str, 5),
            (int, True),
            (int, 1.5),
            (int, "1.5"),
            (int, float("inf")),
            (int, None),
            (float, "abc"),
            (bool, 1),
            (bool, "maybe"),
            (Literal["a", "b"], "c"),
            (Literal[1, 2], True),
            (list[str], "abc"),
            (list[int], [1, "x"]),
            (dict[str, Any], [1]),
            (dict[str, Any], "[1]"),
            (_LIMITED, 0),
            (_LIMITED, 61),
            (_LIMITED, float("nan")),
        ],
    )
    def test_refuses(self, tp: Any, value: Any) -> None:
        with pytest.raises(ValueError, match="^x"):
            server.convert(tp, value, "x")

    def test_names_the_place_inside_a_list(self) -> None:
        with pytest.raises(ValueError, match=r"^x\[1\]: expected an integer, got 'x'"):
            server.convert(list[int], [1, "x"], "x")

    def test_an_unsupported_type_fails_at_registration(self) -> None:
        async def tool(when: set[int]) -> str:
            """x"""
            return ""

        with pytest.raises(TypeError, match="unsupported tool argument type"):
            _make_server(tool)


# ============================================================
# 壊れた入力
# ============================================================


def _exchange(made: server.MCPServer, *lines: bytes) -> list[dict[str, Any]]:
    async def run() -> list[dict[str, Any]]:
        incoming = iter(lines)
        sent: list[bytes] = []

        async def receive() -> bytes | None:
            return next(incoming, None)

        await made.serve(receive, sent.append)
        return [json.loads(line) for line in sent]

    return asyncio.run(run())


class TestBadInput:
    @pytest.mark.parametrize(
        ("line", "request_id", "code"),
        [
            (b"{not json", None, -32700),
            (b"\xff\xfe", None, -32700),
            (b"[" * 100_000, None, -32700),
            (b"[]", None, -32600),
            (b'{"jsonrpc":"2.0","id":1}', None, -32600),
            (b'{"jsonrpc":"2.0","id":{},"method":"ping"}', None, -32600),
            (b'{"jsonrpc":"2.0","id":true,"method":"ping"}', None, -32600),
            (b'{"jsonrpc":"2.0","id":1,"method":"ping","params":[]}', 1, -32602),
            (b'{"jsonrpc":"2.0","id":"a","method":"tools/call","params":{}}', "a", -32602),
            (
                b'{"jsonrpc":"2.0","id":2,"method":"tools/call",'
                b'"params":{"name":"x","arguments":[1]}}',
                2,
                -32602,
            ),
            (b'{"jsonrpc":"2.0","id":3,"method":"server/discover"}', 3, -32601),
        ],
        ids=range(11),
    )
    def test_is_answered_and_the_server_goes_on(
        self, line: bytes, request_id: Any, code: int
    ) -> None:
        ping = b'{"jsonrpc":"2.0","id":99,"method":"ping"}\n'
        replies = {r["id"]: r for r in _exchange(_make_server(), line, b"\n", ping)}
        assert replies[request_id]["error"]["code"] == code
        assert replies[99]["result"] == {}

    def test_notifications_and_replies_are_not_answered(self) -> None:
        assert (
            _exchange(
                _make_server(),
                b'{"jsonrpc":"2.0","method":"notifications/initialized"}',
                b'{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":[]}}',
                b'{"jsonrpc":"2.0","id":1,"result":{}}',
            )
            == []
        )

    def test_answers_what_it_received_before_the_end_of_input(self) -> None:
        async def later() -> str:
            """少し後。"""
            await asyncio.sleep(0.2)
            return "done"

        call = b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"later"}}'
        [reply] = _exchange(_make_server(later), call)
        assert reply["result"]["content"][0]["text"] == "done"

    def test_half_a_surrogate_is_replaced_rather_than_lost(self) -> None:
        async def odd() -> str:
            """壊れた文字。"""
            return "a\ud800b"

        call = b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"odd"}}'
        [reply] = _exchange(_make_server(odd), call)
        assert reply["result"]["content"][0]["text"] == "a?b"


# ============================================================
# 本物のプロセス
# ============================================================

# 開発用の環境にあるパッケージを隠し、QGIS の Python と同じ条件で bootstrap を走らせる
_WITHOUT_PACKAGES = """
import runpy, sys
for name in ("mcp", "pydantic", "websockets", "anyio"):
    sys.modules[name] = None
sys.path = [p for p in sys.path if "site-packages" not in p]
runpy.run_path(sys.argv[1], run_name="__main__")
"""


def _gateway_process(tmp_path: Path) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-I", "-c", _WITHOUT_PACKAGES, str(PACKAGE_DIR / "_mcp_bootstrap.py")],
        env={
            ENV_HUB_FILE: str(tmp_path / "no-hub.json"),
            "QPUPPETEER_GATEWAY_LOG": str(tmp_path / "gateway.log"),
        },
        cwd=tmp_path,
    )


def test_the_gateway_process_needs_no_package(tmp_path: Path) -> None:
    async def run() -> tuple[str, int, Any]:
        async with Client(_gateway_process(tmp_path)) as client:
            tools = (await client.list_tools()).tools
            result = await client.call_tool("qgis_list_layers", {})
            return client.server_info.version, len(tools), result

    version, count, result = asyncio.run(run())
    assert version.startswith(__version__)
    assert count > 30
    assert result.is_error
    assert json.loads(result.content[0].text)["error"]["code"] == "hub_unreachable"


@pytest.mark.parametrize("close", ["stdin", "stdout"])
def test_the_gateway_process_ends_when_the_client_goes_away(tmp_path: Path, close: str) -> None:
    parameters = _gateway_process(tmp_path)
    process = subprocess.Popen(
        [parameters.command, *parameters.args],
        env={**os.environ, **(parameters.env or {})},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdin and process.stdout and process.stderr
    try:
        ping = b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
        process.stdin.write(ping)
        process.stdin.flush()
        assert json.loads(process.stdout.readline())["result"] == {}
        getattr(process, close).close()
        if close == "stdout":  # 次に答えようとした所で気づく
            process.stdin.write(ping)
            process.stdin.flush()
        assert process.wait(timeout=10) == 0
        assert b"Fatal" not in process.stderr.read()
    finally:
        process.kill()
        process.wait()
