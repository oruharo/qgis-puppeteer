"""操作を記録するツール（#8）。QGIS には触らない。"""

from __future__ import annotations

from typing import Annotated

from qgis_puppeteer.gateways._mcp_server import Context, Field, ToolAnnotations
from qgis_puppeteer.gateways.calls import ToolDecorator, ToolResult
from qgis_puppeteer.gateways.connection import gateway_of
from qgis_puppeteer.gateways.results import error_result, format_result

_RECORDING = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)


def register(tool: ToolDecorator) -> None:
    @tool(title="操作の記録を始める", annotations=_RECORDING)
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
        記録中に呼ぶと、前の記録を閉じて新しく始める（始められなければ、前の記録を続ける）。
        """
        gateway = gateway_of(ctx)
        try:
            return format_result(gateway.recorder.start(name))
        except OSError as e:
            message = str(e)
            if gateway.recorder.active:
                message += " (the recording that was running goes on)"
            return error_result({"error": {"code": "record_failed", "message": message}})

    @tool(title="記録に区切りを付ける", annotations=_RECORDING)
    async def qgis_record_step(
        ctx: Context,
        name: Annotated[
            str,
            Field(description="これ以降の記録に付けるステップ名（step_path）。空文字で解除。"),
        ],
    ) -> ToolResult:
        """これ以降の記録をステップ name に属させる（例: 'レイヤを開く'）。"""
        gateway = gateway_of(ctx)
        return format_result(gateway.recorder.step(name))

    @tool(title="操作の記録を止める", annotations=_RECORDING)
    async def qgis_record_stop(ctx: Context) -> ToolResult:
        """記録を止め、保存先の path と記録した件数（actions）を返す。

        書けなかった呼び出しがあれば not_written に件数が入る。
        """
        gateway = gateway_of(ctx)
        return format_result(gateway.recorder.stop())
