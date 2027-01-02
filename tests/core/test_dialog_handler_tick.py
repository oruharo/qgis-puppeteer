"""dialog handler の見回りと、押すボタンの探し方（Qt は代役）。

本物の Qt での動きは ``test_queued_operations.py`` と ``test_dialog_handler_buttons.py``。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from tests.core._fake_qgis import fake_qgis


class _QObject:
    pass


class _Widget(_QObject):
    def __init__(self, parent: _Widget | None = None) -> None:
        self.parent_widget = parent
        self.children: list[_Widget] = []
        self.visible = True
        self.name = ""
        if parent is not None:
            parent.children.append(self)

    def window(self) -> Any:
        if isinstance(self, _Dialog) or self.parent_widget is None:
            return self
        return self.parent_widget.window()

    def findChildren(self, kind: type, name: str | None = None) -> list[Any]:  # noqa: N802
        found = [c for c in self.children if isinstance(c, kind)]
        return found + [g for c in self.children for g in c.findChildren(kind)]

    def isVisible(self) -> bool:  # noqa: N802
        return self.visible

    def objectName(self) -> str:  # noqa: N802
        return self.name


class _Button(_Widget):
    def __init__(
        self, text: str, parent: _Widget, *, visible: bool = True, enabled: bool = True
    ) -> None:
        super().__init__(parent)
        self.visible, self.enabled, self.label, self.clicks = visible, enabled, text, 0
        self.name = f"btn{len(parent.children)}"

    def text(self) -> str:
        return self.label

    def isEnabled(self) -> bool:  # noqa: N802
        return self.enabled

    def click(self) -> None:
        self.clicks += 1


class _CheckBox(_Button):
    pass


class _RadioButton(_Button):
    pass


class _StandardButton:
    Ok: Any


_StandardButton.Ok = _StandardButton()


class _ButtonBox(_Widget):
    StandardButton = _StandardButton

    def button(self, _standard: Any) -> Any:
        return next((c for c in self.children if getattr(c, "standard", False)), None)

    def buttons(self) -> list[Any]:
        return list(self.children)


class _Dialog(_Widget):
    """開く・閉じるたびに Show / Hide を event filter へ渡す窓。"""

    def __init__(self, parent: _Widget | None = None, title: str = "確認") -> None:
        super().__init__(parent)
        self.title, self.filters, self.properties = title, [], {}
        self.answers: list[str] = []
        self.on_answer: Callable[[], None] = self.hide
        self.visible = False

    def windowTitle(self) -> str:  # noqa: N802
        return self.title

    def property(self, name: str) -> Any:
        return self.properties.get(name)

    def setProperty(self, name: str, value: Any) -> None:  # noqa: N802
        self.properties[name] = value

    def installEventFilter(self, watcher: Any) -> None:  # noqa: N802
        self.filters.append(watcher)

    def _event(self, kind: str, spontaneous: bool = False) -> None:
        event = SimpleNamespace(type=lambda: kind, spontaneous=lambda: spontaneous)
        for watcher in list(self.filters):
            assert watcher.eventFilter(self, event) is False

    def show(self) -> None:
        self.visible = True
        self._event("show")

    def hide(self) -> None:
        self.visible = False
        self._event("hide")

    def minimize(self) -> None:
        self._event("hide", spontaneous=True)

    def reject(self) -> None:
        self.answers.append("reject")
        self.on_answer()

    accept = close = reject


class _Menu(_Widget):
    pass


class _World:
    def __init__(self) -> None:
        self.windows: list[_Dialog] = []
        self.queued: list[Callable[[], dict]] = []

    def modal(self) -> Any:
        """後ろのものほど後から開いた窓。"""
        return next((w for w in reversed(self.windows) if w.isVisible()), None)

    def dialog(self, **kwargs: Any) -> _Dialog:
        dialog = _Dialog(**kwargs)
        self.windows.append(dialog)
        return dialog

    def run_queued(self) -> list[dict]:
        due, self.queued = self.queued, []
        return [fn() for fn in due]


@pytest.fixture
def world() -> Iterator[Any]:
    w = _World()
    app = SimpleNamespace(
        instance=lambda: True,
        activePopupWidget=lambda: None,
        activeModalWidget=w.modal,
        topLevelWidgets=lambda: list(w.windows),
    )
    fakes = {
        "qgis.PyQt.QtCore": {
            "QObject": _QObject,
            "QEvent": SimpleNamespace(Type=SimpleNamespace(Hide="hide")),
        },
        "qgis.PyQt.QtWidgets": {
            "QApplication": app,
            "QDialog": _Dialog,
            "QDialogButtonBox": _ButtonBox,
            "QMenu": _Menu,
            "QAbstractButton": _Button,
            "QCheckBox": _CheckBox,
            "QRadioButton": _RadioButton,
        },
        "ui": {"activate_menu_action": None, "qt_record": lambda _widget: {}},
        "queued": {"run_later": lambda fn, **_: w.queued.append(fn)},
    }
    with fake_qgis(fakes) as load:
        tools = load("dialog_handler_tools")
        w.tools = tools  # type: ignore[attr-defined]
        w.registry = tools.get_registry()  # type: ignore[attr-defined]
        w.press = lambda d, button: tools._click_button(d, button)  # type: ignore[attr-defined]
        yield w


class TestReopened:
    def test_a_window_reopened_between_two_ticks_is_answered_again(self, world: Any) -> None:
        dialog = world.dialog()
        world.registry.register("h", {"title": "確認"}, "reject", once=False)
        for _ in range(3):
            dialog.show()  # 見回りより先に、閉じてすぐ開き直される
            assert world.tools.tick()["applied"] is True
            world.run_queued()
        assert dialog.answers == ["reject"] * 3

    def test_a_window_that_stays_open_is_answered_once(self, world: Any) -> None:
        dialog = world.dialog()
        dialog.on_answer = lambda: None
        world.registry.register("h", {}, "reject", once=False)
        dialog.show()
        for _ in range(3):
            world.tools.tick()
            world.run_queued()
        dialog.minimize()
        world.tools.tick()
        world.run_queued()
        assert dialog.answers == ["reject"]

    def test_another_window_opens_while_answering(self, world: Any) -> None:
        """答えで開いた確認が閉じても、閉じなかった下の窓には答え直さない。"""
        below, confirm = world.dialog(title="下"), world.dialog(title="確認")
        below.on_answer = confirm.show
        world.registry.register("h", {}, "reject", once=False)
        below.show()
        for _ in range(4):
            world.tools.tick()
            world.run_queued()
        assert (below.answers, confirm.answers) == (["reject"], ["reject"])

        # その確認が同じオブジェクトで開き直されたら、確認にだけ答える
        confirm.show()
        world.tools.tick()
        world.run_queued()
        assert (below.answers, confirm.answers) == (["reject"], ["reject"] * 2)

    def test_an_unmatched_window_reopened_with_another_title(self, world: Any) -> None:
        dialog = world.dialog(title="別の窓")
        world.registry.register("h", {"title": "確認"}, "reject", once=False)
        dialog.show()
        assert world.tools.tick()["applied"] is False
        dialog.hide()
        dialog.title = "確認"
        dialog.show()
        assert world.tools.tick()["applied"] is True

    @pytest.mark.parametrize("once", [True, False])
    def test_an_answer_is_for_the_showing_it_was_chosen_for(self, world: Any, once: bool) -> None:
        """積んだ答えが動く前に開き直されたら、次の見回りで 1 度だけ答える。"""
        dialog = world.dialog()
        dialog.on_answer = lambda: None
        world.registry.register("h", {}, "reject", once=once)
        dialog.show()
        world.tools.tick()
        dialog.hide()
        dialog.show()
        assert world.run_queued() == [{"success": True, "skipped": "modal_reopened"}]
        for _ in range(2):
            world.tools.tick()
            world.run_queued()
        assert dialog.answers == ["reject"]

    def test_watchers_do_not_pile_up(self, world: Any) -> None:
        world.registry.register("h", {}, "reject", once=False)
        for _ in range(5):
            world.dialog().show()
            world.tools.tick()
            world.run_queued()
        world.tools.tick()
        assert world.tools._watchers == {}


class TestButtons:
    def test_a_plain_button_is_found_by_its_text(self, world: Any) -> None:
        dialog = world.dialog()
        page = _Widget(dialog)
        button = _Button("次へ(&N)", page)
        assert world.press(dialog, "次へ") == {"success": True}
        assert button.clicks == 1

    def test_the_button_box_comes_first(self, world: Any) -> None:
        dialog = world.dialog()
        plain = _Button("OK", dialog)
        boxed = _Button("OK", _ButtonBox(dialog))
        boxed.standard = True  # type: ignore[attr-defined]
        for name in ("Ok", "OK"):
            assert world.press(dialog, name) == {"success": True}
        assert (boxed.clicks, plain.clicks) == (2, 0)

    def test_a_hidden_boxed_button_does_not_hide_a_plain_one(self, world: Any) -> None:
        dialog = world.dialog()
        _Button("閉じる", _ButtonBox(dialog), visible=False)
        plain = _Button("閉じる", dialog)
        assert world.press(dialog, "閉じる") == {"success": True}
        assert plain.clicks == 1

    def test_the_same_text_twice_is_refused(self, world: Any) -> None:
        dialog = world.dialog()
        buttons = [_Button("削除", dialog), _Button("削除", dialog, enabled=False)]
        result = world.press(dialog, "削除")
        assert result["error"] == "dialog_button_ambiguous"
        assert result["details"]["candidates"] == [b.name for b in buttons]
        assert [b.clicks for b in buttons] == [0, 0]

    def test_a_hidden_twin_is_not_counted(self, world: Any) -> None:
        dialog = world.dialog()
        _Button("次へ", dialog, visible=False)
        shown = _Button("次へ", dialog)
        assert world.press(dialog, "次へ") == {"success": True}
        assert shown.clicks == 1

    @pytest.mark.parametrize(
        ("state", "error"),
        [({"enabled": False}, "widget_disabled"), ({"visible": False}, "widget_not_visible")],
    )
    def test_a_button_a_person_cannot_press(self, world: Any, state: dict, error: str) -> None:
        dialog = world.dialog()
        button = _Button("完了", dialog, **state)
        assert world.press(dialog, "完了")["error"] == error
        assert button.clicks == 0

    def test_checks_and_other_windows_are_not_buttons_of_the_dialog(self, world: Any) -> None:
        dialog = world.dialog()
        _CheckBox("はい", dialog)
        _RadioButton("はい", dialog)
        child = _Dialog(dialog)
        _Button("はい", child)
        _Button("はい", _ButtonBox(child))
        _Button("いいえ", dialog)
        result = world.press(dialog, "はい")
        assert result["error"] == "dialog_button_not_found"
        assert result["details"]["available"] == ["いいえ"]
