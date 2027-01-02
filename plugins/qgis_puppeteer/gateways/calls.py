"""Hub に要求を送り、ツールの結果にする。"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Optional, TypeVar, Union

from qgis_puppeteer.client import (
    AutomationClient,
    NotConnectedError,
    RequestError,
    RequestNotSentError,
)
from qgis_puppeteer.gateways._mcp_server import (
    CallToolResult,
    Context,
    Field,
    MCPServer,
    ToolAnnotations,
)
from qgis_puppeteer.gateways.connection import GatewayContext, connect_or_exc, gateway_of
from qgis_puppeteer.gateways.results import (
    cancelled_result,
    failure_result,
    format_result,
    format_unreachable,
    internal_error_result,
    may_have_run_result,
    request_error_result,
)

logger = logging.getLogger(__name__)

# `read_only_hint` が立ったツールは、クライアント側で並列に投げられる。
# QGIS の状態を書き換えるか、任意のコード・UI 操作に化けうるかで分ける。

QUERY_HINT = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)

SAFE_HINT = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)

# ここと、ツールの関数の引数・戻り値の注釈は、動いているときに評価される
# （`_mcp_server._Tool` の get_type_hints）。QGIS の Python が 3.9 のこともあるので、
# `X | Y` ではなく Optional / Union で書く（`tests/core/test_python39.py` が確かめる）

ToolResult = Union[str, CallToolResult]

InstanceArg = Annotated[
    Optional[str],
    Field(
        description=(
            "対象の QGIS インスタンス（launch_token / @label / label / instance_id / "
            "プロジェクト名）。省略時は qgis_use_instance で選んだインスタンス。"
        )
    ),
]

# QGIS の応答を待つ秒数の上限。Hub は、GUI が塞がって応答しない QGIS を約 5 分で切るので
# （hub_state の UNRESPONSIVE_CLOSE_SECONDS）、それより長くは待てない
CALL_MAX_TIMEOUT_S: float = 300.0

CallTimeoutArg = Annotated[
    Optional[float],
    Field(
        description=(
            "QGIS の応答を待つ上限秒（省略時は 30）。30 秒を超えそうな処理では "
            "延ばす。足りないと instance_timeout になり、処理は QGIS で続いているかも"
            "しれないのに、結果は受け取れない。"
        ),
        gt=0,
        le=CALL_MAX_TIMEOUT_S,
    ),
]


def resolve_target(gateway: GatewayContext, instance: str | None) -> str | None:
    """引数優先、未指定時は sticky（GatewayContext）を返す。"""
    if instance is not None:
        return instance
    return gateway.current_instance


async def _get_client_or_error(
    gateway: GatewayContext,
) -> AutomationClient | CallToolResult:
    """Hub 接続を試み、成功なら client、失敗なら tool error を返す。

    接続エラーのみ catch：`RequestError` などの business error は上位で扱う。

    - `ConnectionRefusedError` / `OSError`：TCP 接続不能（WinError 1225 等）
    - `asyncio.TimeoutError` / `TimeoutError`：ハンドシェイクがタイムアウト
      （`AutomationClient.connect` で ConnectionRefusedError に変換済みだが、
      二重に安全側へ倒して catch する）
    """
    connected = await connect_or_exc(gateway)
    if isinstance(connected, BaseException):
        return format_unreachable(gateway, connected)
    return connected


_T = TypeVar("_T")


async def with_client(
    gateway: GatewayContext, op: Callable[[AutomationClient], Awaitable[_T]]
) -> _T | CallToolResult:
    """Hub 接続を取って ``op`` を走らせる。届かなかった要求だけ 1 度送り直す。

    QGIS/Hub の再起動を挟むと、cached client が死んだ WebSocket を抱えたまま
    残る。そのとき client は送る前に `RequestNotSentError` を投げるので、
    その接続を捨ててつなぎ直し、``op`` をもう 1 度走らせる。worker コマンド
    だけでなく `qgis_list_instances` / `qgis_use_instance` / `qgis_wait_ready`
    も同じ経路を通す — Hub を入れ替えた直後に「list は通るのに use_instance は
    落ちる」のは、どのツールが先に stale socket を踏むかの運だった。

    送ったあとの失敗（応答待ちの時間切れ、切断、想定外の例外）は送り直さない。
    クリックや Python の実行が QGIS で 2 回走ってしまう。「実行されたかもしれない」
    tool error を返す。

    接続を捨てるのは、切れていると分かったときだけ。接続はほかの呼び出しも使っていて、
    捨てるとその結果も失われる。時間切れや想定外の例外では捨てない。もし接続が切れて
    いたのなら、次の呼び出しが送る前に気付いてつなぎ直す（黙って消えた相手は、client の
    ping が見つける）。

    ``op`` が要求を 2 つ以上送るなら、送り直しで前の要求がもう 1 度走っても
    困らないもの（読むだけのもの）に限ること。

    接続失敗は `hub_unreachable` の tool error。``op`` が投げる business error
    （RequestError 等）は ``op`` 側で結果に変換すること。
    """
    for attempt in (0, 1):
        client = await _get_client_or_error(gateway)
        if isinstance(client, CallToolResult):
            return client
        try:
            return await op(client)
        except RequestNotSentError as e:
            await gateway.reset_client(client)
            if attempt == 0:
                logger.warning("Request was not sent (%s); reconnecting and sending again", e)
                continue
            return format_unreachable(gateway, e)
        except (asyncio.TimeoutError, TimeoutError) as e:
            # TimeoutError は OSError の子なので、先に捕る
            return may_have_run_result(
                "request_timeout",
                "No reply from the QGIS Puppeteer Hub in time.",
                gateway,
                e,
            )
        except (NotConnectedError, OSError) as e:
            # NotConnectedError: client の reader が切断を見つけ、応答待ちの Future を落とした。
            # OSError: client が包みきれなかった失敗（念のため）。接続のものとは限らない
            if isinstance(e, NotConnectedError):
                await gateway.reset_client(client)
            return may_have_run_result(
                "connection_lost",
                "The connection to the QGIS Puppeteer Hub dropped before the reply came.",
                gateway,
                e,
            )
        except Exception as e:  # noqa: BLE001 - 最後の砦
            # ここに来る例外は business error ではない（それは op が結果に変換
            # している）。要求は届いたかもしれないので送り直さない。型と traceback を
            # 載せた JSON で返す — 呼び出し側から gateway の stderr は見えない。
            return internal_error_result(e)
    raise AssertionError("unreachable")  # pragma: no cover


ToolDecorator = Callable[..., Callable[[Callable[..., Any]], Any]]


def guarded_decorator(mcp: MCPServer) -> ToolDecorator:
    """``mcp.tool`` と同じ decorator。どのツールも `_guard_tool` を通す。"""

    def tool(**kwargs: Any) -> Callable[[Callable[..., Any]], Any]:
        decorate = mcp.tool(**kwargs)
        return lambda fn: decorate(_guard_tool(fn))

    return tool


def _guard_tool(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """tool 関数の最後の砦。操作記録もここで取る。

    `with_client` の外（引数解決や lifespan 取得）で出た例外も、型とメッセージを
    載せた `gateway_internal_error` の JSON に落とす。そのままにすると、呼び出しの
    失敗ではなく通信の error になり、呼んだモデルには理由が見えない。

    全ツールがここを通るので、操作記録（#8）もここで 1 か所で取る。
    `qgis_list_instances` のように Worker を呼ばないツールも漏れない。取り消された
    呼び出しも、QGIS で実行されたかもしれないので残す。
    """
    name = fn.__name__

    @functools.wraps(fn)
    async def guarded(*args: Any, **kwargs: Any) -> Any:
        started = time.perf_counter()
        # 宛先は始めに読む。終わるまでに、並行の qgis_use_instance が変えることがある
        instance = _target_of(args, kwargs)

        def record(result: Any) -> None:
            duration_ms = (time.perf_counter() - started) * 1000.0
            _record_call(name, args, kwargs, result, duration_ms, instance)

        try:
            result = await fn(*args, **kwargs)
        except asyncio.CancelledError:
            record(cancelled_result())
            raise
        except Exception as e:  # noqa: BLE001 - 最後の砦
            result = internal_error_result(e)
        record(result)
        return result

    # Python 3.14 の wraps は、関数に直接書いた注釈を写さない（ツールの定義は注釈から作る）
    guarded.__annotations__ = fn.__annotations__
    return guarded


def _context_in(args: tuple[Any, ...], kwargs: dict[str, Any]) -> Context | None:
    return next((v for v in (*args, *kwargs.values()) if isinstance(v, Context)), None)


def _target_of(args: tuple[Any, ...], kwargs: dict[str, Any]) -> str | None:
    """今の呼び出しの宛先。分からなければ None（ツールの結果は変えない）。"""
    explicit = kwargs.get("instance")
    if isinstance(explicit, str):
        return explicit
    ctx = _context_in(args, kwargs)
    try:
        return gateway_of(ctx).current_instance if ctx is not None else None
    except Exception:  # noqa: BLE001 - 記録のための情報
        return None


def _record_call(
    name: str,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    result: Any,
    duration_ms: float,
    instance: str | None,
) -> None:
    """操作記録に 1 行足す。記録していなければ何もしない。記録の失敗は握る。"""
    if name.startswith("qgis_record_"):
        return
    ctx = _context_in(args, kwargs)
    if ctx is None:
        return
    try:
        recorder = gateway_of(ctx).recorder
        if not recorder.active:
            return
        params = {k: v for k, v in kwargs.items() if not isinstance(v, Context)}
        recorder.record(
            command=name,
            params=params,
            result=result,
            is_error=bool(getattr(result, "is_error", False)),
            instance=instance,
            duration_ms=duration_ms,
        )
    except Exception:  # noqa: BLE001 - 記録の失敗でツールの結果を変えない
        logger.exception("Could not record the MCP call %s", name)


async def call_command(
    ctx: Context,
    command: str,
    params: dict[str, Any],
    *,
    instance: str | None,
    present: Callable[[Any], str | CallToolResult] = format_result,
    timeout_s: float | None = None,
) -> str | CallToolResult:
    """AutomationClient.call(...) を呼び、結果を文字列で返す。

    `RequestError` は worker 側の business error で、例外は投げず `isError` を
    立てた tool error として返す。Worker の ``success: False`` も同じ
    （`failure_result`）。接続まわりは `with_client` 参照。
    ``present`` は成功時の結果の見せ方（既定は JSON テキスト 1 本）。
    ``timeout_s`` は QGIS の応答を待つ秒数（None なら client の既定の 30 秒）。
    """
    gateway = gateway_of(ctx)
    target = resolve_target(gateway, instance)

    async def op(client: AutomationClient) -> str | CallToolResult:
        try:
            result = await client.call(command, params, instance=target, timeout_s=timeout_s)
        except RequestError as e:
            return request_error_result(e)
        return failure_result(command, result) or present(result)

    return await with_client(gateway, op)
