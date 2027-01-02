"""selector の書き間違いを「今は無い」と分けて返す（QGIS は代役）。"""

from __future__ import annotations

from typing import Any

import pytest
from qgis_puppeteer.qgis_plugin import handlers

from tests.core._fake_qgis import fake_qgis

MISTAKE = {"reason": "invalid_selector", "message": "unknown key 'titel'"}
ABSENT = {"reason": "no_match"}


def _ui_tools(diagnostics: dict[str, Any]) -> dict[str, Any]:
    return {
        "_find_widget": lambda _selector: (None, diagnostics),
        "_is_secret_widget": lambda _widget: False,
    }


@pytest.mark.parametrize(
    ("diagnostics", "expected"), [(MISTAKE, "invalid_selector"), (ABSENT, "canvas_not_found")]
)
def test_the_canvas_selector(diagnostics: dict[str, Any], expected: str) -> None:
    with fake_qgis({"ui_tools": _ui_tools(diagnostics)}) as load:
        tools = load("canvas_tools")
        for result in (
            tools.canvas_mouse({"point": [1, 1], "canvas": {"titel": "a"}}),
            tools.press_key({"key": "a", "canvas": {"titel": "a"}}),
        ):
            assert (result["success"], result["error"]) == (False, expected)
            assert result["diagnostics"] == diagnostics
            assert result.get("message") == diagnostics.get("message")


@pytest.mark.parametrize("command", ["test.signal_spy_start", "test.wait_for_signal"])
def test_the_signal_selector(command: str) -> None:
    params = {"selector": {"titel": "a"}, "signal": "clicked"}
    with fake_qgis({"ui_tools": _ui_tools(MISTAKE)}):
        result = handlers.build_test_handlers()[command](params)
    assert result["matched"] is False
    assert (result["success"], result["error"]) == (False, "invalid_selector")
    assert result["message"] == MISTAKE["message"]

    # 「今は無い」は、これまでと同じ形
    with fake_qgis({"ui_tools": _ui_tools(ABSENT)}):
        result = handlers.build_test_handlers()[command](params)
    assert result["matched"] is False
    assert "success" not in result and "error" not in result
