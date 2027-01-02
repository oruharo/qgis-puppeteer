"""MCP gateway が、失敗を失敗として返すか。

QGIS の ``success: false``、書き間違えた引数・selector、切れた QGIS、大きすぎる画像。
ツールごとのふつうの動きは ``test_mcp_gateway.py``。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from mcp.types import CallToolResult
from qgis_puppeteer import waiting
from qgis_puppeteer.client import RequestError
from qgis_puppeteer.errors import failure
from qgis_puppeteer.gateways import images
from qgis_puppeteer.gateways._mcp_server import TextContent
from qgis_puppeteer.gateways.connection import GatewayContext
from qgis_puppeteer.gateways.mcp import build_gateway
from qgis_puppeteer.gateways.recording import McpRecorder
from qgis_puppeteer.gateways.results import failure_result
from qgis_puppeteer.protocol import Error

from tests.core._mcp_helpers import sdk_client


class _Client:
    """決まった結果を返す、つなぎ済みの client の代わり。"""

    def __init__(self, result: Any) -> None:
        self.result = result
        self.calls: list[tuple[str, dict[str, Any], int | None]] = []

    async def call(
        self,
        command: str,
        params: dict[str, Any],
        *,
        instance: str | None = None,
        timeout_ms: int | None = None,
    ) -> Any:
        self.calls.append((command, params, timeout_ms))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def _call(
    tool: str, result: Any, *, recorder: McpRecorder | None = None, **args: Any
) -> tuple[CallToolResult, _Client]:
    client = _Client(result)

    @asynccontextmanager
    async def lifespan(_server: Any) -> AsyncIterator[GatewayContext]:
        yield GatewayContext(client=client, recorder=recorder or McpRecorder())  # type: ignore[arg-type]

    async def run() -> CallToolResult:
        async with sdk_client(build_gateway(lifespan=lifespan)) as session:
            return await session.call_tool(tool, args)

    return asyncio.run(run()), client


def _text(result: CallToolResult) -> str:
    return result.content[0].text  # type: ignore[union-attr]


def _error(result: CallToolResult) -> dict[str, Any]:
    assert result.is_error
    return json.loads(_text(result))["error"]


# ============================================================
# QGIS の success: false
# ============================================================


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("qgis_list_layers", {}),
        ("qgis_get_layer_info", {"layer_name": "rodas"}),
        ("qgis_select_features", {"layer_name": "rodas", "expression": "1=1"}),
        ("qgis_get_selected_features", {"layer_name": "rodas"}),
        ("qgis_screenshot", {}),
        ("qgis_get_canvas_extent", {}),
        ("qgis_set_canvas_extent", {"xmin": 0, "ymin": 0, "xmax": 1, "ymax": 1}),
        ("qgis_get_leftover_state", {}),
    ],
)
def test_a_failure_of_qgis_is_a_tool_error(tool: str, args: dict[str, Any]) -> None:
    result, _ = _call(tool, failure("layer_not_found", "No layer is named 'rodas'"), **args)
    error = _error(result)
    assert error["code"] == "layer_not_found"
    assert error["message"] == "No layer is named 'rodas'"


@pytest.mark.parametrize(
    ("failed", "expected"),
    [
        (
            {"success": False, "error": "no such road", "road": "a1"},
            ("command_failed", "no such road", {"road": "a1"}),
        ),
        (
            {"success": False, "error": "no_such_road", "road": "a1", "details": {"n": 1}},
            ("no_such_road", "my.tool failed: no_such_road", {"road": "a1", "n": 1}),
        ),
        ({"success": False}, ("command_failed", "my.tool failed: command_failed", {})),
    ],
)
def test_a_command_of_another_plugin_may_fail_in_its_own_way(
    failed: dict[str, Any], expected: tuple[str, str, dict[str, Any]]
) -> None:
    result = failure_result("my.tool", failed)
    assert result is not None
    [content] = result.content
    assert isinstance(content, TextContent)
    error = json.loads(content.text)["error"]
    assert (error["code"], error["message"], error["details"]) == expected


def test_an_error_code_and_its_details_are_kept() -> None:
    candidates = [{"layer_id": "a1", "layer_name": "roads"}]
    failed = failure("layer_ambiguous", "2 layers are named roads", candidates=candidates)
    result, _ = _call("qgis_get_layer_info", failed, layer_name="roads")
    assert _error(result) == {
        "code": "layer_ambiguous",
        "message": "2 layers are named roads",
        "details": {"candidates": candidates},
    }


def test_an_exception_of_the_code_is_a_tool_error_with_the_traceback() -> None:
    failed = failure("python_error", "nope", traceback="Traceback ...", stdout="x")
    error = _error(_call("qgis_execute_python", failed, code="raise ValueError('nope')")[0])
    assert (error["code"], error["message"]) == ("python_error", "nope")
    assert error["details"] == {"traceback": "Traceback ...", "stdout": "x"}


@pytest.mark.parametrize(
    "answer",
    [
        {"success": False, "requires_confirmation": True, "risk_level": "high", "message": "m"},
        {"success": False, "cancelled": True, "message": "Execution cancelled by user"},
    ],
)
def test_waiting_for_permission_and_cancelling_are_not_failures(answer: dict[str, Any]) -> None:
    result, _ = _call("qgis_execute_with_permission", answer, code="x", permission="cancel")
    assert not result.is_error
    assert json.loads(_text(result)) == answer


def test_a_failure_is_an_error_in_the_recording(tmp_path: Path) -> None:
    recorder = McpRecorder(tmp_path)
    path = Path(recorder.start("r")["path"])
    failed = failure("layer_not_found", "No layer is named 'rodas'")
    _call("qgis_get_layer_info", failed, recorder=recorder, layer_name="rodas")
    recorder.stop()
    [line] = [json.loads(raw) for raw in path.read_text("utf-8").splitlines()]
    assert line["result"] is None
    assert "No layer is named 'rodas'" in line["error"]["message"]


def test_a_password_typed_by_key_is_not_in_the_recording(tmp_path: Path) -> None:
    recorder = McpRecorder(tmp_path)
    path = Path(recorder.start("r")["path"])
    target = {"object_name": "password"}
    typed = {"success": True, "target": {"class": "QLineEdit", "masked": True}, "keys": 6}
    _call("qgis_press_key", typed, recorder=recorder, text="s3cret", target=target)
    timeout = RequestError(Error(code="instance_timeout", message="no reply"))
    _call("qgis_press_key", timeout, recorder=recorder, text="s3cret", target=target)
    recorder.stop()
    written = path.read_text("utf-8")
    assert len(written.splitlines()) == 2
    assert "s3cret" not in written


@pytest.mark.parametrize("message", ["QGIS disconnected.", "Gone. The command may have run."])
def test_a_lost_qgis_says_once_that_the_command_may_have_run(message: str) -> None:
    lost = RequestError(Error(code="instance_lost", message=message))
    error = _error(_call("qgis_click_widget", lost, selector={"object_name": "b"})[0])
    assert error["code"] == "instance_lost"
    assert error["message"].count("may have run") == 1


def test_a_result_that_was_too_large_is_not_to_be_asked_for_again() -> None:
    too_large = RequestError(
        Error(code="result_too_large", message="The command ran.", details={"size_bytes": 1})
    )
    error = _error(_call("qgis_execute_python", too_large, code="x")[0])
    assert error["code"] == "result_too_large"
    assert "Do not repeat the same call" in error["message"]
    assert "write the result to a file" in error["message"]
    assert error["details"] == {"size_bytes": 1}


# ============================================================
# 書き間違えた引数と selector
# ============================================================


def test_an_unknown_argument_is_refused_with_the_known_names() -> None:
    """右クリックのつもりの ``button`` を捨てると、左クリックして成功と返していた。"""
    result, client = _call(
        "qgis_click_widget", {"success": True}, selector={"object_name": "b"}, button="right"
    )
    assert result.is_error
    assert "button: unknown argument" in _text(result)
    assert "qgis_click_widget takes: selector, wait, kind, cell, instance" in _text(result)
    assert client.calls == []


def test_a_bad_selector_in_wait_for_is_a_tool_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: Any) -> bool:
        raise ValueError("unknown scope: 'modl'")

    monkeypatch.setattr(waiting, "evaluate", refuse)
    result, _ = _call(
        "qgis_wait_for",
        {"status": "not_found"},
        until="hidden",
        selector={"object_name": "b", "scope": "modl"},
    )
    error = _error(result)
    assert error["code"] == "invalid_selector"
    assert "modl" in error["message"]


# 書き間違いを QGIS が見つけたときの qgis_inspect_widget の結果
REFUSED_CHECK = failure("invalid_selector", "unknown selector keys ['objct_name']")


@pytest.mark.parametrize(
    "args",
    [
        {"until": "hidden"},
        {"until": "count", "expected": 0},
        {"until": "text_contains", "expected": "x"},
    ],
)
def test_a_selector_refused_by_qgis_does_not_count_as_gone(args: dict[str, Any]) -> None:
    """そのまま読むと「消えた」「0 件」で満たしてしまう。"""
    result, _ = _call("qgis_wait_for", REFUSED_CHECK, selector={"object_name": "b"}, **args)
    assert _error(result) == {
        "code": "invalid_selector",
        "message": "unknown selector keys ['objct_name']",
    }


def test_checking_a_refused_selector_is_a_tool_error() -> None:
    result, _ = _call("qgis_inspect_widget", REFUSED_CHECK, selector={"object_name": "b"})
    assert _error(result)["code"] == "invalid_selector"


# ============================================================
# 待つ時間・上書き・画像の大きさ
# ============================================================


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("qgis_execute_python", {"code": "x"}),
        ("qgis_execute_with_permission", {"code": "x", "permission": "once"}),
        ("qgis_render_map", {}),
    ],
)
def test_timeout_s_is_how_long_to_wait_for_qgis(tool: str, args: dict[str, Any]) -> None:
    cases: list[tuple[dict[str, Any], int | None]] = [({}, None), ({"timeout_s": 120}, 120_000)]
    for given, expected in cases:
        _, client = _call(tool, {"success": True}, **args, **given)
        [(_, params, timeout_ms)] = client.calls
        assert timeout_ms == expected
        assert "timeout_s" not in params
    result, client = _call(tool, {"success": True}, **args, timeout_s=301)
    assert result.is_error
    assert client.calls == []


@pytest.mark.parametrize("tool", ["qgis_screenshot", "qgis_render_map"])
def test_overwrite_is_sent_only_when_asked(tool: str) -> None:
    cases: list[tuple[dict[str, Any], bool | None]] = [({}, None), ({"overwrite": True}, True)]
    for given, expected in cases:
        _, client = _call(tool, {"success": True}, **given)
        assert client.calls[0][1].get("overwrite") == expected


def test_a_relative_path_is_left_for_qgis_to_refuse() -> None:
    """gateway と QGIS の作業フォルダは違うので、直しても頼んだ人の思う場所にならない。"""
    refused = failure("invalid_argument", "must be absolute")
    result, client = _call("qgis_screenshot", refused, output_path="a.png")
    assert client.calls[0][1]["output_path"] == "a.png"
    assert _error(result) == {
        "code": "invalid_argument",
        "message": "must be absolute",
        "details": {},
    }


@pytest.mark.parametrize("over", [0, 1])
def test_an_image_that_would_lose_the_result_is_not_attached(tmp_path: Path, over: int) -> None:
    png = tmp_path / "map.png"
    header = b"\x89PNG\r\n\x1a\n"
    png.write_bytes(header.ljust(images.MAX_INLINE_IMAGE_BYTES + over, b"x"))
    result, _ = _call("qgis_render_map", {"success": True, "path": str(png)})
    assert not result.is_error
    assert [c.type for c in result.content] == (["text"] if over else ["text", "image"])
    # Claude Desktop が結果ごと捨てる大きさに、本文の分の余裕を残して収まる
    assert len(result.model_dump_json()) < 1_048_576 - 100_000
    body = json.loads(_text(result))
    assert body["path"] == str(png)
    assert ("over the limit" in body.get("inline_image", "")) is bool(over)
