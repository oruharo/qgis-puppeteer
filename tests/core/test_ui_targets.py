"""``qgis_tools.ui`` が、どの部品のどこに送り、何を返すか（Qt 無しの代役で）。

部品の木と、親へ流れるイベントの規則だけを真似た代役（``_fake_widgets``）で、判断の筋道を
確かめる。本物の Qt の部品では ``test_ui_press_points.py`` /
``test_ui_item_choice.py`` / ``test_ui_front_window.py`` /
``test_ui_secret_fields.py``（``scripts/qt_tests.py``）。
"""

from __future__ import annotations

from collections.abc import Iterator
from types import ModuleType
from typing import Any

import pytest
from qgis_puppeteer import waiting
from qgis_puppeteer.errors import failure

from tests.core import _fake_widgets as qt
from tests.core._fake_qgis import fake_qgis

PRESS = ["press", "release"]


@pytest.fixture
def ui() -> Iterator[ModuleType]:
    qt.QApplication.reset()
    with fake_qgis(qt.fakes()) as load:
        yield load("ui")
    qt.QApplication.reset()


@pytest.fixture
def window(ui: ModuleType) -> qt.QWidget:
    return _window("main")


def _window(name: str, kind: type = qt.QWidget) -> Any:
    window = kind(None, name, (0, 0, 200, 200))
    qt.QApplication.tops.append(window)
    qt.QApplication.active = window
    return window


def _kinds(widget: qt.QWidget) -> list[str]:
    return [kind for kind, _ in widget.events]


# ------------------------------------------------------------
# スクロールする部品と入れ物（A5・A6）
# ------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "events"),
    [
        ("left", PRESS),
        ("double", [*PRESS, "double", "release"]),
        ("right", [*PRESS, "menu"]),
    ],
)
@pytest.mark.parametrize("make", [qt.QPlainTextEdit, qt.QAbstractScrollArea])
def test_a_scrolling_widget_is_pressed_in_its_viewport(
    ui: ModuleType, window: Any, make: type, kind: str, events: list[str]
) -> None:
    text = make(window, "text")
    text.viewport().takes = ("press", "release", "double", "menu")

    result = ui.click_widget({"object_name": "text"}, kind=kind)

    assert result["success"] is True
    assert _kinds(text.viewport()) == events
    assert text.events == []  # 本体に送っても Qt は受け取らない
    assert "accepted" not in result


def test_the_innermost_widget_at_the_point_is_pressed(ui: ModuleType, window: Any) -> None:
    box = qt.QWidget(window, "box", (10, 10, 100, 100))
    row = qt.QWidget(box, "row", (0, 30, 100, 40))
    edit = qt.QWidget(row, "edit", (20, 5, 60, 30), takes=("press", "release"))

    result = ui.click_widget({"object_name": "box"})

    assert result["success"] is True
    assert edit.events == [("press", (30, 15)), ("release", (30, 15))]
    assert result["pressed_widget"]["object_name"] == "edit"
    assert box.events == row.events == []


def test_a_custom_widget_that_ignores_the_event_is_not_a_failure(
    ui: ModuleType, window: Any
) -> None:
    pad = qt.QWidget(window, "pad")

    result = ui.click_widget({"object_name": "pad"})

    assert result["success"] is True
    assert _kinds(pad) == PRESS
    assert result["accepted"] is False
    assert "hint" in result


def test_an_event_the_child_ignores_reaches_the_parent(ui: ModuleType, window: Any) -> None:
    tile = qt.QWidget(window, "tile", takes=("press", "release"))
    qt.QWidget(tile, "caption")

    result = ui.click_widget({"object_name": "tile"})

    assert _kinds(tile) == PRESS
    assert "accepted" not in result


def test_nothing_is_sent_to_a_widget_that_went_away(ui: ModuleType, window: Any) -> None:
    class Once(qt.QWidget):
        def handle(self, event: Any, pos: Any) -> bool:
            super().handle(event, pos)
            self.destroyed.emit()
            return False

    once = Once(window, "once")
    result = ui.click_widget({"object_name": "once"}, kind="double")
    assert result["success"] is True
    assert _kinds(once) == ["press"]


# ------------------------------------------------------------
# チェックの付く枠（A6）
# ------------------------------------------------------------


@pytest.fixture
def group(window: Any) -> qt.QGroupBox:
    box = qt.QGroupBox(window, "group")
    box.checkable = True
    qt.QWidget(box, "inside", (20, 20, 70, 70))
    return box


def test_a_click_on_a_checkable_group_box_toggles_it(ui: ModuleType, group: Any) -> None:
    assert ui.click_widget({"object_name": "group"})["success"] is True
    assert group.checked is True
    assert group.events[0] == ("press", (5, 5))


def test_check_and_uncheck_press_the_check_box_of_the_group(ui: ModuleType, group: Any) -> None:
    result = ui.check({"object_name": "group"})
    assert (result["success"], result["value_after"], group.checked) == (True, True, True)
    sent = len(group.events)
    assert ui.check({"object_name": "group"})["success"] is True
    assert len(group.events) == sent  # もう付いていれば押さない
    assert ui.uncheck({"object_name": "group"})["value_after"] is False
    assert ui.set_value({"object_name": "group"}, True)["value_after"] is True
    assert ui.fill({"object_name": "group"}, "x")["error"] == "wrong_method"


def test_a_plain_group_box_has_no_check(ui: ModuleType, group: Any) -> None:
    group.checkable = False
    assert ui.check({"object_name": "group"})["error"] == "unsupported_widget_type"


# ------------------------------------------------------------
# メニューを持つ QAction（A4）
# ------------------------------------------------------------


def _bar(window: Any) -> tuple[qt.QMenuBar, qt.QAction, qt.QMenu]:
    bar = qt.QMenuBar(window, "bar", (0, 0, 200, 20))
    bar.add(qt.QAction(window, "File", qt.QMenu(window, "fileMenu", visible=False)))
    menu = qt.QMenu(window, "pluginsMenu", visible=False)
    return bar, bar.add(qt.QAction(window, "Plugins", menu)), menu


PLUGINS = {"class": "QAction", "text": "Plugins"}


def test_a_menu_bar_item_is_pressed_at_its_place_and_opens(ui: ModuleType, window: Any) -> None:
    bar, action, menu = _bar(window)

    result = ui.click_widget(PLUGINS)

    assert (result["success"], result["menu_opened"], menu.shown) == (True, True, True)
    assert bar.events[0] == ("press", (30, 10))
    assert action.triggered == 0
    assert qt.QApplication.effects == [False, True]  # 効果は止めて戻す


def test_an_open_menu_is_not_pressed_shut(ui: ModuleType, window: Any) -> None:
    bar, _action, menu = _bar(window)
    menu.shown = True
    assert ui.click_widget(PLUGINS)["success"] is True
    assert (menu.shown, bar.events) == (True, [])


def test_a_menu_that_does_not_open_is_a_failure(ui: ModuleType, window: Any) -> None:
    bar, _action, _menu = _bar(window)
    bar.handle = lambda *_: True  # type: ignore[method-assign] - 押しても開かない
    assert ui.click_widget(PLUGINS)["error"] == "menu_not_opened"

    bar.room = 1  # 幅が足りず、帯に入らない
    result = ui.click_widget(PLUGINS)
    assert (result["success"], result["error"]) == (False, "menu_not_opened")
    assert "widen" in result["details"]["hint"]


def test_a_submenu_of_a_closed_menu_is_a_failure(ui: ModuleType, window: Any) -> None:
    action = qt.QAction(window, "Export", qt.QMenu(window, "sub", visible=False))
    action.hosts = [qt.QMenu(window, "closed", visible=False), window]

    result = ui.click_widget({"class": "QAction", "text": "Export"})

    assert (result["success"], result["error"]) == (False, "menu_not_opened")
    assert 'scope="popup"' in result["details"]["hint"]
    assert action.triggered == 0


@pytest.mark.parametrize(("mode", "opened"), [("InstantPopup", True), ("MenuButtonPopup", False)])
def test_a_tool_button_does_what_a_press_on_it_does(
    ui: ModuleType, window: Any, mode: str, opened: bool
) -> None:
    button = qt.QToolButton(window, "button")
    button.mode = qt.QToolButton.ToolButtonPopupMode[mode]
    action = qt.QAction(window, "Add", qt.QMenu(window, "addMenu", visible=False))
    action.hosts = [button]

    result = ui.click_widget({"class": "QAction", "text": "Add"})

    assert (result["success"], result["menu_opened"]) == (True, opened)
    assert (button.menus, button.clicks) == (int(opened), int(not opened))


def test_an_action_without_a_menu_is_triggered(ui: ModuleType, window: Any) -> None:
    action = qt.QAction(window, "Save")
    assert ui.click_widget({"class": "QAction", "text": "Save"})["success"] is True
    assert action.triggered == 1


def test_a_menu_bar_has_nothing_at_its_centre(ui: ModuleType, window: Any) -> None:
    bar, _action, _menu = _bar(window)
    result = ui.click_widget({"object_name": "bar"})
    assert (result["success"], result["error"]) == (False, "no_item_at_point")
    assert bar.events == []


# ------------------------------------------------------------
# スクロールの外（B20）
# ------------------------------------------------------------


def test_a_widget_outside_the_scroll_area_is_scrolled_into_view(
    ui: ModuleType, window: Any
) -> None:
    area = qt.QScrollArea(window, "area", (0, 0, 200, 100))
    pad = qt.QWidget(area.widget(), "pad", (0, 600, 100, 40), takes=("press", "release"))

    result = ui.click_widget({"object_name": "pad"})

    assert result["success"] is True
    assert area.widget().y < 0
    assert pad.events == [("press", (50, 20)), ("release", (50, 20))]


def test_the_point_of_a_tall_widget_is_scrolled_into_view(ui: ModuleType, window: Any) -> None:
    area = qt.QScrollArea(window, "area", (0, 0, 200, 100))
    group = qt.QGroupBox(area.widget(), "group", (0, 300, 100, 500))
    group.checkable = True
    assert ui.check({"object_name": "group"})["success"] is True
    assert 0 <= area.widget().y + 300 < 100


# ------------------------------------------------------------
# 無効な項目（B14）
# ------------------------------------------------------------


@pytest.mark.parametrize("value", ["two", 1])
def test_set_value_refuses_a_disabled_tab(ui: ModuleType, window: Any, value: Any) -> None:
    tabs = qt.QTabWidget(window, "tabs")
    result = ui.set_value({"object_name": "tabs"}, value)
    assert (result["success"], result["error"], tabs.current) == (False, "item_disabled", 0)


# ------------------------------------------------------------
# ほかの窓に残っているもの（A3）
# ------------------------------------------------------------


@pytest.fixture
def two_windows(window: Any) -> tuple[Any, Any]:
    """``spinner`` のある窓の前に、別の窓が出ている。"""
    spinner = qt.QWidget(window, "spinner")
    return spinner, _window("front")


SPINNER = {"object_name": "spinner"}


def _hidden(ui: ModuleType, selector: dict) -> bool:
    return waiting.evaluate("hidden", ui.inspect_widget(selector))


def _count(ui: ModuleType, selector: dict) -> int:
    return waiting.read(ui.inspect_widget(selector), "count")


@pytest.mark.parametrize(
    "selector", [SPINNER, {**SPINNER, "_scope_chain": [{"object_name": "main"}]}]
)
def test_another_window_in_front_does_not_hide_a_widget(
    ui: ModuleType, two_windows: tuple[Any, Any], selector: dict
) -> None:
    spinner, _front = two_windows

    check = ui.inspect_widget(selector)
    assert waiting.evaluate("hidden", check) is False
    assert check["status"] == "elsewhere"
    assert check["diagnostics"]["elsewhere"][0]["object_name"] == "main"
    assert "scope" in check["diagnostics"]["hint"]
    assert _count(ui, selector) == 1

    spinner.shown = False
    assert _hidden(ui, selector) is True
    assert _count(ui, selector) == 0


def test_a_hidden_match_in_front_does_not_hide_the_visible_one(
    ui: ModuleType, two_windows: tuple[Any, Any]
) -> None:
    _spinner, front = two_windows
    qt.QWidget(front, "spinner", visible=False)
    assert _hidden(ui, SPINNER) is False


def test_a_hidden_match_picked_by_index_looks_only_at_other_windows(
    ui: ModuleType, two_windows: tuple[Any, Any]
) -> None:
    spinner, front = two_windows
    spinner.shown = False
    qt.QWidget(front, "spinner")
    qt.QWidget(front, "spinner", visible=False)
    assert _hidden(ui, {**SPINNER, "index": 1}) is True


@pytest.mark.parametrize(
    "where", [{"scope": "modal"}, {"scope": "active_window"}, {"root_object_name": "front"}]
)
def test_a_written_scope_looks_only_there(
    ui: ModuleType, two_windows: tuple[Any, Any], where: dict
) -> None:
    assert _hidden(ui, {**SPINNER, **where}) is True
    assert _count(ui, {**SPINNER, **where}) == 0


def test_an_item_of_a_closed_menu_is_not_a_visible_match(
    ui: ModuleType, two_windows: tuple[Any, Any]
) -> None:
    spinner, _front = two_windows
    main = spinner.parent()
    action = qt.QAction(main, "Delete")
    action.hosts = [qt.QMenu(main, "menu", visible=False), main]
    assert _hidden(ui, {"text": "Delete"}) is True
    action.hosts[0].shown = True
    assert _hidden(ui, {"text": "Delete"}) is False


def test_waiting_before_an_operation_does_not_search_every_window(
    ui: ModuleType, two_windows: tuple[Any, Any]
) -> None:
    check = ui.inspect_widget(SPINNER, operation="click")
    assert (check["status"], check["count"]) == ("not_found", 0)


def test_two_matches_in_front_stay_ambiguous(ui: ModuleType, two_windows: tuple[Any, Any]) -> None:
    _spinner, front = two_windows
    for _ in range(2):
        qt.QWidget(front, "spinner")
    check = ui.inspect_widget(SPINNER)
    assert (check["status"], check["count"]) == ("ambiguous", 2)
    assert "elsewhere" not in check["diagnostics"]


# ------------------------------------------------------------
# 秘密の欄（B46）
# ------------------------------------------------------------


def test_children_of_a_parent_that_is_not_there_are_not_counted(
    ui: ModuleType, window: Any
) -> None:
    """``index`` で指した 2 つ目の親が無い。子の数は 0 で、親の数ではない。"""
    qt.QWidget(qt.QWidget(window, "panel"), "row")
    panel = {"object_name": "panel"}
    assert _count(ui, {"object_name": "row", "_scope_chain": [{**panel, "index": 1}]}) == 0
    assert _count(ui, {"object_name": "row", "_scope_chain": [panel]}) == 1


def _editor(window: Any, name: str) -> Any:
    """QGIS の画面。Python からは基底の型に見えても、Qt の型の名前は分かる。"""
    return type(name, (qt.QWidget,), {})(window, name)


def test_a_token_in_a_plain_text_edit_is_masked_everywhere(ui: ModuleType, window: Any) -> None:
    token = qt.QPlainTextEdit(_editor(window, "QgsAuthEsriTokenEdit"), "mTokenEdit")
    token.content = "s3cret"

    assert ui.describe.describe_widget(token, 0, True)["masked"] is True
    assert "s3cret" not in str(ui.describe.describe_widget(window, 8, True))
    assert ui.widget.widget_summary(token)["masked"] is True
    found = ui.inspect_widget({"text_contains": "s3cret", "scope": "any"})
    assert found["status"] == "not_found"


def test_the_same_name_on_an_ordinary_screen_is_not_masked(ui: ModuleType, window: Any) -> None:
    text = qt.QPlainTextEdit(_editor(window, "MyPanel"), "mTokenEdit")
    text.content = "hello"
    assert ui.describe.describe_widget(text, 0, True)["text"] == "hello"
    user = qt.QLineEdit(_editor(window, "QgsAuthBasicEdit"), "leUsername", text="me")
    assert ui.widget.widget_summary(user)["text"] == "me"


def test_an_editor_inside_a_secret_table_and_a_shown_password_are_masked(
    ui: ModuleType, window: Any
) -> None:
    table = qt.QAbstractScrollArea(_editor(window, "QgsAuthApiHeaderEdit"), "tblwdgHeaderPairs")
    cell = qt.QLineEdit(table.viewport(), "", text="s3cret")
    assert ui.widget.text_of(cell) is None
    shown = qt.QLineEdit(_editor(window, "QgsAuthBasicEdit"), "lePassword", text="s3cret")
    assert ui.widget.text_of(shown) is None


def test_a_failure_on_a_secret_field_drops_the_requested_value(ui: ModuleType, window: Any) -> None:
    token = qt.QPlainTextEdit(_editor(window, "QgsAuthEsriTokenEdit"), "mTokenEdit")
    result = ui.state.mask_result(
        token,
        failure("row_not_found", value="s3cret", text="s3cret", available=["s3cret"]),
    )
    assert "s3cret" not in str(result)
    assert result["details"]["masked"] is True


# ------------------------------------------------------------
# 行を押す列（B10）と、日付・時刻の部品の種類（B13）
# ------------------------------------------------------------


@pytest.mark.parametrize("path", [[3], [0, 3]])
def test_a_row_is_pressed_in_the_column_that_matched(
    ui: ModuleType, monkeypatch: pytest.MonkeyPatch, path: list[int]
) -> None:
    asked: list[Any] = []

    def press(_widget: Any, kind: str, cell: Any, _result: dict, *, through: bool) -> dict:
        asked.append((kind, cell, through))
        return failure("widget_covered")

    class Index:
        def column(self) -> int:
            return 2

        def row(self) -> int:
            return 3

        def parent(self) -> None:
            return None

    class View:
        def model(self) -> Any:
            return self

        def index(self, *_args: Any) -> Index:
            return Index()

    monkeypatch.setattr(ui.by_hand, "mouse_press", press)
    monkeypatch.setattr(ui.by_hand, "row_path", lambda *_: path)
    ui.by_hand._row_by_hand(View(), Index())

    where = {"row": 3} if len(path) == 1 else {"path": path}
    assert asked == [("left", {**where, "column": 2}, False)]


@pytest.mark.parametrize(
    ("name", "kind"),
    [("QgsDateEdit", "date"), ("QgsTimeEdit", "time"), ("QgsDateTimeEdit", "datetime")],
)
def test_the_kind_of_a_qgis_date_editor_is_read_from_its_qt_class(
    ui: ModuleType, window: Any, name: str, kind: str
) -> None:
    edit = type(name, (ui.widget.QDateTimeEdit,), {})(window, "edit")
    assert ui.widget.date_time_kind(edit) == kind
    assert ui.widget.date_time_kind(ui.widget.QDateEdit(window)) == "date"
    assert ui.widget.date_time_kind(ui.widget.QTimeEdit(window)) == "time"
    assert ui.widget.date_time_kind(ui.widget.QDateTimeEdit(window)) == "datetime"
