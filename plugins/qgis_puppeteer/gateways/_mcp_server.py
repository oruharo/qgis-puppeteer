"""標準ライブラリだけで書いた MCP サーバー（stdio・ツールだけ）。

公式の SDK（``mcp``）は QGIS の Python に無く、プラグインにも同梱できない。gateway を
QGIS プラグインだけで動かすために、使う分だけをここに持つ（ADR-0008 D1）。

- ``initialize`` / ``ping`` / ``tools/list`` / ``tools/call`` / 取り消しの通知
- 関数の型注釈と ``Field`` の説明から、引数の schema を作る。呼ばれたら値を確かめる
- 結果は文字と画像

対応するのは ``initialize`` で始まる版だけ（``PROTOCOL_VERSIONS``）。始まり方の違う版で
話しかけられたら「知らない method」と答え、クライアントに古い方式へ切り替えてもらう。

公式の SDK と食い違わないことは、テストで確かめる（``tests/test_mcp_server.py``）。
"""

from __future__ import annotations

import asyncio
import inspect
import io
import json
import logging
import re
import sys
import threading
import types
import typing
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import IO, Annotated, Any, Literal, TypeVar, Union, get_args, get_origin

logger = logging.getLogger("qgis_puppeteer.gateways.mcp_server")

PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")

_PARSE_ERROR = -32700
_INVALID_REQUEST = -32600
_METHOD_NOT_FOUND = -32601
_INVALID_PARAMS = -32602
_INTERNAL_ERROR = -32603

# クライアントが stdin を閉じたあと、受け取り済みの要求に答え終わるのを待つ時間
_DRAIN_TIMEOUT_SECONDS = 2.0
# 頼まれた要求に、まだ動いていると知らせる間隔
_PROGRESS_SECONDS = 10.0


# ============================================================
# ツールの結果・注釈
# ============================================================


@dataclass(frozen=True)
class TextContent:
    text: str
    type: str = "text"

    def to_json(self) -> dict[str, Any]:
        return {"type": self.type, "text": self.text}


@dataclass(frozen=True)
class ImageContent:
    data: str
    """base64 の文字列。"""
    mime_type: str
    type: str = "image"

    def to_json(self) -> dict[str, Any]:
        return {"type": self.type, "data": self.data, "mimeType": self.mime_type}


@dataclass(frozen=True)
class CallToolResult:
    content: list[TextContent | ImageContent]
    is_error: bool = False

    def to_json(self) -> dict[str, Any]:
        return {"content": [c.to_json() for c in self.content], "isError": self.is_error}


@dataclass(frozen=True)
class ToolAnnotations:
    """ツールの hint（保証ではない）。"""

    read_only_hint: bool
    destructive_hint: bool
    idempotent_hint: bool
    open_world_hint: bool

    def to_json(self) -> dict[str, Any]:
        return {
            "readOnlyHint": self.read_only_hint,
            "destructiveHint": self.destructive_hint,
            "idempotentHint": self.idempotent_hint,
            "openWorldHint": self.open_world_hint,
        }


@dataclass(frozen=True)
class Context:
    """ツールの関数に渡す、サーバーの共有状態（``lifespan`` が返したもの）。"""

    state: Any


# ============================================================
# 引数の schema と値の確かめ
# ============================================================


@dataclass(frozen=True)
class Field:
    """``Annotated`` に添える、引数の説明と値の範囲。"""

    description: str | None = None
    gt: float | None = None
    ge: float | None = None
    lt: float | None = None
    le: float | None = None


_JSON_TYPES: dict[Any, str] = {str: "string", int: "integer", float: "number", bool: "boolean"}
_BOUND_KEYWORDS = {
    "gt": "exclusiveMinimum",
    "ge": "minimum",
    "lt": "exclusiveMaximum",
    "le": "maximum",
}
_TRUE_WORDS = frozenset({"true", "1", "yes", "on"})
_FALSE_WORDS = frozenset({"false", "0", "no", "off"})


# `X | Y` の型。Python 3.9 には無い
_UNION_ORIGINS = (Union, getattr(types, "UnionType", Union))


def _is_union(tp: Any) -> bool:
    return get_origin(tp) in _UNION_ORIGINS


def json_schema(tp: Any) -> dict[str, Any]:
    """型注釈を JSON Schema にする。

    Raises:
        TypeError: 知らない型。ツールを登録する所（起動時）で分かる
    """
    origin, args = get_origin(tp), get_args(tp)
    if tp is Any:
        return {}
    if origin is Annotated:
        schema = json_schema(args[0])
        for info in args[1:]:
            if isinstance(info, Field):
                _add_field(schema, info)
        return schema
    if tp is type(None):
        return {"type": "null"}
    if tp in _JSON_TYPES:
        return {"type": _JSON_TYPES[tp]}
    if origin is Literal:
        return {"enum": list(args), "type": _JSON_TYPES[type(args[0])]}
    if _is_union(tp):
        return {"anyOf": [json_schema(a) for a in args]}
    if origin is list:
        return {"items": json_schema(args[0]), "type": "array"}
    if origin is dict:
        return {"additionalProperties": True, "type": "object"}
    raise TypeError(f"unsupported tool argument type: {tp!r}")


def _add_field(schema: dict[str, Any], info: Field) -> None:
    # 範囲は値の側に付ける（`float | None` なら、null でないほう）
    target = next((s for s in schema.get("anyOf", []) if s != {"type": "null"}), schema)
    for name, keyword in _BOUND_KEYWORDS.items():
        bound = getattr(info, name)
        if bound is not None:
            target[keyword] = bound
    if info.description is not None:
        schema["description"] = info.description


def convert(tp: Any, value: Any, where: str, *, exact: bool = False) -> Any:
    """``value`` が型に合うかを確かめて返す。

    数・真偽値・リスト・オブジェクトを文字列にして送ってくるモデルがいるので、読めるものは
    直して受け取る。``exact`` ならしない。

    Raises:
        ValueError: 合わない（文は、呼んだモデルがそのまま読む）
    """
    origin, args = get_origin(tp), get_args(tp)
    if tp is Any:
        return value
    if origin is Annotated:
        value = convert(args[0], value, where, exact=exact)
        for info in args[1:]:
            if isinstance(info, Field) and value is not None:
                _check_bounds(info, value, where)
        return value
    if _is_union(tp):
        return _convert_union(args, value, where, exact)
    if origin is Literal:
        if any(value == a and type(value) is type(a) for a in args):
            return value
        raise _mismatch(where, "one of " + ", ".join(repr(a) for a in args), value)
    if tp is type(None):
        if value is None:
            return None
        raise _mismatch(where, "null", value)
    if tp is str:
        if isinstance(value, str):
            return value
        raise _mismatch(where, "a string", value)
    if tp is bool:
        return _convert_bool(value, where, exact)
    if tp is int or tp is float:
        return _convert_number(tp, value, where, exact)
    if isinstance(value, str) and not exact:
        value = _parsed_or_same(value)
    if origin is list:
        if isinstance(value, list):
            return [convert(args[0], v, f"{where}[{i}]", exact=exact) for i, v in enumerate(value)]
        raise _mismatch(where, "a list", value)
    if isinstance(value, dict):
        return value
    raise _mismatch(where, "an object", value)


def _mismatch(where: str, expected: str, value: Any) -> ValueError:
    shown = repr(value)
    if len(shown) > 200:
        shown = shown[:200] + "..."
    return ValueError(f"{where}: expected {expected}, got {shown}")


def _check_bounds(info: Field, value: Any, where: str) -> None:
    # 範囲の外だけでなく NaN も断る（NaN との比較はどれも偽）
    if info.gt is not None and not value > info.gt:
        raise _mismatch(where, f"a value > {info.gt}", value)
    if info.ge is not None and not value >= info.ge:
        raise _mismatch(where, f"a value >= {info.ge}", value)
    if info.lt is not None and not value < info.lt:
        raise _mismatch(where, f"a value < {info.lt}", value)
    if info.le is not None and not value <= info.le:
        raise _mismatch(where, f"a value <= {info.le}", value)


def _convert_union(args: tuple[Any, ...], value: Any, where: str, exact: bool) -> Any:
    # そのまま合う型を先に探す（`str | int` への "5" を 5 に直さない）
    problems: list[str] = []
    for strict in (True,) if exact else (True, False):
        problems = []
        for arg in args:
            try:
                return convert(arg, value, where, exact=strict)
            except ValueError as e:
                if arg is not type(None):
                    problems.append(str(e))
    if value == "null" and type(None) in args:
        return None
    raise ValueError(" / ".join(problems))


def _convert_bool(value: Any, where: str, exact: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and not exact:
        word = value.strip().lower()
        if word in _TRUE_WORDS:
            return True
        if word in _FALSE_WORDS:
            return False
    raise _mismatch(where, "true or false", value)


def _convert_number(tp: Any, value: Any, where: str, exact: bool) -> int | float:
    expected = "an integer" if tp is int else "a number"
    if isinstance(value, bool) or not isinstance(
        value, (int, float) if exact else (int, float, str)
    ):
        raise _mismatch(where, expected, value)
    try:
        if tp is float:
            return float(value)
        if isinstance(value, int):
            return value
        number = int(value) if isinstance(value, str) else value
        if number == int(number):
            return int(number)
    except (ValueError, OverflowError):  # 数でない文字列・inf・NaN
        pass
    raise _mismatch(where, expected, value)


_SURROGATE = re.compile("[\ud800-\udfff]")


def _refuse_broken_text(value: Any, where: str) -> None:
    """片方だけのサロゲート（``\\ud83d`` など）のある文字列を断る。中の値とキーも見る。

    長い文を絵文字の途中で切ると入る。UTF-8 にできないので、QGIS へは送れない。

    Raises:
        ValueError: ある（文は、呼んだモデルがそのまま読む）
    """
    rest = [value]
    while rest:
        item = rest.pop()
        if isinstance(item, dict):
            rest += [*item.keys(), *item.values()]
        elif isinstance(item, list):
            rest += item
        elif isinstance(item, str):
            found = _SURROGATE.search(item)
            if found:
                raise ValueError(
                    f"{where}: has half of a character (\\u{ord(found.group()):04x}) at index "
                    f"{found.start()} of a string, probably an emoji that was cut in two; "
                    "send whole characters"
                )


def _parsed_or_same(value: str) -> Any:
    try:
        return json.loads(value)
    except ValueError:
        return value


# ============================================================
# ツール
# ============================================================

ToolFunction = Callable[..., Awaitable[Any]]
_F = TypeVar("_F", bound=ToolFunction)


class _Tool:
    """登録したツール 1 つ：関数と、クライアントに見せる説明。"""

    def __init__(self, fn: ToolFunction, title: str, annotations: ToolAnnotations) -> None:
        self._fn = fn
        self.name = fn.__name__
        hints = typing.get_type_hints(fn, include_extras=True)
        parameters = inspect.signature(fn).parameters
        self._context_name = next((n for n in parameters if hints.get(n) is Context), None)
        self._arguments = {
            name: (hints[name], parameter.default)
            for name, parameter in parameters.items()
            if name != self._context_name
        }
        self.description: dict[str, Any] = {
            "name": self.name,
            "title": title,
            "description": inspect.cleandoc(fn.__doc__ or ""),
            "inputSchema": self._input_schema(),
            "annotations": annotations.to_json(),
        }

    def _input_schema(self) -> dict[str, Any]:
        properties: dict[str, Any] = {}
        required: list[str] = []
        for name, (tp, default) in self._arguments.items():
            schema = {**json_schema(tp), "title": name.replace("_", " ").title()}
            if default is inspect.Parameter.empty:
                required.append(name)
            else:
                schema["default"] = default
            properties[name] = schema
        schema = {
            "type": "object",
            "title": f"{self.name}Arguments",
            "properties": properties,
            # 公式の SDK は知らない引数を黙って捨てるが、ここでは断る（call）
            "additionalProperties": False,
        }
        if required:
            schema["required"] = required
        return schema

    async def call(self, arguments: dict[str, Any], context: Context) -> CallToolResult:
        kwargs: dict[str, Any] = {}
        problems: list[str] = []
        for name, (tp, default) in self._arguments.items():
            if name in arguments:
                try:
                    value = convert(tp, arguments[name], name)
                    _refuse_broken_text(value, name)  # 直して受け取った JSON の中も見る
                    kwargs[name] = value
                except ValueError as e:
                    problems.append(str(e))
            elif default is inspect.Parameter.empty:
                problems.append(f"{name}: required")
        # 無視して実行すると、頼まれたのと違う動きをしたのに「成功」と返してしまう
        unknown = [name for name in arguments if name not in self._arguments]
        if unknown:
            known = ", ".join(self._arguments) or "none"
            problems += [f"{name}: unknown argument" for name in unknown]
            problems.append(f"Nothing was done. {self.name} takes: {known}")
        if problems:
            return _error_text(f"Invalid arguments for {self.name}:\n" + "\n".join(problems))
        if self._context_name is not None:
            kwargs[self._context_name] = context
        result = await self._fn(**kwargs)
        if isinstance(result, CallToolResult):
            return result
        return CallToolResult([TextContent(str(result))])


def _error_text(text: str) -> CallToolResult:
    return CallToolResult([TextContent(text)], is_error=True)


# ============================================================
# サーバー
# ============================================================


class _RequestError(Exception):
    """JSON-RPC の error で答えること。"""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class MCPServer:
    """ツールを登録し、stdio でクライアントに答える。"""

    def __init__(
        self,
        *,
        name: str,
        title: str,
        version: str,
        website_url: str,
        description: str,
        instructions: str,
        lifespan: Callable[[MCPServer], AbstractAsyncContextManager[Any]],
    ) -> None:
        self._server_info = {
            "name": name,
            "title": title,
            "version": version,
            "websiteUrl": website_url,
            "description": description,
        }
        self._instructions = instructions
        self._lifespan = lifespan
        self._tools: dict[str, _Tool] = {}

    def tool(self, *, title: str, annotations: ToolAnnotations) -> Callable[[_F], _F]:
        """async の関数をツールとして登録するデコレータ。名前と説明は関数から取る。"""

        def register(fn: _F) -> _F:
            tool = _Tool(fn, title, annotations)
            self._tools[tool.name] = tool
            return fn

        return register

    def run(self) -> None:
        """標準入出力でクライアントに答える。クライアントが stdin を閉じたら戻る。"""
        # 1 行 1 メッセージの決まりを、print などで壊さない
        original, sys.stdout = sys.stdout, sys.stderr
        try:
            # sys.stdin は使わない。読み取りのスレッドが掴んだまま終わると、インタプリタの
            # 終了処理がそのロックを取れずに落ちる。同じ理由で、ここでも閉じない
            stdin = open(0, "rb", closefd=False)  # noqa: SIM115
            # sys.stdout.buffer に書くと、クライアントがいなくなったとき、書き残しを
            # 終了処理が書き出そうとして終了コードが 120 になる
            with open(1, "wb", buffering=0, closefd=False) as out:
                asyncio.run(self._run_stdio(stdin, out))
        finally:
            sys.stdout = original

    async def _run_stdio(self, stdin: IO[bytes], out: io.FileIO) -> None:
        loop = asyncio.get_running_loop()
        lines: asyncio.Queue[bytes | None] = asyncio.Queue()

        def read() -> None:
            try:
                for line in stdin:
                    loop.call_soon_threadsafe(lines.put_nowait, line)
                loop.call_soon_threadsafe(lines.put_nowait, None)
            except (RuntimeError, ValueError, OSError):  # ループか stdin が先に閉じた
                logger.debug("stdin reader stopped", exc_info=True)

        def send(data: bytes) -> None:
            try:
                rest = memoryview(data + b"\n")
                while rest:  # バッファの無い書き込みは、途中までのことがある
                    rest = rest[out.write(rest) :]
            except OSError:  # クライアントがいなくなった
                logger.info("The MCP client closed stdout; stopping")
                lines.put_nowait(None)

        threading.Thread(target=read, name="mcp-stdin", daemon=True).start()
        await self.serve(lines.get, send)

    async def serve(
        self, receive: Callable[[], Awaitable[bytes | None]], send: Callable[[bytes], None]
    ) -> None:
        """``receive`` が None を返すまで、1 行ずつ受けて答える。"""
        async with self._lifespan(self) as state:
            await _Session(self, Context(state), send).run(receive)

    async def handle(self, method: str, params: dict[str, Any], context: Context) -> Any:
        """要求 1 つの結果。

        Raises:
            _RequestError: JSON-RPC の error で答える
        """
        if method == "initialize":
            asked = params.get("protocolVersion")
            return {
                "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[-1],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": self._server_info,
                "instructions": self._instructions,
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [tool.description for tool in self._tools.values()]}
        if method == "tools/call":
            name, arguments = params.get("name"), params.get("arguments")
            if not isinstance(name, str):
                raise _RequestError(_INVALID_PARAMS, "params.name must be a string")
            if arguments is not None and not isinstance(arguments, dict):
                raise _RequestError(_INVALID_PARAMS, "params.arguments must be an object")
            tool = self._tools.get(name)
            if tool is None:
                return _error_text(f"Unknown tool: {name}").to_json()
            return (await tool.call(arguments or {}, context)).to_json()
        raise _RequestError(_METHOD_NOT_FOUND, f"Method not found: {method}")


class _Session:
    """クライアント 1 つとのやりとり。要求は並行に処理する。"""

    def __init__(self, server: MCPServer, context: Context, send: Callable[[bytes], None]) -> None:
        self._server = server
        self._context = context
        self._send_line = send
        self._running: dict[str | int, asyncio.Task[None]] = {}

    async def run(self, receive: Callable[[], Awaitable[bytes | None]]) -> None:
        try:
            while (line := await receive()) is not None:
                if line.strip():
                    self._accept(line)
            if self._running:
                await asyncio.wait(list(self._running.values()), timeout=_DRAIN_TIMEOUT_SECONDS)
        finally:
            tasks = list(self._running.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def _accept(self, line: bytes) -> None:
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            self._send_error(None, _PARSE_ERROR, "Parse error")
            return
        if not isinstance(message, dict):
            self._send_error(None, _INVALID_REQUEST, "A message must be a JSON object")
            return
        method, request_id = message.get("method"), message.get("id")
        if not isinstance(method, str):
            # こちらからは要求を送らないので、応答が来ても相手がいない
            if "result" not in message and "error" not in message:
                self._send_error(None, _INVALID_REQUEST, "method must be a string")
            return
        params = message.get("params")
        if "id" not in message:
            if method == "notifications/cancelled" and isinstance(params, dict):
                self._cancel(params.get("requestId"))
            return
        if isinstance(request_id, bool) or not isinstance(request_id, (str, int)):
            self._send_error(None, _INVALID_REQUEST, "id must be a string or an integer")
            return
        if request_id in self._running:
            self._send_error(request_id, _INVALID_REQUEST, "id is already in use")
            return
        if params is not None and not isinstance(params, dict):
            self._send_error(request_id, _INVALID_PARAMS, "params must be an object")
            return
        task = asyncio.create_task(self._answer(request_id, method, params or {}))
        self._running[request_id] = task
        task.add_done_callback(lambda _task: self._running.pop(request_id, None))

    def _cancel(self, request_id: Any) -> None:
        if isinstance(request_id, (str, int)) and request_id in self._running:
            self._running[request_id].cancel()

    async def _answer(self, request_id: str | int, method: str, params: dict[str, Any]) -> None:
        # 取り消された要求には答えない（CancelledError はそのまま抜ける）
        progress = self._start_progress(params) if method == "tools/call" else None
        try:
            try:
                result = await self._server.handle(method, params, self._context)
            finally:
                if progress is not None:
                    progress.cancel()  # 答えたあとの要求に progress を送らない
        except _RequestError as e:
            self._send_error(request_id, e.code, e.message)
        except Exception as e:  # noqa: BLE001 - 答えないとクライアントが待ち続ける
            logger.exception("%s failed", method)
            self._send_error(request_id, _INTERNAL_ERROR, f"{type(e).__name__}: {e}")
        else:
            self._send({"jsonrpc": "2.0", "id": request_id, "result": result})

    def _start_progress(self, params: dict[str, Any]) -> asyncio.Task[None] | None:
        """頼まれていれば、まだ動いていることを知らせ続ける。

        長く待つツール（``qgis_wait_for`` など）を、クライアントが自分の時間切れ
        （60 秒のものがある）で先に切らないように。
        """
        meta = params.get("_meta")
        token = meta.get("progressToken") if isinstance(meta, dict) else None
        if isinstance(token, bool) or not isinstance(token, (str, int)):
            return None

        async def tick() -> None:
            elapsed = 0.0
            while True:
                await asyncio.sleep(_PROGRESS_SECONDS)
                elapsed += _PROGRESS_SECONDS
                body = {"progressToken": token, "progress": elapsed}
                self._send({"jsonrpc": "2.0", "method": "notifications/progress", "params": body})

        return asyncio.create_task(tick())

    def _send_error(self, request_id: str | int | None, code: int, message: str) -> None:
        error = {"code": code, "message": message}
        self._send({"jsonrpc": "2.0", "id": request_id, "error": error})

    def _send(self, message: dict[str, Any]) -> None:
        # 片割れのサロゲート（壊れたファイル名など）は "?" にする。答えないよりよい
        self._send_line(json.dumps(message, ensure_ascii=False).encode("utf-8", "replace"))
