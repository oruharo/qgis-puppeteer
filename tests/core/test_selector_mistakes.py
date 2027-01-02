"""書き間違いと「決められない」状態で、確認や自動の答えが黙って通らないこと。

selector / predicate の知らないキー、``scope``・正規表現の書き間違い、チェックの状態を
持たない部品、探す場所が無いとき、答え終えた窓。どれも純粋ロジックで、Qt は要らない
（その場の widget を探す側は ``test_ui_tools_strict_targets.py``）。
"""

from __future__ import annotations

from typing import Any

import pytest
from qgis_puppeteer import waiting
from qgis_puppeteer.dialog_handlers import (
    DialogHandlerError,
    DialogHandlerRegistry,
    DialogPredicateError,
)
from qgis_puppeteer.selector_match import (
    InvalidSelectorError,
    LiveOnlySelectorError,
    find_in_snapshot,
    predicate_problem,
    selector_problem,
)

_ALL_KEYS: dict[str, Any] = {
    "object_name": "a",
    "object_name_re": "^a",
    "text": "a",
    "text_contains": "a",
    "text_re": r"\d+",
    "class": "QLabel",
    "class_inherits": "QWidget",
    "title": "a",
    "title_contains": "a",
    "label": "a",
    "placeholder": "a",
    "role": "Button",
    "attr": {"enabled": True},
    "window": False,
    "scope": "any",
    "root_object_name": "QgisApp",
    "index": 0,
}

# (selector, 理由に出る文字)
_MISTAKES: list[tuple[Any, str]] = [
    ({"objectName": "ok"}, "objectName"),
    ({"title": "x", "window_title": "x"}, "window_title"),
    ({"title": None}, "'title' must be a string"),
    ({"object_name": 3}, "'object_name' must be a string"),
    ({"attr": "visible"}, "'attr' must be a dict"),
    ({"window": "Main"}, "'window' must be true or false"),
    ({"index": "0"}, "'index' must be a whole number"),
    ({"index": True}, "'index' must be a whole number"),
    ({"scope": "modl"}, "unknown scope 'modl'"),
    ({"scope": "modal_stack[x]"}, "unknown scope"),
    ({"text_re": "Save ("}, "regular expression"),
    ({"object_name_re": "["}, "regular expression"),
    ({"object_name": "a", "_scope_chain": [{"scope": "any"}, {"objectName": "b"}]}, "objectName"),
    ("ok", "must be a dict"),
]


class TestSelectorProblem:
    @pytest.mark.parametrize("key", sorted(_ALL_KEYS))
    def test_every_documented_key_is_accepted(self, key: str) -> None:
        assert selector_problem({key: _ALL_KEYS[key]}) is None

    @pytest.mark.parametrize(
        "scope", ["modal", "active_window", "popup", "any", "modal_stack[0]", "modal_stack[-1]"]
    )
    def test_every_scope_is_accepted(self, scope: str) -> None:
        assert selector_problem({"scope": scope}) is None

    def test_a_chain_and_an_empty_selector_are_accepted(self) -> None:
        assert selector_problem({}) is None
        assert selector_problem({"text": "a", "_scope_chain": [{"scope": "any"}]}) is None

    @pytest.mark.parametrize(("selector", "fragment"), _MISTAKES)
    def test_a_mistake_is_named(self, selector: Any, fragment: str) -> None:
        problem = selector_problem(selector)
        assert problem is not None
        assert fragment in problem

    def test_a_snapshot_lookup_raises(self) -> None:
        """以前は知らないキーが消えて、残りの条件だけで別の部品に当たっていた。"""
        snapshot = {"active_modal": {"class": "QDialog", "object_name": "dlg"}}
        with pytest.raises(InvalidSelectorError, match="objectName"):
            find_in_snapshot(snapshot, {"objectName": "ok", "index": 0})

    def test_live_only_keys_are_still_their_own_error(self) -> None:
        with pytest.raises(LiveOnlySelectorError):
            find_in_snapshot({}, {"window": True})


class TestPredicate:
    def test_window_keys_popup_and_the_catch_all_are_accepted(self) -> None:
        keys = (
            "class",
            "class_inherits",
            "object_name",
            "object_name_re",
            "title",
            "title_contains",
            "window",
        )
        assert predicate_problem({**{k: _ALL_KEYS[k] for k in keys}, "popup": True}) is None
        assert predicate_problem({}) is None

    @pytest.mark.parametrize(
        "predicate",
        [
            {"window_title": "Bad Layers"},
            {"text": "Delete?"},  # 窓の record に文字は無く、決して当たらない
            {"scope": "modal", "title": "x"},
            {"popup": "yes"},
            {"object_name_re": "("},
        ],
    )
    def test_a_predicate_that_would_lose_a_condition_is_refused(
        self, predicate: dict[str, Any]
    ) -> None:
        """以前は {"window_title": ...} が {} と同じになり、どの窓にも答えていた。"""
        registry = DialogHandlerRegistry()
        with pytest.raises(DialogPredicateError) as excinfo:
            registry.register("h", predicate, "button", button="Yes")
        assert isinstance(excinfo.value, DialogHandlerError)
        assert len(registry) == 0


def _not_found(reason: str, **diagnostics: Any) -> dict[str, Any]:
    return {
        "exists": False,
        "visible": False,
        "enabled": False,
        "diagnostics": {"reason": reason, **diagnostics},
    }


class TestWaiting:
    @pytest.mark.parametrize("until", ["hidden", "visible", "count", "text", "unchecked"])
    def test_validate_refuses_a_mistake_without_waiting(self, until: str) -> None:
        expected = {"count": 0, "text": "x"}.get(until)
        problem = waiting.validate(until, {"scope": "modl"}, expected, None)
        assert problem is not None
        assert "modl" in problem

    def test_a_refusal_from_qgis_is_not_read_as_gone(self) -> None:
        check = _not_found("invalid_selector", message="unknown scope 'modl'")
        with pytest.raises(InvalidSelectorError, match="modl"):
            waiting.evaluate_check("hidden", check)
        with pytest.raises(InvalidSelectorError, match="modl"):
            waiting.count_from_check(check)

    def test_no_place_to_search_is_gone_only_if_nothing_is_visible(self) -> None:
        """モーダルが閉じて QGIS が後ろにあるなら「消えた」。まだ見えていれば違う。"""
        closed = _not_found("no_root_widget", scope="modal", matches_elsewhere=0)
        still_there = _not_found("no_root_widget", scope="modal", matches_elsewhere=2)
        assert waiting.evaluate_check("hidden", closed) is True
        assert waiting.count_from_check(closed) == 0
        assert waiting.evaluate_check("hidden", still_there) is False
        assert waiting.evaluate_check("visible", still_there) is False
        assert waiting.count_from_check(still_there) == 2

    @pytest.mark.parametrize("reason", ["no_match", "no_popup", "no_modals_in_stack"])
    def test_not_there_now_is_still_gone(self, reason: str) -> None:
        assert waiting.evaluate_check("hidden", _not_found(reason)) is True
        assert waiting.count_from_check(_not_found(reason)) == 0

    @pytest.mark.parametrize(
        ("node", "checked", "unchecked"),
        [
            ({"class": "QCheckBox", "text": "Snap", "checked": True}, True, False),
            ({"class": "QGroupBox", "title": "Options", "checked": False}, False, True),
            ({"class": "QLabel", "text": "Remember me"}, False, False),
            ({"class": "QPushButton", "text": "OK"}, False, False),
            ({"class": "QSpinBox", "value": 1}, False, False),
            ({"class": "QLineEdit", "text": ""}, False, False),
        ],
    )
    def test_only_a_check_state_meets_checked_and_unchecked(
        self, node: dict[str, Any], checked: bool, unchecked: bool
    ) -> None:
        snapshot = {"active_modal": {**node, "object_name": "w"}}
        for until, met in (("checked", checked), ("unchecked", unchecked)):
            found, value = waiting.read_node(until, snapshot, {"object_name": "w"})
            assert found is True
            assert waiting.evaluate_node(until, value, None, found=found) is met


_EDIT = {"class": "QDialog", "title": "Edit"}
_ASK = {"class": "QMessageBox", "title": "Discard?"}


class TestAnsweredWindows:
    """答えても閉じなかった窓に、上に別の窓が開いて閉じるたびに答え直さない。"""

    def _registry(self) -> DialogHandlerRegistry:
        registry = DialogHandlerRegistry()
        registry.register("edit", {"title": "Edit"}, "reject")
        registry.register("ask", {"title": "Discard?"}, "button", button="No")
        return registry

    def _names(
        self, registry: DialogHandlerRegistry, steps: list[tuple[Any, Any, set[Any]]]
    ) -> list[str | None]:
        specs = [registry.select_for_modal(k, rec, open_ids=ids) for k, rec, ids in steps]
        return [spec.name if spec is not None else None for spec in specs]

    def test_a_window_that_stays_open_is_answered_once(self) -> None:
        names = self._names(
            self._registry(),
            [
                ("a", _EDIT, {"a"}),
                ("b", _ASK, {"a", "b"}),
                ("a", _EDIT, {"a"}),
                ("c", _ASK, {"a", "c"}),
                ("a", _EDIT, {"a"}),
            ],
        )
        assert names == ["edit", "ask", None, "ask", None]

    def test_a_popup_over_an_answered_window_does_not_answer_it_again(self) -> None:
        popup = {"class": "QComboBoxPrivateContainer", "popup": True}
        names = self._names(
            self._registry(),
            [("a", _EDIT, {"a"}), ("p", popup, {"a", "p"}), ("a", _EDIT, {"a"})],
        )
        assert names == ["edit", None, None]

    def test_the_same_window_opened_again_is_answered_again(self) -> None:
        """ホストが使い回す確認の窓（同じオブジェクト）は、開くたびに答える。"""
        names = self._names(
            self._registry(),
            [
                ("a", _EDIT, {"a"}),
                ("b", _ASK, {"a", "b"}),
                ("a", _EDIT, {"a"}),
                ("b", _ASK, {"a", "b"}),
            ],
        )
        assert names == ["edit", "ask", None, "ask"]

    def test_registering_answers_the_open_windows_again(self) -> None:
        registry = self._registry()
        assert self._names(registry, [("a", _EDIT, {"a"})]) == ["edit"]
        registry.register("other", {"title": "Other"}, "close")
        assert self._names(registry, [("a", _EDIT, {"a"})]) == ["edit"]

    def test_keys_of_closed_windows_do_not_pile_up(self) -> None:
        registry = self._registry()
        self._names(registry, [(n, _ASK, {"a", n}) for n in range(50)])
        assert registry._answered == {49}
        registry.select_for_modal(None, None)
        assert registry._answered == set()
