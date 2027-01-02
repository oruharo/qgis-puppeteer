"""``click`` / ``check`` が、人の押す点の部品に届くか（ADR-0007 D2.3・D6）。

スクロールする部品の viewport、入れ物の中の部品、チェックの付く枠、メニューバーの項目、
スクロールの外の部品。``qgis.PyQt`` が import できる環境（QGIS の Python、
``scripts/qt_tests.py``）でだけ走る。無ければ全件 skip。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QtWidgets = pytest.importorskip("qgis.PyQt.QtWidgets")
QtCore = pytest.importorskip("qgis.PyQt.QtCore")

from qgis_puppeteer.qgis_tools.ui_tools import (  # noqa: E402
    check,
    click_widget,
    fill,
    select,
    set_value,
    uncheck,
)

QApplication = QtWidgets.QApplication
Qt = QtCore.Qt


@pytest.fixture(scope="module")
def app() -> Any:
    return QApplication.instance() or QApplication([])


@pytest.fixture
def host(app: Any) -> Iterator[Any]:
    window = QtWidgets.QWidget()
    window.setObjectName("host")
    window.setLayout(QtWidgets.QVBoxLayout())
    window.resize(400, 400)
    window.show()
    QApplication.processEvents()
    try:
        yield window
    finally:
        popup = QApplication.activePopupWidget()
        if popup is not None:
            popup.close()
        window.close()
        window.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        app.processEvents()


def _add(host: Any, widget: Any, name: str = "w") -> Any:
    widget.setObjectName(name)
    host.layout().addWidget(widget)
    QApplication.processEvents()
    return widget


def _sel(name: str = "w") -> dict:
    return {"object_name": name, "root_object_name": "host"}


def _record(signal: Any) -> list[Any]:
    seen: list[Any] = []
    signal.connect(lambda *args: seen.append(args[0] if args else True))
    return seen


# ------------------------------------------------------------
# スクロールする部品（A5）
# ------------------------------------------------------------


@pytest.mark.parametrize("make", [QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit])
def test_a_double_click_in_a_text_field_selects_a_word(host: Any, make: Any) -> None:
    edit = _add(host, make())
    edit.setPlainText("\n".join(["wordwordwordwordwordwordwordword" * 3] * 60))
    QApplication.processEvents()

    result = click_widget(_sel(), kind="double")

    assert result["success"] is True
    assert edit.textCursor().selectedText() != ""


@pytest.mark.parametrize(
    "make", [QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit, QtWidgets.QGraphicsView]
)
def test_a_right_click_reaches_the_context_menu(host: Any, make: Any) -> None:
    view = _add(host, make())
    view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    asked = _record(view.customContextMenuRequested)

    result = click_widget(_sel(), kind="right")

    assert result["success"] is True
    assert len(asked) == 1


def test_a_click_in_a_graphics_view_reaches_the_scene(host: Any) -> None:
    class Scene(QtWidgets.QGraphicsScene):
        pressed = 0

        def mousePressEvent(self, event: Any) -> None:  # noqa: N802 - Qt の名前
            self.pressed += 1
            event.accept()

    scene = Scene(0, 0, 50, 50)
    view = _add(host, QtWidgets.QGraphicsView())
    view.setScene(scene)

    assert click_widget(_sel())["success"] is True
    assert scene.pressed == 1


# ------------------------------------------------------------
# 入れ物と自作の部品（A6）
# ------------------------------------------------------------


def test_a_click_on_a_container_reaches_the_button_inside(host: Any) -> None:
    box = QtWidgets.QWidget()
    layout = QtWidgets.QVBoxLayout(box)
    button = QtWidgets.QPushButton("Go")
    button.setObjectName("go")
    button.setSizePolicy(
        QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding
    )
    layout.addWidget(button)
    _add(host, box)
    clicked = _record(button.clicked)

    result = click_widget(_sel())

    assert result["success"] is True
    assert clicked == [False]
    assert result["pressed_widget"]["object_name"] == "go"


def test_a_widget_that_handles_and_ignores_the_press_is_not_a_failure(host: Any) -> None:
    class Pad(QtWidgets.QWidget):
        pressed = 0

        def mousePressEvent(self, event: Any) -> None:  # noqa: N802 - Qt の名前
            self.pressed += 1
            event.ignore()

    pad = _add(host, Pad())

    result = click_widget(_sel())

    assert result["success"] is True
    assert pad.pressed == 1
    assert result["accepted"] is False


@pytest.mark.parametrize("flat", [False, True])
@pytest.mark.parametrize("title", ["Options", ""])
def test_a_checkable_group_box_toggles(host: Any, title: str, flat: bool) -> None:
    group = QtWidgets.QGroupBox(title)
    group.setCheckable(True)
    group.setChecked(False)
    group.setFlat(flat)
    inside = QtWidgets.QVBoxLayout(group)
    inside.addWidget(QtWidgets.QLineEdit())
    _add(host, group)
    clicked = _record(group.clicked)

    assert click_widget(_sel())["success"] is True
    assert (group.isChecked(), clicked) == (True, [True])
    assert check(_sel())["success"] is True
    assert clicked == [True]  # もう付いていれば押さない
    result = uncheck(_sel())
    assert (result["success"], result["value_after"], clicked) == (True, False, [True, False])
    assert set_value(_sel(), True)["value_after"] is True
    assert clicked == [True, False]  # set_value では clicked は出ない


def test_a_plain_group_box_cannot_be_checked(host: Any) -> None:
    _add(host, QtWidgets.QGroupBox("Options"))
    assert check(_sel())["error"] == "unsupported_widget_type"


def test_a_tab_bar_with_no_tab_at_its_centre_is_refused(host: Any) -> None:
    bar = _add(host, QtWidgets.QTabBar())
    bar.setExpanding(False)
    bar.addTab("a")
    QApplication.processEvents()
    assert bar.tabAt(bar.rect().center()) == -1
    assert click_widget(_sel())["error"] == "no_item_at_point"


# ------------------------------------------------------------
# メニューを持つ QAction（A4）
# ------------------------------------------------------------


@pytest.fixture
def menu_bar(host: Any) -> Any:
    bar = QtWidgets.QMenuBar()
    bar.setNativeMenuBar(False)
    for name in ("File", "Plugins"):
        bar.addMenu(name).addAction(f"{name} item")
    sub = bar.actions()[1].menu().addMenu("More")
    sub.addAction("deep")
    return _add(host, bar, "bar")


def _item(text: str, **extra: Any) -> dict:
    return {"class": "QAction", "text": text, "root_object_name": "host", **extra}


@pytest.mark.parametrize("animate", [False, True])
def test_a_menu_bar_item_opens_its_menu(menu_bar: Any, animate: bool) -> None:
    effect = Qt.UIEffect.UI_AnimateMenu
    before = QApplication.isEffectEnabled(effect)
    QApplication.setEffectEnabled(effect, animate)
    enabled = QApplication.isEffectEnabled(effect)  # 画面を出さない Qt では、いつも False
    try:
        menu = menu_bar.actions()[1].menu()
        result = click_widget(_item("Plugins"))
        assert (result["success"], result["menu_opened"]) == (True, True)
        assert QApplication.activePopupWidget() is menu
        assert QApplication.isEffectEnabled(effect) is enabled
        assert click_widget(_item("Plugins"))["success"] is True
        assert menu.isVisible()  # もう開いているメニューは閉じない
        chosen = _record(menu.triggered)
        item = {"class": "QAction", "text": "Plugins item", "scope": "popup"}
        assert click_widget(item)["success"] is True
        assert len(chosen) == 1
    finally:
        QApplication.setEffectEnabled(effect, before)


def test_a_submenu_of_a_closed_menu_is_refused(menu_bar: Any) -> None:
    result = click_widget(_item("More"))
    assert (result["success"], result["error"]) == (False, "menu_not_opened")
    assert QApplication.activePopupWidget() is None


def test_a_tool_bar_button_runs_its_own_action(host: Any) -> None:
    bar = _add(host, QtWidgets.QToolBar(), "tools")
    menu = QtWidgets.QMenu(bar)
    menu.addAction("x")
    action = bar.addAction("Add")
    action.setMenu(menu)
    button = bar.widgetForAction(action)
    button.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.MenuButtonPopup)
    QApplication.processEvents()
    triggered = _record(action.triggered)

    result = click_widget(_item("Add"))

    assert (result["success"], result["menu_opened"]) == (True, False)
    assert len(triggered) == 1


# ------------------------------------------------------------
# スクロールの外（B20）
# ------------------------------------------------------------


@pytest.fixture
def far(host: Any) -> Any:
    """スクロールしないと見えない部品の並ぶ ``QScrollArea``。"""
    area = QtWidgets.QScrollArea()
    content = QtWidgets.QWidget()
    layout = QtWidgets.QVBoxLayout(content)
    layout.addSpacing(2000)
    for name, widget in (
        ("edit", QtWidgets.QLineEdit()),
        ("box", QtWidgets.QCheckBox("on")),
        ("combo", QtWidgets.QComboBox()),
        ("button", QtWidgets.QPushButton("go")),
        ("pad", QtWidgets.QLabel("pad")),
    ):
        widget.setObjectName(name)
        layout.addWidget(widget)
    content.findChild(QtWidgets.QComboBox, "combo").addItems(["a", "b"])
    area.setWidget(content)
    _add(host, area, "area")
    return area


@pytest.mark.parametrize(
    ("name", "operate"),
    [
        ("edit", lambda: fill(_sel("edit"), "x")),
        ("box", lambda: check(_sel("box"))),
        ("combo", lambda: select(_sel("combo"), "b")),
        ("button", lambda: click_widget(_sel("button"))),
        ("pad", lambda: click_widget(_sel("pad"))),
        ("pad", lambda: click_widget(_sel("pad"), kind="right")),
    ],
)
def test_a_widget_outside_the_scroll_area_is_shown_first(far: Any, name: str, operate: Any) -> None:
    assert far.verticalScrollBar().value() == 0

    result = operate()

    assert result["success"] is True, result
    widget = far.findChild(QtWidgets.QWidget, name)
    center = widget.mapTo(far.viewport(), widget.rect().center())
    assert far.viewport().rect().contains(center)


def test_set_value_does_not_scroll(far: Any) -> None:
    assert set_value(_sel("edit"), "x")["success"] is True
    assert far.verticalScrollBar().value() == 0
