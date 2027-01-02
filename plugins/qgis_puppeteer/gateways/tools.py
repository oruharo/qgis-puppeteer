"""命令の表（``qgis_puppeteer.commands``）から作るツール。

ツールを足すには、表に足すだけでよい。表に無い引数を持つのは ``qgis_render_map`` だけで、
描いた画像を添えるかどうかを選ぶ。
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Annotated, Any

from qgis_puppeteer import commands
from qgis_puppeteer.commands import COMMANDS, REQUIRED, Command, Param
from qgis_puppeteer.gateways._mcp_server import CallToolResult, Context, Field, ToolAnnotations
from qgis_puppeteer.gateways.calls import (
    QUERY_HINT,
    SAFE_HINT,
    CallTimeoutArg,
    InstanceArg,
    ToolDecorator,
    call_command,
)
from qgis_puppeteer.gateways.connection import GatewayContext, gateway_of
from qgis_puppeteer.gateways.images import image_presenter
from qgis_puppeteer.gateways.results import format_result

_HINTS = {
    commands.QUERY: QUERY_HINT,
    commands.SAFE: SAFE_HINT,
    commands.ARBITRARY: ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True
    ),
    commands.WIDGET_VALUE: ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True
    ),
    commands.WIDGET_INPUT: ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True
    ),
    commands.STANDING_RULE: ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
    ),
}

Present = Callable[[Any], "str | CallToolResult"]

_INCLUDE_IMAGE = Param(
    "include_image",
    bool,
    True,
    description=(
        "描画した PNG を結果に画像として添える。大きすぎる画像（675 KB 超）と、"
        "別の機械の QGIS が描いた画像は添えず、inline_image に理由を返す"
        "（保存先は path。QGIS の機械のパス）。"
    ),
)


def _attach_image(gateway: GatewayContext, arguments: dict[str, Any]) -> Present:
    if arguments.pop(_INCLUDE_IMAGE.name, True):
        return image_presenter(gateway, arguments.get("output_path"))
    return format_result


# 命令 → 表に足す引数と、成功した結果の見せ方を決める関数（足した引数は、ここで取り除く）
_EXTRAS: dict[str, tuple[Param, Callable[[GatewayContext, dict[str, Any]], Present]]] = {
    "qgis_render_map": (_INCLUDE_IMAGE, _attach_image),
}


def register(tool: ToolDecorator) -> None:
    for command in COMMANDS.values():
        if command.title is not None:
            tool(title=command.title, annotations=_HINTS[command.effect])(_function_of(command))


def _function_of(command: Command) -> Callable[..., Any]:
    """``command`` を呼ぶ関数。引数は、表のとおりの注釈と既定値を付けて見せる。"""
    params = list(command.params)
    extra = _EXTRAS.get(command.name)
    if extra is not None:
        params.append(extra[0])
    defaults = {param.name: param.default for param in params}
    always = {param.name: param.default for param in params if param.always_sent}

    async def call(ctx: Context, **arguments: Any) -> Any:
        instance = arguments.pop("instance", None)
        timeout_s = arguments.pop("timeout_s", None)
        present = format_result if extra is None else extra[1](gateway_of(ctx), arguments)
        # 見せている既定値と同じものは送らない。書かなかったのと同じ意味なのに、その引数を知らない
        # 古い版の Worker や、ほかの引数と一緒に使えない引数（cell と start）で断られてしまう
        given = {k: v for k, v in arguments.items() if defaults[k] is REQUIRED or v != defaults[k]}
        given = {**always, **given}
        return await call_command(
            ctx, command.name, given, instance=instance, timeout_s=timeout_s, present=present
        )

    shown = [inspect.Parameter("ctx", inspect.Parameter.KEYWORD_ONLY, annotation=Context)]
    shown += [_shown(param) for param in params]
    if command.may_take_long:
        shown.append(_shown(Param("timeout_s", CallTimeoutArg, None)))
    shown.append(_shown(Param("instance", InstanceArg, None)))
    call.__name__ = command.name
    call.__doc__ = command.description.strip()
    call.__signature__ = inspect.Signature(shown)  # pyright: ignore[reportFunctionMemberAccess]
    call.__annotations__ = {param.name: param.annotation for param in shown}
    return call


def _shown(param: Param) -> inspect.Parameter:
    annotation = param.type
    if param.description is not None:
        annotation = Annotated[annotation, Field(description=param.description)]
    default = inspect.Parameter.empty if param.required else param.default
    return inspect.Parameter(
        param.name, inspect.Parameter.KEYWORD_ONLY, default=default, annotation=annotation
    )
