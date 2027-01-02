"""結果と失敗を、MCP のツールの結果の形にする。"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import traceback
from pathlib import Path
from typing import Any

from qgis_puppeteer.client import RequestError
from qgis_puppeteer.gateways._mcp_server import CallToolResult, TextContent
from qgis_puppeteer.gateways.connection import GatewayContext
from qgis_puppeteer.protocol import error_code_value

logger = logging.getLogger(__name__)


def format_result(value: Any) -> str:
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


def failure_result(command: str, result: Any) -> CallToolResult | None:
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
    return error_result(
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


def error_result(payload: Any) -> CallToolResult:
    """失敗を MCP の tool error（`isError`）として返す。

    本文は成功時と同じ `format_result` の JSON テキスト。例外を投げると
    クライアント側で汎用メッセージに丸められてしまうので、読める本文は
    そのまま渡しつつ「呼び出しは失敗した」ことだけを立てる。
    """
    return CallToolResult(
        content=[TextContent(type="text", text=format_result(payload))], is_error=True
    )


def format_unreachable(gateway: GatewayContext, exc: BaseException) -> CallToolResult:
    """Hub に届かない旨を一貫した形でユーザーに返す。

    Gateway 起動時点では QGIS が立ち上がっていないのが普通で、tool 呼び出し
    時に初めて接続を試みる。接続失敗は珍しくないので、例外は投げずに
    `isError` + 読める JSON 本文に落とす。
    """
    return error_result(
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


def request_error_result(exc: RequestError) -> CallToolResult:
    """Hub か Worker がエラーで答えた要求の tool error。"""
    code = error_code_value(exc.code)
    message = str(exc)
    if code == "instance_lost" and "may have run" not in message:  # 送ったあとで QGIS が切れた
        message += f" {_MAY_HAVE_RUN}"
    elif code == "result_too_large":  # コマンドは済んでいる
        message += f" {_ALREADY_RAN}"
    return error_result({"error": {"code": code, "message": message, "details": exc.details}})


_MAY_HAVE_RUN = "The command may have run in QGIS; check the state before sending it again."

_ALREADY_RAN = (
    "Do not repeat the same call: it would run again and fail the same way. "
    "Return less, or write the result to a file and return its path."
)


def may_have_run_result(
    code: str, message: str, gateway: GatewayContext, exc: BaseException
) -> CallToolResult:
    """送ったあとで結果が分からなくなった要求の tool error。"""
    return error_result(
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


def internal_error_result(exc: BaseException) -> CallToolResult:
    """gateway 内部の想定外例外を、型と traceback 付きの tool error にする。"""
    logger.exception("Gateway internal error: %s", exc)
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    return error_result(
        {
            "error": {
                "code": "gateway_internal_error",
                "message": f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__,
                "details": {
                    "type": type(exc).__name__,
                    # 末尾だけ。呼び出し側が原因箇所を特定できれば十分
                    "traceback": tb[-2000:],
                    "log": str(gateway_log_path()),
                },
            }
        }
    )


def cancelled_result() -> CallToolResult:
    """操作記録に残す、取り消された呼び出しの結果。クライアントには返さない。"""
    return error_result(
        {
            "error": {
                "code": "cancelled",
                "message": f"The call was cancelled before its result came. {_MAY_HAVE_RUN}",
            }
        }
    )


def gateway_log_path() -> Path:
    """gateway のログファイル。呼び出し側からは stderr が見えないので、ここに残す。

    `QPUPPETEER_GATEWAY_LOG` で上書き。既定は ``<TEMP>/qgis_puppeteer/gateway.log``。
    """
    override = os.environ.get("QPUPPETEER_GATEWAY_LOG")
    if override:
        return Path(override)
    return Path(tempfile.gettempdir()) / "qgis_puppeteer" / "gateway.log"
