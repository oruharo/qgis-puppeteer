"""使う QGIS を選ぶツールと、使えるようになるまで待つツール。"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from qgis_puppeteer._version import __version__
from qgis_puppeteer.client import AutomationClient, RegistrationRejectedError, RequestError
from qgis_puppeteer.gateways._mcp_server import CallToolResult, Context, Field
from qgis_puppeteer.gateways.calls import (
    QUERY_HINT,
    SAFE_HINT,
    InstanceArg,
    ToolDecorator,
    ToolResult,
    resolve_target,
    with_client,
)
from qgis_puppeteer.gateways.connection import connect_or_exc, gateway_of
from qgis_puppeteer.gateways.results import error_result, format_result, request_error_result
from qgis_puppeteer.hub_state import select_by_selector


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


def register(tool: ToolDecorator) -> None:
    @tool(title="QGIS インスタンス一覧", annotations=QUERY_HINT)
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
        gateway = gateway_of(ctx)

        async def op(client: AutomationClient) -> str | CallToolResult:
            instances = await client.list_instances(include_disconnected=True)
            return format_result([_instance_info_to_dict(i) for i in instances])

        return await with_client(gateway, op)

    @tool(title="使用する QGIS インスタンスを選ぶ", annotations=SAFE_HINT)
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
        gateway = gateway_of(ctx)

        async def op(client: AutomationClient) -> str | CallToolResult:
            all_instances = await client.list_instances(include_disconnected=True)
            connected = [i for i in all_instances if i.state != "disconnected"]
            resolved = _resolve_selector(selector, connected)
            if resolved is None:
                disconnected = [i for i in all_instances if i.state == "disconnected"]
                in_grace = select_by_selector(selector, disconnected)
                if in_grace:
                    first = in_grace[0]
                    return error_result(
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
                return error_result(
                    {
                        "error": {
                            "code": "instance_not_found",
                            "message": f"No instance matches {selector!r}",
                            "candidates": [_instance_info_to_dict(i) for i in connected],
                        }
                    }
                )
            gateway.current_instance = _stable_sticky_selector(resolved)
            return format_result(
                {
                    "ok": True,
                    "current": _instance_info_to_dict(resolved),
                    "sticky_selector": gateway.current_instance,
                }
            )

        return await with_client(gateway, op)

    @tool(title="QGIS が使えるまで待つ", annotations=QUERY_HINT)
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
        gateway = gateway_of(ctx)
        target = resolve_target(gateway, instance)
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = started + timeout_s

        # Hub がまだ listen していない間はここで待つ。起動直後に「まずこれを呼べ」と
        # 言っている以上、1 回目が hub_unreachable で落ちるのでは説明と合わない。
        while True:
            exc = await connect_or_exc(gateway)
            if not isinstance(exc, BaseException):
                break
            remaining = deadline - loop.time()
            if remaining <= 0:
                return error_result(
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
                return error_result(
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
                return error_result(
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
                return request_error_result(e)
            return format_result(
                {
                    "ok": True,
                    "instance": _instance_info_to_dict(info),
                    "waited_s": round(loop.time() - started, 1),
                }
            )

        return await with_client(gateway, op)
