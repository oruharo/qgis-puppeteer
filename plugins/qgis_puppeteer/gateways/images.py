"""QGIS が保存した画像を、ツールの結果に添える。"""

from __future__ import annotations

import base64
import os
import time
from collections.abc import Callable
from typing import Any

from qgis_puppeteer.gateways._mcp_server import CallToolResult, ImageContent, TextContent
from qgis_puppeteer.gateways.connection import GatewayContext
from qgis_puppeteer.gateways.results import format_result

# 画像を本文に添える上限。これを超える PNG はパスだけ返す。Claude Desktop は、結果が
# 約 1 MB（1,048,576 文字）を超えると結果ごと捨てるという報告がある。base64 は 4/3 倍に
# なるので、900,000 文字に収まる大きさにする（残りは本文の JSON の分）。
MAX_INLINE_IMAGE_BYTES = 675_000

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


def image_presenter(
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
            return format_result(result)
        path = result["path"]
        if gateway.hub_is_remote:
            reason = "QGIS runs on another machine, and path is a file on that machine"
            return format_result({**result, "inline_image": f"not attached: {reason}"})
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
            return format_result({**result, "inline_image": f"not attached: {e}"})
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
                    TextContent(type="text", text=format_result(result)),
                    ImageContent(
                        type="image",
                        data=base64.b64encode(data).decode("ascii"),
                        mime_type="image/png",
                    ),
                ]
            )
        return format_result({**result, "inline_image": f"not attached: {reason}"})

    return present
