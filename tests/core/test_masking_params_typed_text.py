"""操作記録で、キーで打った文字を伏せる（`masking_params.redact_secret_value`）。

MCP の JSONL と pytest の ``actions.jsonl`` は同じ関数を通る。``value`` を伏せるほうは
``test_mcp_recording.py`` と ``test_action_recorder.py``。
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pytest_qgis_puppeteer._action_recorder import ActionRecorder
from qgis_puppeteer.client import RequestError
from qgis_puppeteer.errors import failure
from qgis_puppeteer.masking_params import redact_secret_value
from qgis_puppeteer.protocol import Error, ErrorCode

FIELD = {"object_name": "field"}
MASKED = {"success": True, "target": {"class": "QLineEdit", "masked": True}}
ORDINARY = {"success": True, "target": {"class": "QLineEdit", "object_name": "field"}}
CANVAS = {"success": True, "target": {"class": "QgsMapCanvas"}, "map_tool": "T"}
# 途中で送れなくなった失敗。widget は止まったときの部品で、それまでの欄ではない
STOPPED = failure("widget_covered", widget={"class": "QPushButton"}, keys_sent=3)
NOT_FOUND = failure("widget_not_found")
TIMED_OUT = {"error": {"code": "instance_timeout", "details": {}}}


@pytest.mark.parametrize(
    ("params", "result", "expected"),
    [
        ({"text": "s3cret", "target": FIELD}, MASKED, {"text": "***"}),
        ({"text": "s3cret", "target": "focus"}, MASKED, {"text": "***"}),
        ({"key": "s", "target": "focus"}, MASKED, {"key": "***"}),
        # キーの名前は文字ではない
        ({"key": "Return", "target": "focus"}, MASKED, {"key": "Return"}),
        # 相手が分からない失敗
        ({"text": "s3cret", "target": FIELD}, TIMED_OUT, {"text": "***"}),
        ({"key": "s", "target": "focus"}, NOT_FOUND, {"key": "***"}),
        ({"key": "Return", "target": "focus"}, TIMED_OUT, {"key": "Return"}),
        # 途中でパスワード欄へ移ったかもしれない
        ({"text": "alice\ts3cret", "target": FIELD}, ORDINARY, {"text": "***"}),
        ({"text": "alice\ns3cret", "target": FIELD}, ORDINARY, {"text": "***"}),
        ({"text": "s3cret", "target": "focus"}, STOPPED, {"text": "***"}),
        ({"text": "s3cret", "target": "focus"}, {"error": STOPPED}, {"text": "***"}),
        # 積んだだけなら、送る時点のフォーカスがどの欄か分からない
        ({"text": "s3cret", "target": "focus", "wait": False}, ORDINARY, {"text": "***"}),
        # Worker が、途中でパスワード欄が受けたと言った
        ({"text": "1234", "target": FIELD}, {**ORDINARY, "masked": True}, {"text": "***"}),
        # ふつうの欄と地図は残す
        ({"text": "alice", "target": FIELD}, ORDINARY, {"text": "alice"}),
        ({"text": "90"}, CANVAS, {"text": "90"}),
        ({"text": "90"}, TIMED_OUT, {"text": "90"}),
        ({"key": "a", "target": "canvas"}, TIMED_OUT, {"key": "a"}),
    ],
)
def test_typed_text(params: dict[str, Any], result: Any, expected: dict[str, Any]) -> None:
    before = dict(params)
    redacted = redact_secret_value("qgis_press_key", params, result)
    assert {k: v for k, v in redacted.items() if k not in ("target", "wait")} == expected
    assert params == before  # 渡したものは書き換えない


def test_a_failed_field_that_is_known_is_kept() -> None:
    """無効な欄など、相手がパスワード欄でないと分かる失敗は、調べられるように残す。"""
    failed = failure("widget_disabled", widget={"class": "QLineEdit", "role": "EditableText"})
    params = {"text": "alice", "target": FIELD}
    assert redact_secret_value("qgis_press_key", params, failed) == params


@pytest.mark.parametrize("error", ["no_focus_widget", "widget_disabled", "widget_gone"])
def test_what_was_typed_into_a_panel_is_hidden(error: str) -> None:
    """パネルの要約は、中にパスワード欄があるかを言わない。"""
    failed = failure(error, widget={"class": "QWidget", "object_name": "login"})
    params = {"text": "s3cret", "target": {"object_name": "login"}}
    assert "s3cret" not in str(redact_secret_value("qgis_press_key", params, failed))


def test_the_pytest_recorder_hides_a_typed_password() -> None:
    recorder = ActionRecorder()
    params = {"text": "s3cret", "target": FIELD}
    recorder.record(command="qgis_press_key", params=params, result=MASKED)
    timeout = RequestError(Error(code=ErrorCode.INSTANCE_TIMEOUT, message="no reply"))
    recorder.record(command="qgis_press_key", params=params, error=timeout)
    written = json.dumps([a.to_dict() for a in recorder.actions()])
    assert "s3cret" not in written
    assert written.count("***") == 2
