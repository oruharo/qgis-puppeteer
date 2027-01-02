"""waiting.py（MCP の ``qgis_wait_for`` が使う条件の判定）の単体テスト。

純粋関数なので Qt も Hub も要らない。くり返して待つ側は ``test_mcp_gateway.py`` の
``TestMcpGatewayWaitFor``。
"""

from __future__ import annotations

from typing import Any, get_args

import pytest
from qgis_puppeteer import waiting


def _found(**facts: Any) -> dict[str, Any]:
    state = dict.fromkeys(("visible", "enabled", "not_covered", "editable", "actionable"), True)
    return {"success": True, "status": "found", "count": 1, **state, **facts}


def _state(status: str, count: int | None = 0, **diagnostics: Any) -> dict[str, Any]:
    return {
        "success": True,
        "status": status,
        "count": count,
        "actionable": False,
        "diagnostics": diagnostics,
    }


_ELSEWHERE = {"elsewhere": [{"object_name": "main"}]}
_NOT_FOUND = _state("not_found", reason="no_match")
_AMBIGUOUS = _state("ambiguous", 2, reason="selector_ambiguous", match_count=2)
_ALL_HIDDEN = _state("ambiguous", 0, reason="selector_ambiguous", match_count=2)
_AMBIGUOUS_PARENT = _state(
    "ambiguous",
    None,
    reason="chain_step_not_found",
    step_diagnostics={
        "reason": "selector_ambiguous",
        "match_count": 3,
        "candidates": [{"class": "QFrame"}],
    },
)
_IN_ANOTHER_WINDOW = _state("elsewhere", 1, reason="no_match", **_ELSEWHERE)


def test_a_widget_picked_by_index_is_gone_while_others_remain() -> None:
    """``index`` で指した 2 つ目が閉じた。残った 1 つのために「決められない」にしない。"""
    gone = _state("not_found", 1, reason="index_out_of_range")
    assert waiting.evaluate("hidden", gone)
    assert not waiting.evaluate("visible", gone)
    assert waiting.read(gone, "count") == 1


class TestValidate:
    @pytest.mark.parametrize(
        ("until", "selector", "expected", "title_contains"),
        [
            ("visible", {"object_name": "ok"}, None, None),
            ("count", {"class": "QDialog"}, 0, None),
            ("text_contains", {"object_name": "status"}, "done", None),
            ("value", {"object_name": "spin"}, 3, None),
            ("value", {"object_name": "check"}, False, None),
            ("checked", {"object_name": "check"}, None, None),
            ("row_count", {"object_name": "table"}, 0, None),
            ("modal", None, None, None),
            ("modal", None, None, "Save"),
            ("popup_closed", None, None, None),
        ],
    )
    def test_accepted(
        self, until: str, selector: Any, expected: Any, title_contains: str | None
    ) -> None:
        assert waiting.validate(until, selector, expected, title_contains) is None

    @pytest.mark.parametrize(
        ("until", "selector", "expected", "title_contains", "fragment"),
        [
            ("visible", None, None, None, "needs a selector"),
            ("visible", {"object_name": "ok"}, True, None, "takes no expected"),
            ("visible", {"object_name": "ok"}, None, "Save", "title_contains is only"),
            ("text", {"object_name": "s"}, None, None, "needs expected"),
            ("text", {"object_name": "s"}, 3, None, "needs a string"),
            ("count", {"class": "QDialog"}, -1, None, "whole number"),
            ("count", {"class": "QDialog"}, True, None, "whole number"),
            ("row_count", {"object_name": "t"}, 1.5, None, "whole number"),
            ("modal", {"class": "QDialog"}, None, None, "takes no selector"),
            ("popup", None, "File", None, "use title_contains"),
            ("modal_closed", None, None, "Save", "drop title_contains"),
        ],
    )
    def test_rejected(
        self,
        until: str,
        selector: Any,
        expected: Any,
        title_contains: str | None,
        fragment: str,
    ) -> None:
        problem = waiting.validate(until, selector, expected, title_contains)
        assert problem is not None
        assert fragment in problem


class TestRead:
    """無い・決まらない・ほかの窓にある、を取り違えない。"""

    @pytest.mark.parametrize(
        ("state", "visible", "count"),
        [
            (_found(), True, 1),
            (_found(visible=False, count=0), False, 0),
            (_found(visible=False, diagnostics=_ELSEWHERE), waiting.UNKNOWN, 1),
            (_NOT_FOUND, False, 0),
            (_AMBIGUOUS, waiting.UNKNOWN, 2),
            (_ALL_HIDDEN, False, 0),
            (_AMBIGUOUS_PARENT, waiting.UNKNOWN, waiting.UNKNOWN),
            (_IN_ANOTHER_WINDOW, waiting.UNKNOWN, 1),
        ],
    )
    def test_visible_and_count(self, state: dict[str, Any], visible: Any, count: Any) -> None:
        assert waiting.read(state, "visible") is visible
        assert waiting.read(state, "count") == count

    @pytest.mark.parametrize(
        "state", [_NOT_FOUND, _AMBIGUOUS, _ALL_HIDDEN, _AMBIGUOUS_PARENT, _IN_ANOTHER_WINDOW]
    )
    @pytest.mark.parametrize("what", ["enabled", "actionable", "text", "value", "checked"])
    def test_a_widget_that_was_not_found_has_no_facts(
        self, state: dict[str, Any], what: str
    ) -> None:
        assert waiting.read(state, what) is waiting.UNKNOWN
        assert waiting.why_unknown(state, what)

    def test_the_reason_is_named(self) -> None:
        assert waiting.why_unknown(_found(text="a"), "text") is None
        assert waiting.why_unknown(_found(), "row_count") == "the widget has no row_count"
        masked = waiting.why_unknown(_found(masked=True), "value")
        assert masked is not None
        assert "password" in masked
        other = waiting.why_unknown(_IN_ANOTHER_WINDOW, "text")
        assert other is not None
        assert "front window" in other

    def test_ambiguity_is_told_apart_and_names_the_step(self) -> None:
        assert waiting.undecided_by_ambiguity(_AMBIGUOUS, "visible")
        assert not waiting.undecided_by_ambiguity(_AMBIGUOUS, "count")
        assert waiting.undecided_by_ambiguity(_AMBIGUOUS_PARENT, "count")
        assert not waiting.undecided_by_ambiguity(_ALL_HIDDEN, "visible")
        assert not waiting.undecided_by_ambiguity(_NOT_FOUND, "text")
        assert waiting.ambiguity(_AMBIGUOUS_PARENT) == {
            "match_count": 3,
            "candidates": [{"class": "QFrame"}],
        }


class TestEvaluate:
    @pytest.mark.parametrize(
        ("until", "state", "expected", "met"),
        [
            ("visible", _found(), None, True),
            ("visible", _found(visible=False, count=0), None, False),
            ("visible", _AMBIGUOUS, None, False),
            ("hidden", _found(visible=False, count=0), None, True),
            ("hidden", _NOT_FOUND, None, True),
            ("hidden", _ALL_HIDDEN, None, True),
            ("hidden", _found(), None, False),
            ("hidden", _AMBIGUOUS, None, False),
            ("hidden", _AMBIGUOUS_PARENT, None, False),
            ("hidden", _IN_ANOTHER_WINDOW, None, False),
            ("enabled", _found(), None, True),
            ("disabled", _found(enabled=False), None, True),
            ("disabled", _found(), None, False),
            # selector の書き間違いで満たさない
            ("disabled", _NOT_FOUND, None, False),
            ("actionable", _found(), None, True),
            ("actionable", _found(actionable=False), None, False),
            ("editable", _found(), None, True),
            ("editable", _found(editable=False), None, False),
            ("editable", _found(actionable=False), None, False),
            ("count", _NOT_FOUND, 0, True),
            ("count", _AMBIGUOUS, 2, True),
            ("count", _AMBIGUOUS_PARENT, 0, False),
            ("text", _found(text="done"), "done", True),
            ("text", _found(text="done!"), "done", False),
            ("text", _found(), "", False),
            ("text_contains", _found(text="Loading 3 layers"), "3 layers", True),
            ("text_contains", _found(), "3", False),
            ("value", _found(value=4), 4, True),
            ("value", _found(), None, False),
            ("row_count", _found(row_count=0), 0, True),
            ("row_count", _found(), 0, False),
            ("checked", _found(checked=True), None, True),
            ("checked", _found(), None, False),
            ("unchecked", _found(checked=False), None, True),
            ("unchecked", _found(checked=True), None, False),
            ("unchecked", _found(), None, False),  # チェックの状態を持たない部品
            ("unchecked", _NOT_FOUND, None, False),
        ],
    )
    def test_conditions(self, until: str, state: dict[str, Any], expected: Any, met: bool) -> None:
        assert waiting.evaluate(until, state, expected) is met

    def test_every_condition_is_judged_in_exactly_one_way(self) -> None:
        for until in get_args(waiting.WaitUntil):
            if until in waiting.WINDOW_CONDITIONS:
                with pytest.raises(ValueError):
                    waiting.evaluate(until, _found())
            else:
                waiting.evaluate(until, _found(text="a"), "a")


class TestWindowConditions:
    _MODAL: dict[str, Any] = {
        "class": "QMessageBox",
        "title": "Save changes?",
        "children": [{"class": "QPushButton", "text": "&Save"}],
    }
    _POPUP: dict[str, Any] = {
        "class": "QMenu",
        "title": "&File",
        "menu_items": [{"text": "&Open", "menu_item": True}],
    }

    def test_read_window(self) -> None:
        snapshot = {"active_modal": self._MODAL, "active_popup": None}
        assert waiting.read_window("modal", snapshot) is self._MODAL
        assert waiting.read_window("modal_closed", snapshot) is self._MODAL
        assert waiting.read_window("popup", snapshot) is None

    @pytest.mark.parametrize(
        ("until", "window", "title_contains", "met"),
        [
            ("modal", _MODAL, None, True),
            ("modal", _MODAL, "Save", True),
            ("modal", _MODAL, "Open", False),
            ("modal", None, None, False),
            ("modal_closed", None, None, True),
            ("modal_closed", _MODAL, None, False),
            ("popup", _POPUP, "File", True),  # & を除いた形でも比べる
            ("popup", _POPUP, "Edit", False),
            ("popup_closed", None, None, True),
        ],
    )
    def test_evaluate(
        self, until: str, window: dict[str, Any] | None, title_contains: str | None, met: bool
    ) -> None:
        assert waiting.evaluate_window(until, window, title_contains) is met

    def test_summary_drops_children_but_keeps_menu_items(self) -> None:
        assert waiting.window_summary(None) is None
        assert waiting.window_summary(self._MODAL) == {
            "class": "QMessageBox",
            "title": "Save changes?",
        }
        assert waiting.window_summary(self._POPUP) == self._POPUP
