"""操作の引数ごとに、記録に伏せるか残すか（`masking_params.redact_secret_value`）。

伏せるのは、利用者の秘密かもしれない値だけ。手順を読み返すための引数は残す。
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from qgis_puppeteer.masking_params import redact_echoes, redact_secret_value

SECRET = "S3cret'x"
FIELD = {"object_name": "field"}
PLAIN = {"class": "QLineEdit", "object_name": "field"}
OK = {"success": True, "widget": PLAIN}
QUEUED = {"success": True, "queued": True, "target": PLAIN}
MASKED = {"success": True, "widget": {**PLAIN, "masked": True}}
NO_REPLY = {"error": {"code": "instance_timeout", "details": {}}}


def failed(error: str, **rest: Any) -> dict[str, Any]:
    """MCP が受け取る形の失敗。"""
    return {"error": {"code": error, "details": {"success": False, "error": error, **rest}}}


def timed_out(**observed: Any) -> dict[str, Any]:
    return {"error": {"code": "wait_timeout", "details": {"observed": observed}}}


HIDDEN = [
    # 積んだだけなら、受けるのは送る時点でフォーカスのある部品
    ("text", {"text": SECRET, "target": "focus", "wait": False}, QUEUED),
    ("text", {"text": SECRET, "target": FIELD, "wait": False}, QUEUED),
    ("key", {"key": "S", "target": FIELD, "wait": False}, QUEUED),
    ("key", {"key": "S", "target": "focus", "wait": False}, QUEUED),
    # text と間違えて key に入れた
    ("key", {"key": SECRET, "target": FIELD}, failed("invalid_argument")),
    ("key", {"key": SECRET}, failed("invalid_argument")),
    # 部品の種類が合わない失敗の要約は、中の欄のことを言わない
    (
        "value",
        {"selector": FIELD, "value": SECRET},
        failed("unsupported_widget_type", widget=PLAIN),
    ),
    ("value", {"selector": FIELD, "value": SECRET}, failed("wrong_method", widget=PLAIN)),
    (
        "value",
        {"selector": FIELD, "value": SECRET},
        {"success": False, "error": "unsupported_widget_type", "widget": PLAIN},
    ),
    ("value", {"selector": FIELD, "value": [SECRET]}, MASKED),
    ("value", {"selector": FIELD, "value": 12345}, NO_REPLY),
    # パスワード欄の値は見えない
    ("expected", {"until": "value", "expected": SECRET}, timed_out(found=True, value=None)),
    ("expected", {"until": "text", "expected": SECRET}, timed_out(found=False, value=None)),
    ("expected", {"until": "text_contains", "expected": SECRET}, NO_REPLY),
    # 名前が秘密のもの（ほかのプラグインが足したコマンド）
    ("password", {"user": "me", "password": SECRET}, {"success": True}),
    ("api_key", {"api_key": SECRET}, {"success": True}),
]

KEPT: list[tuple[dict[str, Any], Any]] = [
    ({"text": "90", "wait": False}, {**QUEUED, "map_tool": "T"}),
    ({"text": "90", "target": "canvas", "wait": False}, QUEUED),
    ({"text": "alice", "target": FIELD}, OK),
    ({"key": "Return", "target": "focus", "wait": False}, QUEUED),
    ({"key": "escape", "target": "focus"}, failed("invalid_argument")),
    ({"key": "AsciiTilde", "target": "focus"}, OK),
    ({"key": "plugin/path", "value": "C:/data"}, {"success": True}),
    ({"key": "plugin/path"}, {"success": True}),
    ({"selector": FIELD, "value": "alice"}, OK),
    ({"selector": FIELD, "value": "alice"}, failed("widget_disabled", widget=PLAIN)),
    ({"selector": FIELD, "value": True}, NO_REPLY),
    ({"until": "value", "expected": "alice"}, {"ok": True, "observed": {"value": "alice"}}),
    ({"until": "value", "expected": "alice"}, timed_out(found=True, value="bob")),
    ({"until": "count", "expected": 2}, timed_out(count=1)),
    ({"until": "row_count", "expected": 2}, NO_REPLY),
    ({"expected": "alice"}, NO_REPLY),
    ({"code": "token = make()\nprint(token)"}, NO_REPLY),
    ({"expression": "\"key\" = 'a'", "layer_name": "roads"}, NO_REPLY),
    ({"path": "C:/data/a.png", "output_path": "C:/data/b.png"}, NO_REPLY),
    ({"selector": {"text": "Password", "class": "QLabel"}}, NO_REPLY),
    ({"predicate": {"title": "Login"}, "action": "button", "button": "OK"}, NO_REPLY),
    ({"has_password": True, "password": None, "token_count": 3}, {"success": True}),
]


@pytest.mark.parametrize(("name", "params", "result"), HIDDEN)
def test_what_may_be_a_secret_is_hidden(name: str, params: dict[str, Any], result: Any) -> None:
    before = json.dumps(params)
    assert redact_secret_value(params, result) == {**params, name: "***"}
    assert json.dumps(params) == before  # 渡したものは書き換えない


@pytest.mark.parametrize(("params", "result"), KEPT)
def test_what_is_needed_to_read_the_steps_is_kept(params: dict[str, Any], result: Any) -> None:
    assert redact_secret_value(params, result) == params


def test_a_named_secret_inside_another_argument_is_hidden() -> None:
    params = {"options": [{"user": "me", "password": SECRET}], "token": {"value": SECRET}}
    redacted = redact_secret_value(params, {"success": True})
    assert redacted == {"options": [{"user": "me", "password": "***"}], "token": "***"}


@pytest.mark.parametrize("secret", [SECRET, "日本語の\"値'", "a\\b'c", "abc"])
def test_an_error_does_not_repeat_what_was_hidden(secret: str) -> None:
    params = {"key": secret, "target": FIELD}
    error = failed("invalid_argument", message=f"unknown key: {secret!r}", given=secret)
    redacted = redact_secret_value(params, error)
    for ascii_only in (False, True):
        text = json.dumps(error, ensure_ascii=ascii_only, indent=2)
        cleaned = json.loads(redact_echoes(text, params, redacted))
        assert cleaned["error"]["details"]["given"] == "***"
        assert cleaned["error"]["details"]["message"][14:-1] == "***"
    assert redact_echoes(error, params, redacted)["error"]["details"]["given"] == "***"


def test_an_error_without_a_hidden_argument_is_not_changed() -> None:
    error = failed("widget_disabled", widget=PLAIN)
    params = {"selector": FIELD, "value": "alice"}
    assert redact_echoes(error, params, redact_secret_value(params, error)) is error


def test_numbers_in_an_error() -> None:
    params: dict[str, Any] = {"value": 12345}
    text = '{"value": 12345, "other": 123456, "row": 1}'
    assert (
        redact_echoes(text, params, {"value": "***"})
        == '{"value": "***", "other": 123456, "row": 1}'
    )
    assert redact_echoes({"row": 1}, {"value": 1}, {"value": "***"}) == {"row": 1}
