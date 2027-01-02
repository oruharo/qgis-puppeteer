"""McpGateway — Claude Desktop 向け MCP サーバー。

ADR-0001 §5, §7 に基づき、MCP プロトコル層を自動化層の内部プロトコル
（WebSocket + JSON）にブリッジする。Claude Desktop は stdio で本モジュール
(`python -m qgis_puppeteer.gateways.mcp`、プラグインからは `_mcp_bootstrap.py`) を
spawn する。

## 責務
- `MCPServer`（`gateways/_mcp_server.py`。標準ライブラリだけで動く。ADR-0008）で
  `qgis-puppeteer` 用の MCP ツール群を公開する
- 接続ごとに `AutomationClient` を 1 つ開き、呼び出しごとに `.call(...)` で
  Hub に転送する
- `GatewayContext` に sticky instance を保持し、lifespan 全体で共有する
  （MCPServer の各 tool call は別 Task で走るため ContextVar では伝播しない）
- `qgis_list_instances` / `qgis_use_instance` は Hub 直接照会／設定
- 失敗は例外ではなく `isError` の tool error として返す（本文は読める JSON のまま）

## スレッド・ライフサイクル
- MCPServer は asyncio ベースの単一イベントループ上で動作する
- AutomationClient は `@asynccontextmanager` のライフスパンで open/close する
- sticky instance は `GatewayContext.current_instance` に保存される

## つなぐ先
- Hub ファイル（`qgis_puppeteer.hub_file`）でアドレスと token を知る。
  `QPUPPETEER_HUB_FILE`、無ければ既定の場所。接続のたびに読む
- gateway は Hub を起こさない（QGIS のプラグインが起こす）
"""

from __future__ import annotations

import asyncio
import base64
import functools
import importlib.metadata
import json
import logging
import logging.handlers
import os
import re
import sys
import tempfile
import time
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal, Optional, TypeVar, Union

from qgis_puppeteer import waiting
from qgis_puppeteer._version import __version__
from qgis_puppeteer.client import (
    AutomationClient,
    AutomationClientError,
    NotConnectedError,
    RegistrationRejectedError,
    RequestError,
    RequestNotSentError,
)
from qgis_puppeteer.gateways._mcp_server import (
    CallToolResult,
    Context,
    Field,
    ImageContent,
    MCPServer,
    TextContent,
    ToolAnnotations,
)
from qgis_puppeteer.gateways.recording import ENV_RECORD, McpRecorder
from qgis_puppeteer.hub_file import read_hub_file, resolve_hub_file_path
from qgis_puppeteer.hub_probe import describe_hub_file
from qgis_puppeteer.hub_state import select_by_selector
from qgis_puppeteer.protocol import Role, error_code_value
from qgis_puppeteer.selector_match import live_only_keys, selector_problem
from qgis_puppeteer.waiting import WaitUntil

logger = logging.getLogger("qgis_puppeteer.gateways.mcp")

# ============================================================
# 定数
# ============================================================

DEFAULT_ORIGIN: str = "http://localhost"

MCP_SERVER_NAME: str = "qgis-puppeteer"
MCP_SERVER_TITLE: str = "QGIS Puppeteer"
MCP_SERVER_URL: str = "https://github.com/oruharo/qgis-puppeteer"


def _server_version() -> str:
    """serverInfo に載せる版。

    パッケージ版だけでは「どのビルドが応答しているか」を区別できない（同じ
    0.1.0 のまま数十コミット進む）ので、git インストールなら commit を
    ``0.1.0+g<sha7>`` の形で添える。Claude Code は接続時に serverInfo を
    ログに残すので、そこで照合できる。
    """
    version, source = _install_source()
    if source.startswith("commit "):
        return f"{version}+g{source[7:14]}"
    return version


def _install_source() -> tuple[str, str]:
    """(パッケージ版, インストール元の説明) を返す。

    pip / uv が書く ``direct_url.json`` から、git なら commit、ローカルパスなら
    そのパスを拾う。無ければ PyPI 等からの通常インストール。
    """
    try:
        dist = importlib.metadata.distribution("qgis-puppeteer")
    except importlib.metadata.PackageNotFoundError:  # QGIS プラグインの中（pip の記録が無い）
        return __version__, "not installed with pip (QGIS plugin or source)"
    version = dist.version
    raw = dist.read_text("direct_url.json")
    if not raw:
        return version, "installed from an index"
    try:
        info = json.loads(raw)
    except ValueError:  # pragma: no cover - 壊れた metadata
        return version, "unknown"
    vcs = info.get("vcs_info") or {}
    if vcs.get("commit_id"):
        return version, f"commit {vcs['commit_id']} ({info.get('url', '?')})"
    return version, f"path {info.get('url', '?')}"


# ============================================================
# ツール注釈（MCP の hint。保証ではない）
# ============================================================
# `read_only_hint` が立ったツールは、クライアント側で並列に投げられる。
# QGIS の状態を書き換えるか、任意のコード・UI 操作に化けうるかで分ける。

_QUERY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
"""照会のみ。QGIS にも gateway にも副作用がない。"""

_MUTATE_SAFE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
"""状態は変えるが、同じ引数なら同じ状態に落ち着き、データを壊さない。"""

_MUTATE_ARBITRARY = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True
)
"""任意の Python 実行・UI クリックに化けうる。何が起きるかは呼び出し内容次第。"""

_MUTATE_WIDGET_VALUE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True
)
"""2 度目は何も変えないが、signal 経由で任意の処理が走りうる（qgis_set_value / qgis_blur）。"""

_MUTATE_WIDGET_INPUT = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True
)
"""人の操作の段の値の操作。同じ値でも毎回、人の操作の合図（activated・確定）が出る。"""

_RECORDING = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)
"""gateway 側の操作記録を始める・区切る・止める。QGIS には触らない。"""

_MUTATE_STANDING_RULE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
)
"""以後のダイアログを自動で操作する規則を登録する。登録は冪等だが、効果は将来に及ぶ。"""


# ============================================================
# ツール引数（モデルが読む説明をスキーマに載せる）
# ============================================================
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

SelectorArg = Annotated[
    dict[str, Any],
    Field(
        description=(
            "対象ウィジェットの指定。照合キーは object_name（最も確実）/ object_name_re / "
            "text / class / "
            "title / title_contains / label / placeholder / role / text_contains / text_re / "
            "attr / window（true でトップレベルの窓だけ）/ class_inherits（Qt の型の系譜。"
            "class では QDialog に見える C++ の QgsAttributeDialog などにも当たる）。"
            "絞り込みは scope（既定 'modal'、ほかに 'active_window' / 'popup' / 'any' / "
            "'modal_stack[N]'）/ "
            "root_object_name / index。qgis_snapshot_ui の出力から組み立てる。"
            "scope='popup' は開いているメニュー（QMenu.exec() など）で、項目は "
            "{'class': 'QAction', 'text': ...} で指し、click すると選ばれる。"
            "scope='modal_stack[N]' は開いているモーダルを外側から並べた N 番目の中"
            "（0 が一番外、-1 が最前面）で、モーダルの上に別のモーダルが開いているとき、"
            "外側のモーダルの中を探すのに使う。"
        )
    ),
]

PermissionArg = Annotated[
    Literal["once", "session", "cancel"],
    Field(
        description=(
            "ユーザーの判断。once=この 1 回だけ、session=この QGIS が動いている間、"
            "cancel=実行しない。ホワイトリストへ永続追加する always は MCP からは"
            "選べない（永続的に許可を広げるのは人間の操作に限る）。"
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

LayerNameArg = Annotated[
    str,
    Field(
        description=(
            "レイヤの名前か ID。同じ名前のレイヤが複数あれば layer_ambiguous で断るので、"
            "details.candidates の ID で指し直す。"
        )
    ),
]

OutputPathArg = Annotated[
    Optional[str],
    Field(
        description=(
            "保存先。.png で終わる絶対パス（QGIS が書くので、QGIS から見たパス）。"
            "省略すると一時ファイル。"
        )
    ),
]

OverwriteArg = Annotated[
    bool,
    Field(
        description=(
            "output_path に既にあるファイルを上書きする。false（既定）なら file_exists で断る。"
        )
    ),
]

DialogPredicateArg = Annotated[
    dict[str, Any],
    Field(
        description=(
            "対象モーダルの条件。書いたキーをすべて満たすものに一致する。使えるキーは "
            "class / class_inherits / object_name / object_name_re / title / "
            "title_contains / window / popup で、ほかは断る。空の {} はすべての modal に "
            "一致する。"
            "開いているメニューなどのポップアップには、'popup': true を書いた条件だけが "
            "一致する（title はメニューの題名）。"
        )
    ),
]


# ============================================================
# ライフスパン：AutomationClient を 1 接続共有
# ============================================================


@dataclass
class GatewayContext:
    """lifespan 経由で各 tool 関数に渡される共有状態。

    MCP サーバは「Claude Desktop 起動時＝Gateway 起動時」であり、QGIS が
    まだ立ち上がっていないのが普通。ここで先回りして Hub に接続しにいくと、
    Hub 不在時に Gateway ごと落ちてしまう。そこで接続は **tool が呼ばれた
    時に遅延実行** する（`get_client()`）。未接続のまま再利用される限りは
    Hub・Worker の状態に影響されない。

    - `hub_file` 指定で構築すると、`get_client()` 初回呼び出し時に
      その Hub ファイルで `AutomationClient` を自前で接続する（所有権も Context 側）。
    - `client` を直接注入して構築するとそれをそのまま使う（テスト用。
      close は呼び出し側が lifespan 内で管理する前提）。
    - `current_instance` は `qgis_use_instance` で設定された sticky な
      **selector**（ADR-0005 D3: instance_id を凍結せず、label 等の安定キーを
      保持して dispatch ごとに Hub が再解決する。worker 再起動を跨いで
      「現在 live なそのロール」へ追従する）。`instance` 引数省略時の既定値。
    - `recorder` はツール呼び出しの操作記録（#8、`gateways.recording`）。
      `qgis_record_start` か `QPUPPETEER_MCP_RECORD=1` で始まる。
    """

    client: AutomationClient | None = None
    hub_file: Path | None = None
    origin: str = DEFAULT_ORIGIN
    current_instance: str | None = field(default=None)
    recorder: McpRecorder = field(default_factory=McpRecorder)
    hub_is_remote: bool = field(default=False, init=False)
    """つないだ Hub が別の機械用のもの（Hub ファイルに ``tls`` がある）か。QGIS の返す
    パスは、その機械のパスになる。"""
    _owns_client: bool = field(default=False, init=False)
    _connecting: asyncio.Future[AutomationClient] | None = field(default=None, init=False)
    _closed: bool = field(default=False, init=False)

    async def get_client(self) -> AutomationClient:
        """接続済み `AutomationClient` を返す。未接続ならつなぐ。

        同時に呼ばれても、つなぐのは 1 回だけ。結果（失敗も）をみなで分ける。呼んだ側の
        1 つが取り消されても、ほかが待っているので、つなぐのは続ける。

        `ConnectionRefusedError` 等の接続失敗は上位に素通しする。tool 層で
        ユーザー向けエラー JSON に整形する。
        """
        if self._closed:
            raise NotConnectedError("the gateway is shutting down")
        if self.client is not None:
            return self.client
        if self.hub_file is None:
            raise RuntimeError("GatewayContext has neither hub_file nor injected client")
        if self._connecting is None:
            self._connecting = asyncio.ensure_future(self._connect(self.hub_file))
        connecting = self._connecting
        try:
            return await asyncio.shield(connecting)
        except asyncio.CancelledError:
            if connecting.cancelled():  # 取り消されたのはこの呼び出しではなく、close() が止めた
                raise NotConnectedError("the gateway is shutting down") from None
            raise

    async def _connect(self, hub_file: Path) -> AutomationClient:
        """新しくつなぎ、共有する接続にする。`get_client` だけが呼ぶ。"""
        try:
            # McpGateway は Role.MCP_GATEWAY として Hub に自己申告する。
            # これにより Hub が Worker 転送時に `caller_role=MCP_GATEWAY` を
            # 付与し、Worker 側で Tier 3（`test.*`）ハンドラへのアクセスが
            # 自動的に遮断される（ADR-0001 §12.7）。
            c = AutomationClient(hub_file=hub_file, origin=self.origin, role=Role.MCP_GATEWAY)
            await c.connect()
            logger.info(
                "Connected to the Hub at %s (Hub qgis-puppeteer %s)",
                c.address,
                c.hub_package_version or "?",
            )
            self.client = c
            self._owns_client = True
            self.hub_is_remote = _is_remote_hub(hub_file)
            return c
        finally:
            self._connecting = None

    @property
    def hub_location(self) -> str:
        """エラーメッセージに出す、つなぐ先（Hub ファイルの場所）。"""
        if self.hub_file is not None:
            return str(self.hub_file)
        return "injected client"

    async def close(self) -> None:
        """終わる。自前で接続した client だけ close する（注入された client は触らない）。

        つないでいる途中なら、それも止める。このあとの `get_client()` はつながない。
        """
        self._closed = True
        if self._connecting is not None:
            self._connecting.cancel()
            await asyncio.gather(self._connecting, return_exceptions=True)
        if self.client is not None:
            await self.reset_client(self.client)

    async def reset_client(self, failed: AutomationClient) -> None:
        """切れた接続 ``failed`` を捨てる。次の `get_client()` がつなぎ直す。

        接続は並行の呼び出しで共有している。今の接続が ``failed`` のときだけ捨てる。遅れて
        失敗に気付いた呼び出しが、ほかの呼び出しの張り直した接続を閉じないため。
        注入された client（テスト用）は触らない。
        """
        if self.client is not failed or not self._owns_client:
            return
        self.client = None
        self._owns_client = False
        try:
            await failed.close()
        except Exception:  # noqa: BLE001 - best-effort
            logger.debug("close() failed during reset", exc_info=True)


def _is_remote_hub(hub_file: Path) -> bool:
    """別の機械からつなぐための Hub ファイル（``tls`` がある）か。"""
    try:
        return read_hub_file(hub_file).tls is not None
    except OSError:  # つないだ直後に消えた・書き換え中
        return False


@asynccontextmanager
async def _default_lifespan(
    server: MCPServer,
) -> AsyncIterator[GatewayContext]:
    """Hub ファイルの場所を覚えた `GatewayContext` を返すだけ。接続は遅延させる。

    Hub ファイルは `QPUPPETEER_HUB_FILE`、無ければ既定の場所。
    """
    ctx = GatewayContext(hub_file=resolve_hub_file_path())
    if os.environ.get(ENV_RECORD) == "1":
        # 記録先が書けなくても gateway は立てる（記録無しで動く方がまし）
        try:
            ctx.recorder.start("session")
        except OSError:
            logger.warning(
                "Could not start the MCP recording; continuing without it", exc_info=True
            )
    try:
        yield ctx
    finally:
        ctx.recorder.stop()
        await ctx.close()


# ============================================================
# 共通ディスパッチ
# ============================================================


def _gateway_of(ctx: Context) -> GatewayContext:
    """lifespan で作った共有状態。"""
    return ctx.state


def _resolve_target(gateway: GatewayContext, instance: str | None) -> str | None:
    """引数優先、未指定時は sticky（GatewayContext）を返す。"""
    if instance is not None:
        return instance
    return gateway.current_instance


def _format_result(value: Any) -> str:
    """handler の戻り値を MCP クライアントに渡す文字列表現に揃える。

    - 既に str ならそのまま
    - それ以外は JSON 化（dict/list/数値/None）
    """
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


# 結果の error が説明の文で、コードが無いコマンドに付けるコード
_FAILURE_CODES = {
    "qgis_render_map": "render_failed",
    "qgis_execute_python": "python_error",
    "qgis_execute_with_permission": "python_error",
    "qgis_unregister_dialog_handler": "dialog_handler_not_found",
}
_ERROR_CODE = re.compile(r"[a-z][a-z0-9_]*")


def _failure_result(command: str, result: Any) -> CallToolResult | None:
    """Worker の ``success: False`` を tool error にする（#23）。失敗でなければ None。

    そのまま普通の結果として返すと、できていないのに成功したように見え、操作記録でも
    失敗が分からない。本文は他の tool error と同じ
    ``{"error": {"code", "message", "details"}}``。

    実行の許可を待っている（``requires_confirmation``）・取りやめた（``cancelled``）は、
    頼まれたとおりの答えなので失敗にしない。
    """
    if not isinstance(result, dict) or result.get("success") is not False:
        return None
    if result.get("requires_confirmation") or result.get("cancelled"):
        return None
    error, message = result.get("error"), result.get("message")
    # traceback があれば、error は利用者のコードの例外の文。1 語でもコードではない
    if isinstance(error, str) and "traceback" not in result and _ERROR_CODE.fullmatch(error):
        code = error
    else:
        code = _FAILURE_CODES.get(command, "command_failed")
        message = message or error
    return _error_result(
        {
            "error": {
                "code": code,
                "message": str(message) if message else f"{command} failed: {code}",
                "details": {
                    k: v for k, v in result.items() if k not in ("success", "error", "message")
                },
            }
        }
    )


def _error_result(payload: Any) -> CallToolResult:
    """失敗を MCP の tool error（`isError`）として返す。

    本文は成功時と同じ `_format_result` の JSON テキスト。例外を投げると
    クライアント側で汎用メッセージに丸められてしまうので、読める本文は
    そのまま渡しつつ「呼び出しは失敗した」ことだけを立てる。
    """
    return CallToolResult(
        content=[TextContent(type="text", text=_format_result(payload))], is_error=True
    )


def _format_unreachable(gateway: GatewayContext, exc: BaseException) -> CallToolResult:
    """Hub に届かない旨を一貫した形でユーザーに返す。

    Gateway 起動時点では QGIS が立ち上がっていないのが普通で、tool 呼び出し
    時に初めて接続を試みる。接続失敗は珍しくないので、例外は投げずに
    `isError` + 読める JSON 本文に落とす。
    """
    return _error_result(
        {
            "error": {
                "code": "hub_unreachable",
                "message": (
                    f"QGIS Puppeteer Hub (Hub file {gateway.hub_location}) に接続できません。"
                    "QGIS が起動し、QGIS Puppeteer プラグインが有効になっているか確認してください。"
                ),
                "details": {
                    "type": type(exc).__name__,
                    "reason": str(exc),
                    "hub_file": gateway.hub_location,
                },
            }
        }
    )


def _request_error_result(exc: RequestError) -> CallToolResult:
    """Hub か Worker がエラーで答えた要求の tool error。"""
    code = error_code_value(exc.code)
    message = str(exc)
    if code == "instance_lost" and "may have run" not in message:  # 送ったあとで QGIS が切れた
        message += f" {_MAY_HAVE_RUN}"
    elif code == "result_too_large":  # コマンドは済んでいる
        message += f" {_ALREADY_RAN}"
    return _error_result({"error": {"code": code, "message": message, "details": exc.details}})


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
    connected = await _connect_or_exc(gateway)
    if isinstance(connected, BaseException):
        return _format_unreachable(gateway, connected)
    return connected


async def _connect_or_exc(
    gateway: GatewayContext,
) -> AutomationClient | BaseException:
    """Hub 接続を試み、成功なら client、接続失敗ならその例外を（投げずに）返す。

    TCP / ハンドシェイク / register のどこで失敗しても「Hub が使えない」に
    畳む。register 失敗（`RegisterError`）は再接続で新しい Hub に弾かれた
    ケースで、ここで拾わないと tool の外へ抜けて本文の無いエラーになる。
    """
    try:
        return await gateway.get_client()
    except (
        ConnectionRefusedError,
        OSError,
        asyncio.TimeoutError,
        TimeoutError,
        AutomationClientError,
    ) as e:  # noqa: BLE001 - intentional
        logger.warning(
            "Hub unreachable (Hub file %s): %s: %s", gateway.hub_location, type(e).__name__, e
        )
        return e


_MAY_HAVE_RUN = "The command may have run in QGIS; check the state before sending it again."
_ALREADY_RAN = (
    "Do not repeat the same call: it would run again and fail the same way. "
    "Return less, or write the result to a file and return its path."
)


_T = TypeVar("_T")


async def _with_client(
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
            return _format_unreachable(gateway, e)
        except (asyncio.TimeoutError, TimeoutError) as e:
            # TimeoutError は OSError の子なので、先に捕る
            return _may_have_run_result(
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
            return _may_have_run_result(
                "connection_lost",
                "The connection to the QGIS Puppeteer Hub dropped before the reply came.",
                gateway,
                e,
            )
        except Exception as e:  # noqa: BLE001 - 最後の砦
            # ここに来る例外は business error ではない（それは op が結果に変換
            # している）。要求は届いたかもしれないので送り直さない。型と traceback を
            # 載せた JSON で返す — 呼び出し側から gateway の stderr は見えない。
            return _internal_error_result(e)
    raise AssertionError("unreachable")  # pragma: no cover


def _may_have_run_result(
    code: str, message: str, gateway: GatewayContext, exc: BaseException
) -> CallToolResult:
    """送ったあとで結果が分からなくなった要求の tool error。"""
    return _error_result(
        {
            "error": {
                "code": code,
                "message": f"{message} {_MAY_HAVE_RUN}",
                "details": {
                    "type": type(exc).__name__,
                    "reason": str(exc),
                    "hub_file": gateway.hub_location,
                },
            }
        }
    )


def _internal_error_result(exc: BaseException) -> CallToolResult:
    """gateway 内部の想定外例外を、型と traceback 付きの tool error にする。"""
    logger.exception("Gateway internal error: %s", exc)
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    return _error_result(
        {
            "error": {
                "code": "gateway_internal_error",
                "message": f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__,
                "details": {
                    "type": type(exc).__name__,
                    # 末尾だけ。呼び出し側が原因箇所を特定できれば十分
                    "traceback": tb[-2000:],
                    "log": str(_gateway_log_path()),
                },
            }
        }
    )


def _guard_tool(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """tool 関数の最後の砦。操作記録もここで取る。

    `_with_client` の外（引数解決や lifespan 取得）で出た例外も、型とメッセージを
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
        try:
            result = await fn(*args, **kwargs)
        except asyncio.CancelledError:
            _record_call(
                name, args, kwargs, _cancelled_result(), (time.perf_counter() - started) * 1000.0
            )
            raise
        except Exception as e:  # noqa: BLE001 - 最後の砦
            result = _internal_error_result(e)
        _record_call(name, args, kwargs, result, (time.perf_counter() - started) * 1000.0)
        return result

    return guarded


def _cancelled_result() -> CallToolResult:
    """操作記録に残す、取り消された呼び出しの結果。クライアントには返さない。"""
    return _error_result(
        {
            "error": {
                "code": "cancelled",
                "message": f"The call was cancelled before its result came. {_MAY_HAVE_RUN}",
            }
        }
    )


def _record_call(
    name: str, args: tuple[Any, ...], kwargs: dict[str, Any], result: Any, duration_ms: float
) -> None:
    """操作記録に 1 行足す。記録していなければ何もしない。記録の失敗は握る。"""
    if name.startswith("qgis_record_"):
        return
    ctx = next((v for v in (*args, *kwargs.values()) if isinstance(v, Context)), None)
    if ctx is None:
        return
    try:
        gateway = _gateway_of(ctx)
        recorder = gateway.recorder
        if not recorder.active:
            return
        params = {k: v for k, v in kwargs.items() if not isinstance(v, Context)}
        explicit = params.get("instance")
        recorder.record(
            command=name,
            params=params,
            result=result,
            is_error=bool(getattr(result, "is_error", False)),
            instance=explicit if isinstance(explicit, str) else gateway.current_instance,
            duration_ms=duration_ms,
        )
    except Exception:  # noqa: BLE001 - 記録の失敗でツールの結果を変えない
        logger.exception("Could not record the MCP call %s", name)


def _gateway_log_path() -> Path:
    """gateway のログファイル。呼び出し側からは stderr が見えないので、ここに残す。

    `QPUPPETEER_GATEWAY_LOG` で上書き。既定は ``<TEMP>/qgis_puppeteer/gateway.log``。
    """
    override = os.environ.get("QPUPPETEER_GATEWAY_LOG")
    if override:
        return Path(override)
    return Path(tempfile.gettempdir()) / "qgis_puppeteer" / "gateway.log"


async def _call(
    ctx: Context,
    command: str,
    params: dict[str, Any],
    *,
    instance: str | None,
    present: Callable[[Any], str | CallToolResult] = _format_result,
    timeout_s: float | None = None,
) -> str | CallToolResult:
    """AutomationClient.call(...) を呼び、結果を文字列で返す。

    `RequestError` は worker 側の business error で、例外は投げず `isError` を
    立てた tool error として返す。Worker の ``success: False`` も同じ
    （`_failure_result`）。接続まわりは `_with_client` 参照。
    ``present`` は成功時の結果の見せ方（既定は JSON テキスト 1 本）。
    ``timeout_s`` は QGIS の応答を待つ秒数（None なら client の既定の 30 秒）。
    """
    gateway = _gateway_of(ctx)
    target = _resolve_target(gateway, instance)
    timeout_ms = None if timeout_s is None else max(1, int(timeout_s * 1000))

    async def op(client: AutomationClient) -> str | CallToolResult:
        try:
            result = await client.call(command, params, instance=target, timeout_ms=timeout_ms)
        except RequestError as e:
            return _request_error_result(e)
        return _failure_result(command, result) or present(result)

    return await _with_client(gateway, op)


# qgis_wait_for の既定と上限（秒）、確かめる間隔。既定と間隔は pytest の expect と同じ。
WAIT_FOR_DEFAULT_TIMEOUT_S: float = 5.0
WAIT_FOR_MAX_TIMEOUT_S: float = 120.0
WAIT_FOR_POLL_INTERVAL_S: float = 0.25


def _invalid_selector_result(check: dict[str, Any]) -> CallToolResult | None:
    """QGIS が selector の書き間違いで断った ``qgis_check_actionability`` を tool error にする。

    その結果も ``exists`` / ``visible`` は False なので、そのまま読むと「消えた」「0 件」と
    みなしてしまう。
    """
    diagnostics = check.get("diagnostics") or {}
    if diagnostics.get("reason") != "invalid_selector":
        return None
    message = str(diagnostics.get("message") or "invalid selector")
    return _error_result({"error": {"code": "invalid_selector", "message": message}})


async def _wait_for(
    client: AutomationClient,
    target: str | None,
    until: str,
    selector: dict[str, Any] | None,
    expected: Any,
    title_contains: str | None,
    timeout_s: float,
) -> str | CallToolResult:
    """``qgis_wait_for`` の本体。条件を満たすか時間切れまで QGIS に問い合わせ続ける。

    判定は :mod:`qgis_puppeteer.waiting`。QGIS 側の business error（RequestError）は
    呼び出し側で tool error にする。時間切れは TimeoutError にしない（`_with_client` が
    接続切れと取り違えるので、ここで結果にする）。引数の組み合わせは
    ``waiting.validate`` を通っている（selector が無いのは窓の条件だけ）。
    """
    if selector is not None and until in waiting.NODE_CONDITIONS:
        keys = live_only_keys(selector)
        if keys:
            return _error_result(
                {
                    "error": {
                        "code": "invalid_params",
                        "message": (
                            f"selector keys {keys} are not in snapshots, and until={until!r} "
                            "reads the widget from a snapshot; pick it by object_name, class, "
                            "title or text instead"
                        ),
                    }
                }
            )

    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline = started + timeout_s
    snapshot_params = {"max_depth": 8, "include_invisible": False}
    while True:
        observed: dict[str, Any]
        if selector is not None and until in waiting.CHECK_CONDITIONS | waiting.NODE_CONDITIONS:
            check = await client.call(
                "qgis_check_actionability", {"selector": selector}, instance=target
            )
            refused = _invalid_selector_result(check)
            if refused is not None:
                return refused
            if waiting.is_ambiguous(check):
                diagnostics = check.get("diagnostics") or {}
                return _error_result(
                    {
                        "error": {
                            "code": "selector_ambiguous",
                            "message": (
                                f"selector matched {diagnostics.get('match_count')} widgets; "
                                "add index or narrow the selector"
                            ),
                            "details": {
                                "match_count": diagnostics.get("match_count"),
                                "candidates": diagnostics.get("candidates"),
                            },
                        }
                    }
                )
            if until in waiting.CHECK_CONDITIONS:
                observed = {k: v for k, v in check.items() if k != "geometry"}
                matched = waiting.evaluate_check(until, check)
            else:
                snapshot = await client.call(
                    "qgis_snapshot_ui",
                    {**snapshot_params, "include_main_window": True},
                    instance=target,
                )
                found, value = waiting.read_node(until, snapshot, selector)
                observed = {"found": found, "value": value}
                matched = waiting.evaluate_node(until, value, expected, found=found)
        elif selector is not None and until in waiting.COUNT_CONDITIONS:
            check = await client.call(
                "qgis_check_actionability",
                {"selector": waiting.count_selector(selector)},
                instance=target,
            )
            refused = _invalid_selector_result(check)
            if refused is not None:
                return refused
            count = waiting.count_from_check(check)
            observed = {"count": count}
            matched = count == expected
        else:
            snapshot = await client.call(
                "qgis_snapshot_ui",
                {**snapshot_params, "include_main_window": False},
                instance=target,
            )
            window = waiting.read_window(until, snapshot)
            observed = {
                "modal" if until.startswith("modal") else "popup": waiting.window_summary(window)
            }
            matched = waiting.evaluate_window(until, window, title_contains)

        if matched:
            return _format_result(
                {
                    "ok": True,
                    "until": until,
                    "waited_s": round(loop.time() - started, 2),
                    "observed": observed,
                }
            )
        remaining = deadline - loop.time()
        if remaining <= 0:
            details: dict[str, Any] = {"until": until, "timeout_s": timeout_s}
            if expected is not None:
                details["expected"] = expected
            if title_contains is not None:
                details["title_contains"] = title_contains
            details["observed"] = observed
            return _error_result(
                {
                    "error": {
                        "code": "wait_timeout",
                        "message": f"until={until!r} was not met within {timeout_s}s",
                        "details": details,
                    }
                }
            )
        await asyncio.sleep(min(WAIT_FOR_POLL_INTERVAL_S, remaining))


# 画像を本文に添える上限。これを超える PNG はパスだけ返す。Claude Desktop は、結果が
# 約 1 MB（1,048,576 文字）を超えると結果ごと捨てるという報告がある。base64 は 4/3 倍に
# なるので、900,000 文字に収まる大きさにする（残りは本文の JSON の分）。
MAX_INLINE_IMAGE_BYTES = 675_000


def _with_wait(params: dict[str, Any], wait: bool) -> dict[str, Any]:
    """``wait=False`` のときだけ ``wait`` を足す。既定の呼び出しの形は変えない（#21）。"""
    return params if wait else {**params, "wait": False}


_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# 一時ファイルに描いた画像を「今描いたもの」とみなす、更新時刻のずれ（秒）。時刻を
# 2 秒刻みでしか持たないファイルシステムがある
_IMAGE_TIME_SLACK_S = 2.0


def _file_state(path: str | None) -> tuple[int, ...] | None:
    """ファイルが書き直されたかを比べるための値。無い・読めないなら None。"""
    if path is None:
        return None
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _image_presenter(
    gateway: GatewayContext, output_path: str | None
) -> Callable[[Any], str | CallToolResult]:
    """``{"success": True, "path": ...}`` の画像を ImageContent として添える関数。

    頼む前に作ること。そのときのファイルの様子を覚えておき、描いたあとも変わっていなければ
    添えない。添えないときは、理由を ``inline_image`` に書く。

    Worker が保存したファイルを読めるのは、QGIS が同じ機械で動いているときだけ。別の機械の
    QGIS なら、手元の同じパスにあるのは別のファイルなので読まない。Hub ファイルからは
    分からないこともある（ポートの転送、WSL）ので、古いファイルかも確かめる。
    """
    before = _file_state(output_path)
    asked_at = time.time()

    def present(result: Any) -> str | CallToolResult:
        if not isinstance(result, dict) or not isinstance(result.get("path"), str):
            return _format_result(result)
        path = result["path"]
        if gateway.hub_is_remote:
            reason = "QGIS runs on another machine, and path is a file on that machine"
            return _format_result({**result, "inline_image": f"not attached: {reason}"})
        try:
            with open(path, "rb") as f:
                st = os.fstat(f.fileno())
                # 上限より 1 バイト多く読めば、大きすぎるかは分かる
                data = f.read(MAX_INLINE_IMAGE_BYTES + 1)
            if path == output_path:
                is_old = before is not None and _file_state(path) == before
            else:
                is_old = st.st_mtime < asked_at - _IMAGE_TIME_SLACK_S
        except (OSError, ValueError) as e:
            return _format_result({**result, "inline_image": f"not attached: {e}"})
        if not data.startswith(_PNG_SIGNATURE):
            reason = "the file at path on this machine is not a PNG image"
        elif is_old:
            reason = (
                "the file at path on this machine is older than this rendering. QGIS may be "
                "running on another machine"
            )
        elif len(data) > MAX_INLINE_IMAGE_BYTES:
            reason = (
                f"the image is {st.st_size:,} bytes, over the limit of "
                f"{MAX_INLINE_IMAGE_BYTES:,}. It is saved at path; open it there, or "
                "render it with a smaller width and height"
            )
        else:
            return CallToolResult(
                content=[
                    TextContent(type="text", text=_format_result(result)),
                    ImageContent(
                        type="image",
                        data=base64.b64encode(data).decode("ascii"),
                        mime_type="image/png",
                    ),
                ]
            )
        return _format_result({**result, "inline_image": f"not attached: {reason}"})

    return present


# ============================================================
# McpGateway ファサード
# ============================================================

# クライアントがモデルに渡す、全体の案内。Claude Code は、これとツールの説明を 2,048 文字で
# 切るという報告があるので、2,000 文字以内にし、大事な順に並べる。1 つのツールの話は、
# そのツールの説明に書く（`tests/core/test_mcp_texts.py` が長さを確かめる）
_INSTRUCTIONS = (
    "QGIS automation gateway.\n"
    "- A failed call has isError and a JSON body "
    '{"error": {"code", "message", ...}}. code=hub_unreachable: QGIS, or its QGIS '
    "Puppeteer plugin, is not running yet.\n"
    "- Right after QGIS starts, call qgis_wait_ready before anything else.\n"
    "- Several QGIS can be connected: qgis_list_instances lists them with their state, "
    "qgis_use_instance pins one, and every tool also takes `instance`.\n"
    "- UI tools take a selector dict; build it from qgis_snapshot_ui output.\n"
    "- Enter values for the user with qgis_fill / qgis_select / qgis_check / qgis_uncheck. "
    "qgis_set_value only sets up preconditions: the app does not react to it as to a "
    "person.\n"
    "- A click or value change that opens a confirmation (QMessageBox.question and the "
    "like) does not return until it closes, and times out. Pass wait=false, and answer it "
    "with qgis_register_dialog_handler(action='button', button='Yes').\n"
    "- To wait for the UI to change, call qgis_wait_for, not qgis_snapshot_ui again and "
    "again.\n"
    "- No file can be chosen in a native OS file dialog (QFileDialog in the snapshot): "
    "close it with qgis_close_widget. "
    "Type paths into a QgsFileWidget with qgis_fill instead.\n"
    "- qgis_execute_python returns what the code assigns to `_result`.\n"
    "- After an operation, look for failures that never reach the screen: "
    "qgis_get_recent_exceptions and qgis_get_recent_messages(min_level='critical').\n"
    "- Map tools are driven with qgis_canvas_mouse and qgis_press_key, in map coordinates; "
    "read qgis_get_canvas_extent first.\n"
    "- Clicks and keys move the focus in the user's QGIS. If the user is typing there, "
    "their keystrokes may go to the widget acted on.\n"
    "- To turn an exploration into a pytest later, record it: qgis_record_start, "
    "qgis_record_step, qgis_record_stop."
)


def build_gateway(
    *,
    name: str = MCP_SERVER_NAME,
    lifespan: Any | None = None,
) -> MCPServer:
    """`MCPServer` インスタンスを構築し、全 MCP ツールを登録する。

    `lifespan` を渡さない場合は `_default_lifespan` が使われ、
    環境変数経由で AutomationClient に接続する。テスト時は
    外部から自作の lifespan を注入して Fake AutomationClient を差し替える。
    """
    mcp = MCPServer(
        name=name,
        title=MCP_SERVER_TITLE,
        version=_server_version(),
        website_url=MCP_SERVER_URL,
        description="Control a running QGIS from Claude via the QGIS Puppeteer plugin.",
        instructions=_INSTRUCTIONS,
        lifespan=lifespan or _default_lifespan,
    )

    _register_tools(mcp)
    return mcp


# ============================================================
# ツール登録
# ============================================================


def _register_tools(mcp: MCPServer) -> None:  # noqa: C901 - ツール定義の列挙
    """ADR-0001 §5 の 14 ツール + instance 選択ツールを MCP に公開する。

    - QGIS ツール 14 種に `instance` 引数（`InstanceArg`）を追加
    - sticky 管理用の `qgis_list_instances` / `qgis_use_instance` を新設
    - ADR-0002 のダイアログ自動処理 4 種（worker 側 handler の公開）

    各ツールには表示名と注釈を付ける。結果は `_format_result` の JSON テキスト
    1 本に揃える（outputSchema と structuredContent は出さない。同じ内容が本文と
    二重に流れてしまう）。
    """
    # 以下の `@mcp.tool(...)` を全部 `_guard_tool` 経由にする。どこで
    # 例外が出ても、型と traceback を載せた tool error で返すため。
    _plain_tool = mcp.tool

    def _tool(**kwargs: Any) -> Callable[[Callable[..., Any]], Any]:
        decorate = _plain_tool(**kwargs)

        def register(fn: Callable[..., Any]) -> Any:
            return decorate(_guard_tool(fn))

        return register

    mcp.tool = _tool  # type: ignore[method-assign]

    # ------------------------------------------------------------
    # Instance 管理
    # ------------------------------------------------------------

    @mcp.tool(title="QGIS インスタンス一覧", annotations=_QUERY)
    async def qgis_list_instances(ctx: Context) -> ToolResult:
        """QGIS インスタンス一覧を返す（切断直後のものも含む）。

        各要素の state は "active" / "unresponsive" / "disconnected"。
        unresponsive は QGIS は生きているが GUI スレッドが塞がっていて（プロジェクト
        読み込み中、長いスクリプト実行中など）Hub のハートビートに 20 秒以上応答して
        いない状態。起動直後のプロジェクト読み込み中は普通にこうなる。呼び出しは
        受け付けられ、GUI スレッドが空き次第処理される。呼び出しが遅いときは、selector を
        疑う前に last_seen_ago を見る。disconnected は接続が切れて
        Hub が再接続を待っている状態で、grace_expires_in 秒後に登録が消える。
        last_seen_ago は最後に応答を確認してからの秒数。package_version はその QGIS の
        プラグインの版。この MCP サーバと版が違うときだけ version_note が付く。
        """
        gateway = _gateway_of(ctx)

        async def op(client: AutomationClient) -> str | CallToolResult:
            instances = await client.list_instances(include_disconnected=True)
            return _format_result([_instance_info_to_dict(i) for i in instances])

        return await _with_client(gateway, op)

    @mcp.tool(title="使用する QGIS インスタンスを選ぶ", annotations=_MUTATE_SAFE)
    async def qgis_use_instance(ctx: Context, selector: str) -> ToolResult:
        """以後のツール呼び出しで使う instance を sticky に設定する。

        selector は launch_token > @label > label > instance_id > プロジェクト名
        の順に解決する。以後 instance を省略した呼び出しは、ここで選んだ
        インスタンスに送られる。該当が無い場合と複数一致した場合は
        instance_not_found、該当はあるが接続が切れて再接続待ちなら
        instance_disconnected を返す（QGIS は、できれば自分でつなぎ直す。Hub はあと
        grace_expires_in 秒待つ）。
        """
        # ADR-0005 D6 の解決順を Hub と共有する。ADR-0005 D3: sticky には解決後の
        # instance_id ではなく **安定キー**（launch_token > label、無ければ
        # instance_id）を保持する。各 dispatch で Hub が再解決するため、worker を
        # 再起動しても「現在 live なそのロール」へ自動追従する（instance_id 凍結
        # による再起動失効を回避）。
        gateway = _gateway_of(ctx)

        async def op(client: AutomationClient) -> str | CallToolResult:
            all_instances = await client.list_instances(include_disconnected=True)
            connected = [i for i in all_instances if i.state != "disconnected"]
            resolved = _resolve_selector(selector, connected)
            if resolved is None:
                disconnected = [i for i in all_instances if i.state == "disconnected"]
                in_grace = select_by_selector(selector, disconnected)
                if in_grace:
                    first = in_grace[0]
                    return _error_result(
                        {
                            "error": {
                                "code": "instance_disconnected",
                                "message": (
                                    f"Instance '{first.label}' matches {selector!r} but its "
                                    f"connection dropped; the Hub keeps it for "
                                    f"{first.grace_expires_in}s more in case it reconnects"
                                ),
                                "instances": [_instance_info_to_dict(i) for i in in_grace],
                            }
                        }
                    )
                return _error_result(
                    {
                        "error": {
                            "code": "instance_not_found",
                            "message": f"No instance matches {selector!r}",
                            "candidates": [_instance_info_to_dict(i) for i in connected],
                        }
                    }
                )
            gateway.current_instance = _stable_sticky_selector(resolved)
            return _format_result(
                {
                    "ok": True,
                    "current": _instance_info_to_dict(resolved),
                    "sticky_selector": gateway.current_instance,
                }
            )

        return await _with_client(gateway, op)

    @mcp.tool(title="QGIS が使えるまで待つ", annotations=_QUERY)
    async def qgis_wait_ready(
        ctx: Context,
        timeout_s: Annotated[
            float,
            Field(
                description="待つ上限秒。重いプロジェクトの読み込みは数分かかることがある。",
                gt=0,
                le=600,
            ),
        ] = 60.0,
        require_project: Annotated[
            bool,
            Field(
                description=(
                    "true にすると、プロジェクトの読み込みが完了して project が入るまで待つ。"
                    "レイヤを扱うなら true。プロジェクトを開かない QGIS では満たされないので、"
                    "その場合は false のまま。"
                )
            ),
        ] = False,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """QGIS インスタンスが呼び出しを処理できる状態になるまで待つ。

        QGIS を起動した直後や、重いプロジェクトを開いた直後に使う。起動直後は
        Hub 自体がまだ listen していないことがあるが、それも timeout_s の内で待つ
        （他のツールと違い hub_unreachable で即座には返らない）。「一覧に載っている」
        だけでは足りない — 登録直後は GUI スレッドが読み込みで塞がっていて、その間の
        呼び出しは待たされる。ここでは state が active で、かつ軽い read-only の往復
        （qgis_get_canvas_extent）が返るまで待つ。

        ready はプロジェクト読み込み完了と同じではない。QGIS は起動直後、読み込みを
        始める前に一瞬 GUI が空くので、実測では ready が 11 秒、レイヤが出そろうのが
        31 秒だった。レイヤを触るなら require_project=true を付ける（読み込み完了後に
        project が届いてから往復を確認する）。

        成功すると instance と待った秒数を返す。timeout_s 以内に使えなければ
        isError と code=not_ready、その時点の一覧（Hub に繋がらなかった場合はその理由）
        を返す。
        """
        gateway = _gateway_of(ctx)
        target = _resolve_target(gateway, instance)
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = started + timeout_s

        # Hub がまだ listen していない間はここで待つ。起動直後に「まずこれを呼べ」と
        # 言っている以上、1 回目が hub_unreachable で落ちるのでは説明と合わない。
        while True:
            exc = await _connect_or_exc(gateway)
            if not isinstance(exc, BaseException):
                break
            remaining = deadline - loop.time()
            if remaining <= 0:
                return _error_result(
                    {
                        "error": {
                            "code": "not_ready",
                            "message": (
                                f"Hub (Hub file {gateway.hub_location}) did not start "
                                f"listening within {timeout_s}s; QGIS, or the QGIS Puppeteer "
                                "plugin inside it, is probably not running yet"
                            ),
                            "details": {
                                "hub_unreachable": {
                                    "type": type(exc).__name__,
                                    "reason": str(exc),
                                    "hub_file": gateway.hub_location,
                                }
                            },
                            "instances": [],
                        }
                    }
                )
            await asyncio.sleep(min(1.0, remaining))

        async def op(client: AutomationClient) -> str | CallToolResult:
            remaining = max(0.1, deadline - loop.time())
            try:
                info = await client.wait_for_ready(
                    target, timeout_s=remaining, require_project=require_project
                )
            except TimeoutError:
                snapshot = await client.list_instances(include_disconnected=True)
                return _error_result(
                    {
                        "error": {
                            "code": "not_ready",
                            "message": (
                                f"No usable QGIS instance within {timeout_s}s"
                                + (f" for {target!r}" if target is not None else "")
                                + (" with a project loaded" if require_project else "")
                                + "; see instances for their current state"
                            ),
                            "instances": [_instance_info_to_dict(i) for i in snapshot],
                        }
                    }
                )
            except RegistrationRejectedError as e:
                # 断られた Worker は来ないので、待ち時間を使い切らずに理由を返す（#13）
                rec = e.rejection
                return _error_result(
                    {
                        "error": {
                            "code": "registration_rejected",
                            "message": str(e),
                            "rejection": {
                                "launch_token": rec.launch_token,
                                "pid": rec.pid,
                                "label": rec.label,
                                "code": rec.code,
                                "message": rec.message,
                            },
                        }
                    }
                )
            except RequestError as e:
                return _request_error_result(e)
            return _format_result(
                {
                    "ok": True,
                    "instance": _instance_info_to_dict(info),
                    "waited_s": round(loop.time() - started, 1),
                }
            )

        return await _with_client(gateway, op)

    # ------------------------------------------------------------
    # Layer Tools
    # ------------------------------------------------------------

    @mcp.tool(title="レイヤ一覧", annotations=_QUERY)
    async def qgis_list_layers(ctx: Context, instance: InstanceArg = None) -> ToolResult:
        """QGIS プロジェクトのレイヤ一覧を返す。"""
        return await _call(ctx, "qgis_list_layers", {}, instance=instance)

    @mcp.tool(title="レイヤ情報", annotations=_QUERY)
    async def qgis_get_layer_info(
        ctx: Context, layer_name: LayerNameArg, instance: InstanceArg = None
    ) -> ToolResult:
        """指定レイヤのメタデータを返す。"""
        return await _call(
            ctx,
            "qgis_get_layer_info",
            {"layer_name": layer_name},
            instance=instance,
        )

    @mcp.tool(title="フィーチャを選択", annotations=_MUTATE_SAFE)
    async def qgis_select_features(
        ctx: Context,
        layer_name: LayerNameArg,
        expression: str,
        wait: bool = True,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """式に一致するフィーチャを選択する（QGIS の式構文）。

        例: "population" > 1000

        wait は qgis_click_widget と同じ。wait=false では selected_count は返らない。
        """
        return await _call(
            ctx,
            "qgis_select_features",
            _with_wait({"layer_name": layer_name, "expression": expression}, wait),
            instance=instance,
        )

    @mcp.tool(title="選択中フィーチャを取得", annotations=_QUERY)
    async def qgis_get_selected_features(
        ctx: Context,
        layer_name: LayerNameArg,
        limit: int = 100,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """選択中フィーチャの属性を最大 limit 件返す。"""
        return await _call(
            ctx,
            "qgis_get_selected_features",
            {"layer_name": layer_name, "limit": limit},
            instance=instance,
        )

    # ------------------------------------------------------------
    # Python Execution
    # ------------------------------------------------------------

    @mcp.tool(title="Python を実行", annotations=_MUTATE_ARBITRARY)
    async def qgis_execute_python(
        ctx: Context,
        code: str,
        timeout_s: CallTimeoutArg = None,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """ホワイトリストで許可された Python コードを QGIS 内で実行する。

        値を受け取るには、コード内で `_result` に代入する。最終式の自動評価は
        行わないので、代入しなければ result_set=false で返る。ホワイトリストに
        無いコードは qgis_execute_with_permission を使う。コードの例外は
        code=python_error（details.traceback）。
        """
        return await _call(
            ctx, "qgis_execute_python", {"code": code}, instance=instance, timeout_s=timeout_s
        )

    @mcp.tool(title="許可付きで Python を実行", annotations=_MUTATE_ARBITRARY)
    async def qgis_execute_with_permission(
        ctx: Context,
        code: str,
        permission: PermissionArg,
        timeout_s: CallTimeoutArg = None,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """ユーザー許可付きで Python コードを実行する。

        permission は "once"（この 1 回だけ）/ "session"（この QGIS が動いている
        間）/ "cancel"（実行しない）。この引数はユーザーの判断を代弁するものなので、
        先に本人へ内容を示して確認すること。値の受け取り方は qgis_execute_python と
        同じで、`_result` に代入する。
        """
        return await _call(
            ctx,
            "qgis_execute_with_permission",
            {"code": code, "permission": permission},
            instance=instance,
            timeout_s=timeout_s,
        )

    @mcp.tool(title="ホワイトリストを取得", annotations=_QUERY)
    async def qgis_get_whitelist(ctx: Context, instance: InstanceArg = None) -> ToolResult:
        """現在のホワイトリスト内容を返す。"""
        return await _call(ctx, "qgis_get_whitelist", {}, instance=instance)

    @mcp.tool(title="セッション許可をクリア", annotations=_MUTATE_SAFE)
    async def qgis_clear_session_permissions(
        ctx: Context, instance: InstanceArg = None
    ) -> ToolResult:
        """セッション中に付与された実行許可をクリアする。"""
        return await _call(ctx, "qgis_clear_session_permissions", {}, instance=instance)

    # ------------------------------------------------------------
    # Screenshot & Canvas
    # ------------------------------------------------------------

    @mcp.tool(title="キャンバスを撮影", annotations=_MUTATE_SAFE)
    async def qgis_screenshot(
        ctx: Context,
        output_path: OutputPathArg = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        overwrite: OverwriteArg = False,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """マップキャンバスに今映っている画像を保存し、保存先のパスを返す。

        写るのはキャンバスだけ（メインウィンドウやダイアログは写らない）。サイズは
        キャンバス次第で、width / height はキャンバスの無い headless のときだけ効く。
        結果の width / height は保存した画像の実サイズ。範囲・サイズ・DPI を固定
        したいときは qgis_render_map を使う。地図が描き終わるまで最大 10 秒待ってから撮る。
        終わらなければ途中の画像を保存し、complete=false と warning を返すので、あとで
        撮り直す。まだ何も描いていないキャンバスは背景色だけの画像になる。
        プロジェクトもレイヤも開いていない QGIS はキャンバスの代わりにようこそ画面を
        出しているので、そのあいだは失敗する。
        """
        params: dict[str, Any] = {}
        if output_path is not None:
            params["output_path"] = output_path
        if width is not None:
            params["width"] = width
        if height is not None:
            params["height"] = height
        if overwrite:
            params["overwrite"] = True
        return await _call(ctx, "qgis_screenshot", params, instance=instance)

    @mcp.tool(title="地図を画像に描画", annotations=_MUTATE_SAFE)
    async def qgis_render_map(
        ctx: Context,
        output_path: OutputPathArg = None,
        extent: Annotated[
            Optional[list[float]],
            Field(
                description=(
                    "[xmin, ymin, xmax, ymax]（crs の座標）。省略時は今のキャンバスの範囲。"
                    "出力の縦横比に合わせて広げられ、実際に描いた範囲が結果の extent に入る。"
                )
            ),
        ] = None,
        crs: Annotated[
            Optional[str],
            Field(description="出力 CRS（例 'EPSG:3857'）。省略時はキャンバスの CRS。"),
        ] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        dpi: Optional[float] = None,
        layers: Annotated[
            Optional[list[str]],
            Field(
                description=(
                    "描画するレイヤ ID（先頭が最前面）。省略時はキャンバスに表示中のレイヤ。"
                    "ID は qgis_list_layers で分かる。"
                )
            ),
        ] = None,
        background_color: Annotated[
            Optional[str], Field(description="'#RRGGBB' / '#AARRGGBB' / 色名。")
        ] = None,
        antialiasing: bool = True,
        draw_labels: bool = True,
        draw_selection: bool = True,
        include_image: Annotated[
            bool,
            Field(
                description=(
                    "描画した PNG を結果に画像として添える。大きすぎる画像（675 KB 超）と、"
                    "別の機械の QGIS が描いた画像は添えず、inline_image に理由を返す"
                    "（保存先は path。QGIS の機械のパス）。"
                )
            ),
        ] = True,
        overwrite: OverwriteArg = False,
        timeout_s: CallTimeoutArg = None,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """範囲・CRS・サイズ・DPI・レイヤを指定して地図を PNG に描画する。

        qgis_screenshot と違い、キャンバスの大きさや画面の表示スケールに左右され
        ない。省略時は 800 x 600、96 dpi、今のキャンバスの範囲・CRS・表示中レイヤ。
        結果の render_errors はレイヤごとの描画エラー（画像には出ない失敗）。
        skipped_layers は描かれなかったレイヤと理由（壊れている invalid_layer、縮尺の
        範囲外 out_of_scale_range、範囲に無い outside_extent など）。空でなければ、
        画像にそのレイヤは写っていない。
        """
        params: dict[str, Any] = {
            "antialiasing": antialiasing,
            "draw_labels": draw_labels,
            "draw_selection": draw_selection,
        }
        optional = {
            "output_path": output_path,
            "extent": extent,
            "crs": crs,
            "width": width,
            "height": height,
            "dpi": dpi,
            "layers": layers,
            "background_color": background_color,
        }
        params.update({k: v for k, v in optional.items() if v is not None})
        if overwrite:
            params["overwrite"] = True
        return await _call(
            ctx,
            "qgis_render_map",
            params,
            instance=instance,
            timeout_s=timeout_s,
            present=(
                _image_presenter(_gateway_of(ctx), output_path) if include_image else _format_result
            ),
        )

    @mcp.tool(title="キャンバス範囲を取得", annotations=_QUERY)
    async def qgis_get_canvas_extent(ctx: Context, instance: InstanceArg = None) -> ToolResult:
        """現在のキャンバス範囲を返す。座標は地図の CRS（結果の crs）。"""
        return await _call(ctx, "qgis_get_canvas_extent", {}, instance=instance)

    @mcp.tool(title="キャンバス範囲を設定", annotations=_MUTATE_SAFE)
    async def qgis_set_canvas_extent(
        ctx: Context,
        xmin: float,
        ymin: float,
        xmax: float,
        ymax: float,
        wait: bool = True,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """キャンバス範囲を指定する。wait は qgis_click_widget と同じ。

        座標は地図の CRS（結果の crs。qgis_get_canvas_extent でも分かる）。キャンバスの
        縦横比に合わせて広がるので、結果の extent は変えたあとに読み直した範囲、
        requested_extent は頼んだ範囲。wait=false では extent は無い。幅か高さが 0 の
        範囲は invalid_argument。
        """
        return await _call(
            ctx,
            "qgis_set_canvas_extent",
            _with_wait({"xmin": xmin, "ymin": ymin, "xmax": xmax, "ymax": ymax}, wait),
            instance=instance,
        )

    @mcp.tool(title="残った状態を読む", annotations=_QUERY)
    async def qgis_get_leftover_state(
        ctx: Context,
        items: Optional[
            list[
                Literal[
                    "dialogs",
                    "popup",
                    "editing",
                    "editing_modified",
                    "map_tool",
                    "selection",
                    "layer_tree",
                    "layers",
                    "active_layer",
                    "project_dirty",
                    "message_bar",
                ]
            ]
        ] = None,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """作業のあとに確かめたい QGIS の状態を 1 回で読む（既定は全部）。

        見えているダイアログ（dialogs）、ポップアップ（popup）、編集中のレイヤと未保存の
        変更・取り消しの数（editing）、マップツール（map_tool）、レイヤごとの選択の数
        （selection）、レイヤツリーと凡例のチェック（layer_tree）、レイヤとグループ
        （layers）、アクティブレイヤ（active_layer）、プロジェクトの未保存（project_dirty）、
        メッセージバーの帯（message_bar。duration は自動で消えるまでの秒数で、0 は閉じる
        まで残る）。作業の前と後で読み比べると、閉じ忘れや戻し忘れが分かる。
        """
        params: dict[str, Any] = {} if items is None else {"items": items}
        return await _call(ctx, "qgis_get_leftover_state", params, instance=instance)

    @mcp.tool(title="キャンバスをマウスで操作", annotations=_MUTATE_ARBITRARY)
    async def qgis_canvas_mouse(
        ctx: Context,
        action: Literal["click", "double", "press", "release", "move", "drag", "wheel"] = "click",
        point: Optional[list[float]] = None,
        points: Optional[list[list[float]]] = None,
        button: Literal["left", "right", "middle"] = "left",
        modifiers: Optional[list[Literal["shift", "ctrl", "alt", "meta"]]] = None,
        crs: Optional[str] = None,
        pixel: bool = False,
        steps: Optional[int] = None,
        delta: Optional[int] = None,
        canvas: Optional[dict[str, Any]] = None,
        wait: bool = True,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """地図のキャンバスにマウスの操作を送る（マップツールが受け取る、人の操作と同じ形）。

        point は地図の座標 [x, y]（既定はキャンバスの CRS。crs を付ければその CRS、
        pixel=true なら viewport の画素）。範囲は qgis_get_canvas_extent で見てから決める。
        click はその位置へ動かしてから押して離す。double / press / release / move も
        同じ point を取る。drag は points（2 点以上）で、間を steps 回（既定 5）動かす。
        wheel は delta ノッチ（正で拡大）。地図の外の点は point_outside_canvas、
        ほかの widget（メッセージバーの帯など）が重なっている点は point_covered
        （covered_by に重なっている widget）。
        戻り値の map_point は、マップツールが受け取る地図の点（画素に丸めるので、
        頼んだ点から map_units_per_pixel の半分までずれる）。map_tool は今のマップ
        ツール。右クリックで作図を終えると属性のフォームを exec() で出すツールが
        あるので、そのときは wait=false にし、qgis_register_dialog_handler で答える。
        canvas はメイン以外のキャンバスの selector。
        """
        params: dict[str, Any] = {"action": action}
        for name, value in (
            ("point", point),
            ("points", points),
            ("modifiers", modifiers),
            ("crs", crs),
            ("steps", steps),
            ("delta", delta),
            ("canvas", canvas),
        ):
            if value is not None:
                params[name] = value
        if button != "left":
            params["button"] = button
        if pixel:
            params["pixel"] = True
        return await _call(
            ctx,
            "qgis_canvas_mouse",
            _with_wait(params, wait),
            instance=instance,
        )

    @mcp.tool(title="キーを押す", annotations=_MUTATE_ARBITRARY)
    async def qgis_press_key(
        ctx: Context,
        key: Optional[str] = None,
        text: Optional[str] = None,
        action: Literal["tap", "press", "release"] = "tap",
        modifiers: Optional[list[Literal["shift", "ctrl", "alt", "meta"]]] = None,
        target: Union[Literal["canvas", "focus"], dict[str, Any]] = "canvas",
        canvas: Optional[dict[str, Any]] = None,
        wait: bool = True,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """キーを送る（既定は地図のキャンバスへ。マップツールの keyPressEvent が受ける）。

        key は Qt のキーの名前（"Escape" / "Backspace" / "Delete" / "Return" / "Tab" /
        "Space" / "Left" / "F2" など）か 1 文字。text は打つ文字で、1 文字ずつ送る
        （回転のツールの角度の欄に "90" を打つ、など）。key と text はどちらか一方。
        action="press" / "release" で押しっぱなしにできる（QGIS のスペースキーを
        押している間のパンなど）。target は "canvas"（既定）/ "focus"（フォーカスの
        ある widget。無ければ no_focus_widget で、キャンバスへは回さない。qgis_fill の
        あとはフォーカスが無い）/ selector（人と同じく、その部品を押してフォーカスを
        移してから打つ。qgis_fill(commit=false) のあとの Enter などはこれ。フォーカスは
        そこに残る）。
        text の途中で送れなくなると失敗になり、details.keys_sent に送り終えた数が入る
        （そこまでは打たれている）。canvas へ送るときは、QGIS が後ろにあっても Ctrl+Z
        などのショートカットが効くように、その窓を Qt の中でアクティブにする。できなければ
        結果の warning に出る。
        """
        params: dict[str, Any] = {}
        for name, value in (
            ("key", key),
            ("text", text),
            ("modifiers", modifiers),
            ("canvas", canvas),
        ):
            if value is not None:
                params[name] = value
        if action != "tap":
            params["action"] = action
        if target != "canvas":
            params["target"] = target
        return await _call(
            ctx,
            "qgis_press_key",
            _with_wait(params, wait),
            instance=instance,
        )

    # ------------------------------------------------------------
    # UI Tools
    # ------------------------------------------------------------

    @mcp.tool(title="UI スナップショット", annotations=_QUERY)
    async def qgis_snapshot_ui(
        ctx: Context,
        max_depth: int = 8,
        include_invisible: bool = False,
        include_main_window: bool = False,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """UI ウィジェットツリーの JSON スナップショットを返す。

        既定ではモーダルと可視ダイアログ、開いているポップアップ（active_popup。
        メニューなら menu_items に項目の文言・有効か・チェックを返す）のみ。QGIS 本体の
        ツリーは巨大なので、include_main_window=true のときだけ含む。selector を
        組み立てる材料にする。
        リスト・表・ツリーは中身も返す（items / columns / rows、先頭 100 行・50 列まで、
        超えたら truncated）。パスワード欄は文字を返さない（masked）。
        """
        return await _call(
            ctx,
            "qgis_snapshot_ui",
            {
                "max_depth": max_depth,
                "include_invisible": include_invisible,
                "include_main_window": include_main_window,
            },
            instance=instance,
        )

    @mcp.tool(title="操作できるかを読む", annotations=_QUERY)
    async def qgis_check_actionability(
        ctx: Context,
        selector: SelectorArg,
        operation: Literal[
            "click",
            "close",
            "fill",
            "select",
            "check",
            "uncheck",
            "set_value",
            "blur",
            "press",
        ] = "click",
        instance: InstanceArg = None,
    ) -> ToolResult:
        """selector の widget が今、操作できる状態かを 1 回だけ読む（待たない）。

        exists（在るか）/ visible / enabled / not_covered（モーダルに隠れていないか）/
        editable（値を入れられるか。読み取り専用でないか）/ actionable（operation の
        ツールが今それを受け付けるか。click は visible と enabled と not_covered、値の操作は
        editable も、set_value は visible と not_covered を要らない）を返す。widget は
        当たった widget の要約、diagnostics は探し方の結果で、当たった数（match_count）や、複数に
        当たったときの候補（candidates）が入る。押せない・入れられない理由を
        調べるのに使う。状態が変わるのを待つなら qgis_wait_for。
        """
        params: dict[str, Any] = {"selector": selector}
        if operation != "click":
            params["operation"] = operation
        return await _call(ctx, "qgis_check_actionability", params, instance=instance)

    @mcp.tool(title="状態が変わるまで待つ", annotations=_QUERY)
    async def qgis_wait_for(
        ctx: Context,
        until: Annotated[
            WaitUntil,
            Field(
                description=(
                    "待つ条件。selector の widget が visible / hidden（見えない・無い）/ "
                    "enabled / disabled（あって無効。無ければ満たさない）/ actionable"
                    "（押せる）/ editable（値を入れられる）"
                    "になる。count は見えている widget の数が expected になる（0 で全部"
                    "閉じた。複数に当たる selector でよい）。text / text_contains は"
                    "文字が expected と一致する / を含む。value は値が expected になる。"
                    "checked / unchecked（チェックの状態が無い部品はどちらも満たさない）。"
                    "row_count は表・ツリー・リストの行数が expected。"
                    "text から row_count までは widget が無ければ満たさない"
                    "（observed.found=false）。"
                    "modal / modal_closed、popup / popup_closed はモーダルの窓・"
                    "ポップアップのメニューが出る / 閉じる（selector は付けない）。"
                )
            ),
        ],
        selector: Annotated[
            Optional[dict[str, Any]],
            Field(
                description=(
                    "対象ウィジェットの指定（qgis_click_widget と同じ形）。modal / "
                    "modal_closed / popup / popup_closed 以外では必須。text / "
                    "text_contains / value / checked / unchecked / row_count は "
                    "snapshot で探すので window / class_inherits は使えない。"
                )
            ),
        ] = None,
        expected: Annotated[
            Any,
            Field(
                description=(
                    "比べる値。count と row_count は数、text と text_contains は文字、"
                    "value は qgis_fill / qgis_select に入れるのと同じ形の値。"
                    "ほかの条件では付けない。"
                )
            ),
        ] = None,
        title_contains: Annotated[
            Optional[str],
            Field(
                description=(
                    "modal / popup で、題名にこれを含む窓・メニューだけを待つ。省くとどれでもよい。"
                )
            ),
        ] = None,
        timeout_s: Annotated[
            float,
            Field(description="待つ上限秒。", gt=0, le=WAIT_FOR_MAX_TIMEOUT_S),
        ] = WAIT_FOR_DEFAULT_TIMEOUT_S,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """QGIS の UI が条件を満たすまで待つ。

        qgis_snapshot_ui を呼び直して確かめる代わりに使う。条件は 0.25 秒ごとに
        確かめ、満たせば ok と待った秒数、最後に見たもの（observed）を返す。
        timeout_s までに満たさなければ isError と code=wait_timeout で、最後に
        見たものを details.observed に返す。selector が複数の widget に当たって
        1 つに決まらないと、待たずに code=selector_ambiguous（count を除く）。

        wait=false で押したボタンが窓を開く・閉じるのを待つ、処理が終わって
        ボタンが押せるようになるのを待つ、といった使い方をする。条件の意味は
        pytest の expect(locator).to_*() と同じなので、記録（qgis_record_*）
        から pytest に書き起こすときはそちらに置き換えられる。
        """
        if selector is not None:
            problem = selector_problem(selector)
            if problem is not None:
                return _error_result({"error": {"code": "invalid_selector", "message": problem}})
        problem = waiting.validate(until, selector, expected, title_contains)
        if problem is not None:
            return _error_result({"error": {"code": "invalid_params", "message": problem}})
        gateway = _gateway_of(ctx)
        target = _resolve_target(gateway, instance)

        async def op(client: AutomationClient) -> str | CallToolResult:
            try:
                return await _wait_for(
                    client, target, until, selector, expected, title_contains, timeout_s
                )
            except RequestError as e:
                return _request_error_result(e)
            except ValueError as e:  # selector の書き間違い。待っても直らない
                return _error_result({"error": {"code": "invalid_selector", "message": str(e)}})

        return await _with_client(gateway, op)

    @mcp.tool(title="ウィジェットをクリック", annotations=_MUTATE_ARBITRARY)
    async def qgis_click_widget(
        ctx: Context,
        selector: SelectorArg,
        wait: bool = True,
        kind: Literal["left", "double", "right"] = "left",
        cell: Optional[Union[dict[str, Any], int]] = None,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """UI ウィジェットをクリックする。

        見つからない・複数一致・無効などは tool error で返る
        （code は widget_not_found / selector_ambiguous / widget_disabled）。
        Qt のマウスのイベントで押すとき（cell 付き、kind が左以外、click() を持たない
        独自の部品の中心）、その点にほかの widget（メッセージバーの帯、別の窓など）が
        重なっていれば、人と同じく押せないので押さずに code=point_covered を返す
        （covered_by に重なっている widget）。コンボの左クリックは一覧を開くだけ
        （項目を選ぶのは qgis_select）。人のクリックと同じく、窓がアクティブになり、
        フォーカスはその部品に残る（scope='active_window' はその窓を指す。人が打ちかけて
        いた欄は確定される）。

        マウスで押すときは、その点の一番内側の部品に送る（pressed_widget）。どの部品も
        受け取らなければ accepted: false と hint が付く。メニューを持つ QAction は
        メニューバーの位置を押して開く（続けて scope='popup' で項目を選ぶ）。開けなければ
        menu_not_opened、中心に項目の無いメニューバーやタブの並びは no_item_at_point。

        kind は left（既定）/ double / right。cell は表・ツリー・リストの行で、
        {"row": N} か {"text": セルの文字, "column": 見出しの名前か番号}（column を
        省くと全列から探す）。ツリーの子の行は {"path": ["グループ", "レイヤ"]}（各段は
        文字か番号。畳まれた段は開いてから押す）。cell 付きならそのセルの位置に、kind
        が左以外なら Qt のマウスのイベントで押す。right は customContextMenuRequested
        も出す。右クリックで開くメニューは exec() で止まるので wait=false にし、
        scope='popup' で項目を選ぶ。

        wait=false は処理を QGIS 側に積んですぐ返す（queued: true）。押すと確認
        （QMessageBox.question など）を exec() で出す操作は、確認が閉じるまで
        返らず時間切れになるので、wait=false にして確認には
        qgis_register_dialog_handler（action="button"）で答える。積んだ処理の
        失敗は qgis_get_recent_exceptions に残る。

        Windows の OS のファイルダイアログ（QFileDialog.getOpenFileName などの既定）は
        Qt のウィジェットではないので、ファイルを選ぶことも、ボタンを押すこともできない。
        qgis_snapshot_ui には中身の無い QFileDialog として出る。
        qgis_close_widget（{"class": "QFileDialog"}）で閉じる（キャンセルと同じ）。パスの欄が
        QgsFileWidget なら、ダイアログを開かずに qgis_fill でパスを入れる。
        """
        params: dict[str, Any] = {"selector": selector}
        if kind != "left":
            params["kind"] = kind
        if cell is not None:
            params["cell"] = cell
        return await _call(
            ctx,
            "qgis_click_widget",
            _with_wait(params, wait),
            instance=instance,
        )

    @mcp.tool(title="表の行を読む", annotations=_QUERY)
    async def qgis_read_rows(
        ctx: Context,
        selector: SelectorArg,
        start: int = 0,
        max_rows: Optional[int] = None,
        path: Optional[list[Union[str, int]]] = None,
        role: Union[str, int] = "display",
        cell: Optional[Union[dict[str, Any], int]] = None,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """表・ツリー・リストの行を読む（snapshot の 100 行の上限なし）。

        1 回に 1000 行まで。残りは start を進めて読む（row_count が全体の行数）。path は
        ツリーの段（["グループ", "レイヤ"] など）で、その段の子の行を読む。role は読む値で、
        display（既定）/ edit / user（行に持たせた ID など）/ check（checked / unchecked /
        partial）/ tooltip、または Qt のロールの番号。

        cell は 1 つのセルだけ読む（qgis_click_widget の cell と同じ形。start / max_rows /
        path とは一緒に使わない）。{"cell": {"row", "column", "path"}, "value": 値} を返す。
        ツリーの行のチェックを確かめるなら role="check"。
        """
        params: dict[str, Any] = {"selector": selector, "role": role}
        if cell is not None:
            params["cell"] = cell
        if start:  # 0 は既定なので送らない。cell と一緒なら Worker が断る
            params["start"] = start
        if max_rows is not None:
            params["max_rows"] = max_rows
        if path is not None:
            params["path"] = path
        return await _call(ctx, "qgis_read_rows", params, instance=instance)

    @mcp.tool(title="窓を閉じる", annotations=_MUTATE_ARBITRARY)
    async def qgis_close_widget(
        ctx: Context,
        selector: SelectorArg,
        wait: bool = True,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """selector の widget の窓を、人が × を押したときと同じく閉じる。

        closeEvent が走る（QDialog なら reject 相当）。closeEvent で閉じるのを断った窓は
        closed: false（失敗ではない）。閉じるときに確認を exec() で出す窓は wait=false
        にし、確認には qgis_register_dialog_handler で答える。QGIS のメインウィンドウは
        閉じない（widget_not_closable）。
        """
        return await _call(
            ctx,
            "qgis_close_widget",
            _with_wait({"selector": selector}, wait),
            instance=instance,
        )

    # 値の操作は pytest の Locator のメソッドと 1 対 1（ADR-0007 D1）。記録から pytest へ
    # 書き起こすとき、名前をそのまま置き換えれば済む

    @mcp.tool(title="入力欄に値を入れる", annotations=_MUTATE_WIDGET_INPUT)
    async def qgis_fill(
        ctx: Context,
        selector: SelectorArg,
        value: Any,
        wait: bool = True,
        verify: bool = True,
        commit: bool = True,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """入力欄に人と同じく打ち、欄を離れる。人の代わりに打つときはこれ（Locator の fill）。

        入力欄（LineEdit / TextEdit）・スピンボックス・日付（"yyyy-MM-dd"）・時刻
        （"HH:mm:ss"）・日時（"yyyy-MM-ddTHH:mm:ss"）・QGIS のファイル・フォルダ選択の部品
        （QgsFileWidget。パスの文字列で、ダイアログを開かずに入る）が相手。ほかの部品は
        wrong_method（hint に合うツール）。見えない部品は widget_not_visible、モーダルの裏は
        widget_covered（タブを開く・モーダルを閉じる・qgis_wait_for(until="actionable") で
        待つ）、読み取り専用は widget_readonly。入れたあとの値を value_after に返し、頼んだ値と
        違えば value_not_applied（verify=false で比べない）。

        人が欄を押して打ち、欄を離れたのと同じ合図が出る（確定の editingFinished も）。
        途中の入力（validator が受け付けない形）は input_not_acceptable、表示の書式で
        打てない日付は no_user_path。commit=false は欄に残る（補完の候補を見る、
        qgis_press_key で Enter を押すなど）。離れるには qgis_blur。操作のあと、元の
        アクティブな窓とフォーカスへ戻す（人が QGIS で打っていた欄へ打鍵が戻る）。

        wait=false は値を入れる処理を積んですぐ返す（値の変更で確認が出る場合。
        qgis_click_widget と同じ）。積んだ処理の失敗は qgis_get_recent_exceptions に残る。
        """
        return await _value_operation(
            ctx, "qgis_fill", selector, value, wait, verify, None, instance, commit=commit
        )

    @mcp.tool(title="欄を離れる", annotations=_MUTATE_WIDGET_VALUE)
    async def qgis_blur(
        ctx: Context,
        selector: SelectorArg,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """欄を離れる（qgis_fill(commit=false) のあと。Locator の blur）。

        qgis_fill の確定と同じく、補完の一覧を閉じてから離れ、editingFinished が出る。
        フォーカスがその部品の中に無ければ何もしない（left: false）。途中の入力なら
        input_not_acceptable。
        """
        return await _call(
            ctx,
            "qgis_blur",
            {"selector": selector},
            instance=instance,
        )

    @mcp.tool(title="項目・タブ・行を選ぶ", annotations=_MUTATE_WIDGET_INPUT)
    async def qgis_select(
        ctx: Context,
        selector: SelectorArg,
        value: Any,
        wait: bool = True,
        verify: bool = True,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """コンボの項目・タブ・表やツリーやリストの行を選ぶ（Locator の select）。

        value はコンボなら項目の文字か番号、タブなら名前か番号、行なら番号か
        {"text": セルの文字, "column": 見出し}、ツリーの子の行は {"path": [段, ...]}
        （畳まれた段は開く）。候補に無ければ combo_item_not_found / tab_not_found /
        row_not_found など。ほかの部品は wrong_method。見えない・覆われている・
        wait / verify は qgis_fill と同じ。

        人と同じ道で選ぶ（コンボは一覧を開いて Return で activated、タブ・行はその位置に
        マウスで clicked）。無効・隠れた項目やタブは item_disabled / item_hidden。
        QgsCheckableComboBox は no_user_path。操作のあと元の窓とフォーカスへ戻す。
        """
        return await _value_operation(
            ctx, "qgis_select", selector, value, wait, verify, None, instance
        )

    @mcp.tool(title="チェックを付ける", annotations=_MUTATE_WIDGET_INPUT)
    async def qgis_check(
        ctx: Context,
        selector: SelectorArg,
        wait: bool = True,
        verify: bool = True,
        cell: Optional[Union[dict[str, Any], int]] = None,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """チェックボックス・ラジオボタン・チェックの付く QGroupBox のチェックを付ける。

        cell 付きなら、表・ツリー・リストのその行のチェックを付ける（cell の形は
        qgis_click_widget と同じ。ツリーの子の行は {"path": [...]}、QGIS のレイヤツリーの
        凡例の分類もこれで指す）。人がチェックを押せる行だけで、押せなければ
        cell_not_checkable / cell_disabled / column_hidden。値は "checked" /
        "unchecked" / "partial" で返る。チェックできない部品は wrong_method。
        人と同じく押す（clicked が出る。行はチェックの印の位置）。すでに付いていれば何もしない。
        """
        return await _value_operation(
            ctx, "qgis_check", selector, None, wait, verify, cell, instance
        )

    @mcp.tool(title="チェックを外す", annotations=_MUTATE_WIDGET_INPUT)
    async def qgis_uncheck(
        ctx: Context,
        selector: SelectorArg,
        wait: bool = True,
        verify: bool = True,
        cell: Optional[Union[dict[str, Any], int]] = None,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """チェックを外す（Locator の uncheck）。cell は qgis_check と同じ。

        グループの中で排他のラジオボタンは外せない（value_not_applied）。
        """
        return await _value_operation(
            ctx, "qgis_uncheck", selector, None, wait, verify, cell, instance
        )

    @mcp.tool(title="プログラムから値を入れる（前提作り）", annotations=_MUTATE_WIDGET_VALUE)
    async def qgis_set_value(
        ctx: Context,
        selector: SelectorArg,
        value: Any,
        wait: bool = True,
        verify: bool = True,
        cell: Optional[Union[dict[str, Any], int]] = None,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """プログラムから値を入れる。アプリは人の操作のようには反応しない（前提作り専用）。

        人の操作の合図（activated・確定など）は出ない（Locator の set_value）。
        AI が人の代わりに操作するときは使わない（qgis_fill / qgis_select / qgis_check /
        qgis_uncheck を使う）。部品の setter を呼ぶので、入力欄の isModified() は false に
        なり、元に戻す履歴は消える。見えるか・モーダルに覆われているかは確かめない
        （見えていないタブの欄に前提を入れられる）。無効は widget_disabled、読み取り専用は
        widget_readonly。

        value は対象の種類から解釈する（qgis_fill / qgis_select と同じ形。CheckBox は
        true / false）。cell 付きなら行のチェックを付け外す（value は true / false、cell は
        qgis_check と同じ）。入れたあとの値を value_after に返し、頼んだ値と違えば
        value_not_applied（verify=false で比べない）。wait は qgis_fill と同じ。
        """
        return await _value_operation(
            ctx, "qgis_set_value", selector, value, wait, verify, cell, instance
        )

    async def _value_operation(
        ctx: Context,
        command: str,
        selector: dict[str, Any],
        value: Any,
        wait: bool,
        verify: bool,
        cell: dict[str, Any] | int | None,
        instance: str | None,
        *,
        commit: bool = True,
    ) -> str | CallToolResult:
        params: dict[str, Any] = {"selector": selector}
        if command not in ("qgis_check", "qgis_uncheck"):
            params["value"] = value
        if not verify:
            params["verify"] = False
        if not commit:
            params["commit"] = False
        if cell is not None:
            params["cell"] = cell
        return await _call(
            ctx,
            command,
            _with_wait(params, wait),
            instance=instance,
        )

    # ------------------------------------------------------------
    # Dialog Handlers（ADR-0002: modal が出たときの自動処理）
    # ------------------------------------------------------------

    @mcp.tool(title="ダイアログ自動処理を登録", annotations=_MUTATE_STANDING_RULE)
    async def qgis_register_dialog_handler(
        ctx: Context,
        name: str,
        predicate: DialogPredicateArg,
        action: Literal["accept", "reject", "close", "button"],
        once: bool = False,
        button: Optional[str] = None,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """モーダルダイアログが出たときの自動処理を登録する。

        以後、predicate に一致する modal が現れるたびに action を適用する。
        同じ name で登録し直すと上書きされる。once=true なら 1 度発火した
        時点で自動的に解除される。wait=false の操作の確認に答えるなら、登録は操作の
        前でも後でもよい。

        action="button" は button のボタンを押す。button は標準ボタン名
        （"Ok" / "Yes" / "No" / "Cancel" / "Save" / "Discard" など）か、ボタンの
        文言。QMessageBox の「OK で進む」処理には accept ではなくこれを使う
        （accept では exec() が Ok を返さない）。ウィザードや進み具合の窓など、標準の
        ボタン入れの無い窓は、見えているボタンを文言で探す。ボタンが無いか、同じ文言の
        ボタンが 2 つ以上あれば何もせず、qgis_get_recent_exceptions に残る。

        ポップアップ（QMenu.exec() のメニューなど）は predicate に "popup": true を
        書いた handler だけが扱う。action は "button"（button に選ぶ項目の文言）か
        "close"。
        """
        params: dict[str, Any] = {
            "name": name,
            "predicate": predicate,
            "action": action,
            "once": once,
        }
        if button is not None:
            params["button"] = button
        return await _call(ctx, "qgis_register_dialog_handler", params, instance=instance)

    @mcp.tool(title="ダイアログ自動処理を解除", annotations=_MUTATE_SAFE)
    async def qgis_unregister_dialog_handler(
        ctx: Context, name: str, instance: InstanceArg = None
    ) -> ToolResult:
        """登録済みのダイアログ自動処理を name で解除する。

        その name が無ければ（once で使い切ったときも）dialog_handler_not_found。
        """
        return await _call(ctx, "qgis_unregister_dialog_handler", {"name": name}, instance=instance)

    @mcp.tool(title="ダイアログ自動処理の一覧", annotations=_QUERY)
    async def qgis_list_dialog_handlers(ctx: Context, instance: InstanceArg = None) -> ToolResult:
        """登録済みのダイアログ自動処理を一覧する。"""
        return await _call(ctx, "qgis_list_dialog_handlers", {}, instance=instance)

    @mcp.tool(title="ダイアログ自動処理を全解除", annotations=_MUTATE_SAFE)
    async def qgis_clear_dialog_handlers(ctx: Context, instance: InstanceArg = None) -> ToolResult:
        """登録済みのダイアログ自動処理をすべて解除する（teardown 用）。"""
        return await _call(ctx, "qgis_clear_dialog_handlers", {}, instance=instance)

    # ------------------------------------------------------------
    # 操作記録（#8）
    # ------------------------------------------------------------

    @mcp.tool(title="操作の記録を始める", annotations=_RECORDING)
    async def qgis_record_start(
        ctx: Context,
        name: Annotated[
            str,
            Field(
                description=(
                    "記録の名前（ファイル名に入る。英数・'-'・'_' 以外は '_' になる）。"
                    "保存先はこちらでは選べない。"
                )
            ),
        ],
    ) -> ToolResult:
        """これ以降のツール呼び出しを JSONL に記録し始める。

        探索した手順を pytest の E2E テストに書き起こすときの元資料にする。形式は
        pytest の診断バンドルの actions.jsonl と同じ（command / params / result /
        error / instance / duration_ms / step_path）。結果の path が保存先。
        記録中に呼ぶと、前の記録を閉じて新しく始める。
        """
        gateway = _gateway_of(ctx)
        try:
            return _format_result(gateway.recorder.start(name))
        except OSError as e:
            return _error_result({"error": {"code": "record_failed", "message": str(e)}})

    @mcp.tool(title="記録に区切りを付ける", annotations=_RECORDING)
    async def qgis_record_step(
        ctx: Context,
        name: Annotated[
            str,
            Field(description="これ以降の記録に付けるステップ名（step_path）。空文字で解除。"),
        ],
    ) -> ToolResult:
        """これ以降の記録をステップ name に属させる（例: 'レイヤを開く'）。"""
        gateway = _gateway_of(ctx)
        return _format_result(gateway.recorder.step(name))

    @mcp.tool(title="操作の記録を止める", annotations=_RECORDING)
    async def qgis_record_stop(ctx: Context) -> ToolResult:
        """記録を止め、保存先の path と記録した件数（actions）を返す。"""
        gateway = _gateway_of(ctx)
        return _format_result(gateway.recorder.stop())

    # ------------------------------------------------------------
    # 操作の裏で起きたこと（未捕捉例外・QgsMessageLog）
    # ------------------------------------------------------------

    @mcp.tool(title="未捕捉の例外を取得", annotations=_QUERY)
    async def qgis_get_recent_exceptions(
        ctx: Context,
        limit: Annotated[Optional[int], Field(description="末尾 N 件だけ返す。")] = None,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """QGIS 内で誰にも捕まらなかった Python 例外（Qt の slot 内のもの等）を古い順に返す。

        画面には出ず stderr に流れるだけの失敗。操作の後に確かめる。各要素は
        ts / type / message / traceback / thread。
        """
        params: dict[str, Any] = {} if limit is None else {"limit": limit}
        return await _call(ctx, "qgis_get_recent_exceptions", params, instance=instance)

    @mcp.tool(title="未捕捉の例外の記録を消去", annotations=_MUTATE_SAFE)
    async def qgis_clear_recent_exceptions(
        ctx: Context, instance: InstanceArg = None
    ) -> ToolResult:
        """未捕捉の例外の記録を空にする。確かめたい操作の前に呼ぶ。"""
        return await _call(ctx, "qgis_clear_recent_exceptions", {}, instance=instance)

    @mcp.tool(title="ログメッセージを取得", annotations=_QUERY)
    async def qgis_get_recent_messages(
        ctx: Context,
        min_level: Annotated[
            Optional[Literal["info", "warning", "critical"]],
            Field(description="これ以上の重さだけ。裏のエラーを見るなら 'critical'。"),
        ] = None,
        tags: Annotated[
            Optional[list[str]],
            Field(description="このタグ（ログのタブ名）のどれかに一致するもの。"),
        ] = None,
        sources: Annotated[
            Optional[list[Literal["log", "message_bar"]]],
            Field(description="'message_bar' でメッセージバーに出たものだけに絞る。"),
        ] = None,
        after_seq: Annotated[
            Optional[int],
            Field(
                description=(
                    "この通し番号より後のものだけ。前回の結果の last_seq を渡すと、"
                    "それ以降に増えた分だけが返る。"
                )
            ),
        ] = None,
        limit: Annotated[Optional[int], Field(description="絞り込んだ後の末尾 N 件。")] = None,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """QGIS の QgsMessageLog（ログメッセージパネル）に流れたメッセージを古い順に返す。

        例外を捕まえてログに書くプラグインの失敗は、画面にも例外にも出ずここにだけ
        残る。メッセージバーに出たものも source='message_bar' で入る。各要素は
        seq / ts / level / tag / message / source / thread、結果の last_seq は
        最後の通し番号。QGIS の起動直後、このプラグインより先に読まれた
        プラグインの初期化中のメッセージは入らない。
        """
        optional = {
            "min_level": min_level,
            "tags": tags,
            "sources": sources,
            "after_seq": after_seq,
            "limit": limit,
        }
        params = {k: v for k, v in optional.items() if v is not None}
        return await _call(ctx, "qgis_get_recent_messages", params, instance=instance)

    @mcp.tool(title="ログメッセージの記録を消去", annotations=_MUTATE_SAFE)
    async def qgis_clear_recent_messages(ctx: Context, instance: InstanceArg = None) -> ToolResult:
        """ログメッセージの記録を空にする（通し番号は戻らない）。"""
        return await _call(ctx, "qgis_clear_recent_messages", {}, instance=instance)


# ============================================================
# selector 解決（クライアント側簡易版）
# ============================================================


def _instance_info_to_dict(info: Any) -> dict[str, Any]:
    """`InstanceInfo` dataclass を dict に変換（JSON シリアライズ用）。"""
    plugin_version = getattr(info, "package_version", None)
    d: dict[str, Any] = {
        "instance_id": info.instance_id,
        "label": info.label,
        "pid": info.pid,
        "project": info.project,
        "state": info.state,
        "last_seen_ago": info.last_seen_ago,
        "grace_expires_in": info.grace_expires_in,
        # #17: QGIS のプラグインのライブラリの指紋。gateway 自身の指紋は serverInfo
        # と同じく gateway.log に出る。旧プラグインでは null
        "source_fingerprint": getattr(info, "source_fingerprint", None),
        # その QGIS のプラグインの版
        "package_version": plugin_version,
    }
    if plugin_version is not None and plugin_version != __version__:
        d["version_note"] = (
            f"The plugin in this QGIS is qgis-puppeteer {plugin_version}, but this MCP server is "
            f"{__version__}. Tools and parameters that only one of them has will fail. "
            "To fix it, install the same version in every QGIS profile and restart."
        )
    return d


def _resolve_selector(selector: str, instances: list[Any]) -> Any | None:
    """selector → InstanceInfo（曖昧・不在は None）。

    ADR-0005 H-1: 解決順は Hub と共有する純関数 ``select_by_selector`` に
    一本化（client 側 mirror の drift を排除）。1 件一致のみ採用。
    """
    matched = select_by_selector(selector, instances)
    return matched[0] if len(matched) == 1 else None


def _stable_sticky_selector(info: Any) -> str:
    """ADR-0005 D3: sticky に保持する安定キーを選ぶ。

    優先度: ``launch_token``（決定的・再起動跨ぎで helper が再注入）>
    **明示指定された** ``label``（人間ロール・SUPERSEDE で再起動跨ぎ追従）>
    ``instance_id``（最後の手段。auto-label は再起動で別値になり sticky が
    roam するため使わない＝ADR-0005 D3 の「contract が無ければ凍結退避」）。
    """
    token = getattr(info, "launch_token", None)
    if token:
        return str(token)
    label = getattr(info, "label", None)
    if label and getattr(info, "label_explicit", False):
        return str(label)
    return str(info.instance_id)


# ============================================================
# stdio エントリポイント
# ============================================================


def main() -> int:
    """`python -m qgis_puppeteer.gateways.mcp` から呼ばれる。

    MCPServer を stdio で run する。Claude Desktop がこのプロセスを spawn する。
    """
    fmt = "%(asctime)s %(name)s %(levelname)s %(message)s"
    logging.basicConfig(
        level=os.environ.get("QPUPPETEER_LOG_LEVEL", "INFO"),
        format=fmt,
        stream=sys.stderr,
    )
    # stderr は MCP クライアントが飲み込んで呼び出し側からは見えない（Claude Code
    # はイベントだけ jsonl に残し、traceback は捨てる）。同じ内容をファイルにも
    # 書く。想定外の例外の traceback もここに来る。
    log_path = _gateway_log_path()
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(
            log_path, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        fh.setFormatter(logging.Formatter(fmt))
        logging.getLogger().addHandler(fh)
        logger.info("Gateway log file: %s", log_path)
    except OSError:  # pragma: no cover - 書けなくても動作は続ける
        logger.warning("Could not open gateway log file %s", log_path, exc_info=True)
    # どのビルドが応答しているかを 1 行で照合できるように名乗る。
    # gateway が二重に立っていた事故（Desktop の shared pool と .mcp.json）で、
    # ログファイルの有無だけでは版を取り違えた。
    version, source = _install_source()
    from qgis_puppeteer._fingerprint import source_fingerprint

    logger.info(
        "Gateway qgis-puppeteer %s, %s, code at %s, fingerprint %s, pid %d, python %s",
        version or "?",
        source,
        Path(__file__).resolve().parent.parent,
        source_fingerprint(),  # #17: qgis_list_instances の source_fingerprint と比べる
        os.getpid(),
        sys.version.split()[0],
    )
    # つなぐ先と、そこにいる Hub の版（版が違えば、ここで気づける）
    logger.info("Hub file: %s", describe_hub_file(resolve_hub_file_path()))
    gateway = build_gateway()
    gateway.run()  # デフォルト transport=stdio
    return 0


if __name__ == "__main__":
    sys.exit(main())
