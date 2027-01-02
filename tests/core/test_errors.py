"""失敗の形とコードの一覧（ADR-0009 D3）。"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
import qgis_puppeteer
from qgis_puppeteer.errors import (
    ERRORS,
    RETRYABLE_ERRORS,
    add_details,
    failure,
    is_failure,
    unexpected,
)
from qgis_puppeteer.protocol import ErrorCode

PACKAGE = Path(qgis_puppeteer.__file__).parent
SOURCES = {
    path.relative_to(PACKAGE).as_posix(): ast.parse(path.read_text("utf-8"))
    for path in PACKAGE.rglob("*.py")
    if "_vendor" not in path.parts
}

# 失敗を作る関数と、コードを渡す引数の番号
BUILDERS = {"failure": 0, "failed_on": 1, "not_found_result": 0, "only_item": 3}
# 番号の引数でコードを受け取り、そのまま渡す所
PASSED_ON = {"qgis_tools/ui/failures.py", "qgis_tools/ui/state.py"}


def _dicts_of_failure(tree: ast.AST) -> Iterator[ast.Dict]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):  # noqa: B905 - 3.9
                if (
                    isinstance(key, ast.Constant)
                    and key.value == "success"
                    and isinstance(value, ast.Constant)
                    and value.value is False
                ):
                    yield node


def _codes_given() -> Iterator[tuple[str, int, ast.expr]]:
    for name, tree in SOURCES.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                place = BUILDERS.get(node.func.id)
                if place is not None:
                    yield name, node.lineno, node.args[place]


def _texts(node: ast.expr) -> set[str]:
    return {
        n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }


def test_only_the_listed_codes_are_used() -> None:
    for name, line, code in _codes_given():
        if isinstance(code, (ast.Constant, ast.IfExp)) and name not in PASSED_ON:
            assert _texts(code) <= set(ERRORS), f"{name}:{line}"
        elif not isinstance(code, ast.Constant):
            assert name in PASSED_ON, f"{name}:{line}: the code is not written there"


def test_every_listed_code_is_used() -> None:
    written = {
        text
        for name, tree in SOURCES.items()
        if name != "errors.py"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(text := node.value, str)
    }
    # unexpected() だけが使う。ほかは、どこかに書いてある
    assert set(ERRORS) - written <= {"command_failed"}


def test_a_failure_is_made_only_by_the_builder() -> None:
    """手で書いた失敗の dict は、コードや message を忘れうる。許可待ちと取りやめだけ。"""
    by_hand = {
        (name, node.lineno)
        for name, tree in SOURCES.items()
        for node in _dicts_of_failure(tree)
        if not {"requires_confirmation", "cancelled"}
        & {key.value for key in node.keys if isinstance(key, ast.Constant)}
    }
    assert {name for name, _ in by_hand} <= {
        "errors.py",
        # 例外から、伏せる処理に渡す形を作る（Worker の結果ではない）
        "for_python/pytest_qgis_puppeteer/_report_secrets.py",
    }, by_hand


def test_the_codes_do_not_clash_with_those_of_the_protocol() -> None:
    assert not set(ERRORS) & {code.value for code in ErrorCode}
    assert all(re.fullmatch(r"[a-z]+(_[a-z]+)+", code) for code in ERRORS)


def test_the_shape() -> None:
    assert failure("layer_not_found", "No layer is named 'roads'", looked_in="project") == {
        "success": False,
        "error": "layer_not_found",
        "message": "No layer is named 'roads'",
        "details": {"looked_in": "project"},
    }
    assert failure("layer_not_found")["message"] == ERRORS["layer_not_found"].message
    assert failure("layer_not_found", "")["message"]
    with pytest.raises(KeyError):
        failure("no_such_code")


def test_adding_details_leaves_the_original_alone() -> None:
    before = failure("widget_covered", widget="w")
    after = add_details(before, widget="v", keys_sent=1)
    assert after["details"] == {"widget": "v", "keys_sent": 1}
    assert before["details"] == {"widget": "w"}


def test_an_unexpected_exception_hides_secrets_and_is_never_empty() -> None:
    failed = unexpected(RuntimeError("no connection: host=db password='S3cret'"))
    assert failed["error"] == "command_failed"
    assert failed["message"] == "no connection: host=db password=***"
    assert failed["details"] == {"type": "RuntimeError"}
    assert unexpected(ValueError())["message"] == "ValueError"


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (failure("no_model"), True),
        ({"success": False}, True),
        ({"success": True}, False),
        ({"success": False, "requires_confirmation": True}, False),
        ({"success": False, "cancelled": True}, False),
        ({"matched": False}, False),
        (None, False),
        (["x"], False),
    ],
)
def test_what_counts_as_a_failure(result: object, expected: bool) -> None:
    assert is_failure(result) is expected


def test_what_waiting_can_fix() -> None:
    assert {"widget_covered", "widget_disabled", "row_hidden"} <= RETRYABLE_ERRORS
    assert not {"invalid_selector", "wrong_method", "python_error"} & RETRYABLE_ERRORS
