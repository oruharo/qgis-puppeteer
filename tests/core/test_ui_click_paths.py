"""``click()`` の既定の左クリックの道（ADR-0007 D6・D7）。

コンボは部品自身の呼び出しに揃えて一覧を開く。``click()`` を持たない独自の部品は、
人と同じく中心へのマウスで押す（押す点の重なりも確かめる）。
``qgis.PyQt`` が import できる環境（QGIS の Python、``scripts/qt_tests.py``）でだけ走る。
無ければ全件 skip。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QtWidgets = pytest.importorskip("qgis.PyQt.QtWidgets")
QtCore = pytest.importorskip("qgis.PyQt.QtCore")

from qgis_puppeteer.qgis_tools import exception_recorder  # noqa: E402
from qgis_puppeteer.qgis_tools.canvas_tools import press_key  # noqa: E402
from qgis_puppeteer.qgis_tools.ui import (  # noqa: E402
    check,
    click_widget,
    fill,
    is_not_covered_by_modal,
    select,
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
    window.resize(300, 300)
    window.show()
    QApplication.processEvents()
    exception_recorder.clear()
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
        exception_recorder.clear()


class _Pad(QtWidgets.QWidget):
    """``click()`` を持たない独自の部品。押された位置を残す。"""

    def __init__(self) -> None:
        super().__init__()
        self.pressed: list[tuple[int, int]] = []
        self.setMinimumSize(80, 40)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802 - Qt の名前
        self.pressed.append((event.pos().x(), event.pos().y()))


def _add(host: Any, widget: Any, name: str) -> Any:
    widget.setObjectName(name)
    host.layout().addWidget(widget)
    QApplication.processEvents()
    return widget


def _sel(name: str) -> dict:
    return {"object_name": name, "root_object_name": "host"}


def test_a_combo_click_opens_its_list_and_select_still_works(host: Any) -> None:
    combo = _add(host, QtWidgets.QComboBox(), "combo")
    combo.addItems(["a", "b"])

    result = click_widget(_sel("combo"))

    assert result["success"] is True
    assert combo.view().isVisible() is True
    assert QApplication.activePopupWidget() is not None  # 一覧が開いてフォーカスを持つ
    # 一覧が開いていても select はそのまま選べる（D7）
    assert select(_sel("combo"), "b")["success"] is True
    assert combo.currentText() == "b"
    assert combo.view().isVisible() is False


def test_a_widget_without_click_is_pressed_at_its_center(host: Any) -> None:
    pad = _add(host, _Pad(), "pad")

    result = click_widget(_sel("pad"))

    assert result["success"] is True
    center = pad.rect().center()
    assert pad.pressed == [(center.x(), center.y())]


def test_a_widget_without_click_under_another_widget_is_point_covered(host: Any) -> None:
    pad = _add(host, _Pad(), "pad")
    cover = QtWidgets.QLabel("cover", host)
    cover.setGeometry(pad.geometry())
    cover.raise_()
    cover.show()
    QApplication.processEvents()

    result = click_widget(_sel("pad"))

    assert result["error"] == "point_covered"
    assert pad.pressed == []


def test_a_button_that_only_opens_a_menu_does_not_run_its_action(host: Any) -> None:
    """``click()`` だと、メニューを閉じたあとに ``defaultAction`` も動く。"""
    ran: list[bool] = []
    button = _add(host, QtWidgets.QToolButton(), "tool")
    action = QtWidgets.QAction("既定", button)
    action.triggered.connect(lambda *_: ran.append(True))
    menu = QtWidgets.QMenu(button)
    menu.addAction("項目")
    button.setMenu(menu)
    button.setDefaultAction(action)
    button.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
    opened: list[bool] = []

    def close_menu() -> None:
        opened.append(menu.isVisible())
        menu.close()

    QtCore.QTimer.singleShot(200, close_menu)
    assert click_widget(_sel("tool"))["success"] is True
    assert (opened, ran) == ([True], [])


@pytest.mark.parametrize("owner", ["group", "object"])
def test_an_action_behind_a_modal_is_covered_whoever_owns_it(host: Any, owner: str) -> None:
    parent = QtWidgets.QActionGroup(host) if owner == "group" else QtCore.QObject()
    action = QtWidgets.QAction("保存", parent)
    action.setObjectName("save")
    bar = QtWidgets.QToolBar(host)
    bar.addAction(action)
    host.layout().addWidget(bar)
    dialog = QtWidgets.QDialog()
    dialog.setModal(True)
    dialog.show()
    QApplication.processEvents()
    try:
        assert is_not_covered_by_modal(action) is False
        inside = QtWidgets.QToolBar(dialog)
        inside.addAction(action)  # モーダルの中からは選べる
        assert is_not_covered_by_modal(action) is True
    finally:
        dialog.close()
        dialog.deleteLater()
    assert is_not_covered_by_modal(action) is True


class _DeleteOnFocus(QtCore.QObject):
    """フォーカスが来たら、部品が消えたのと同じ合図を出す（前の欄の確定での作り直し）。"""

    def __init__(self, widget: Any) -> None:
        super().__init__()
        self.fired = False
        widget.installEventFilter(self)

    def eventFilter(self, watched: Any, event: Any) -> bool:  # noqa: N802 - Qt の名前
        if event.type() == QtCore.QEvent.Type.FocusIn:
            watched.removeEventFilter(self)
            self.fired = True
            watched.destroyed.emit()
        return False


def _check_box(host: Any) -> Any:
    return _add(host, QtWidgets.QCheckBox("on"), "w")


def _line(host: Any) -> Any:
    return _add(host, QtWidgets.QLineEdit(), "w")


def _combo(host: Any) -> Any:
    combo = QtWidgets.QComboBox()
    combo.addItems(["a", "b"])
    return _add(host, combo, "w")


@pytest.mark.parametrize(
    ("make", "operate"),
    [
        (_check_box, click_widget),
        (_combo, click_widget),
        (_check_box, check),
        (_line, lambda s: fill(s, "x")),
        (_combo, lambda s: select(s, "b")),
        (_line, lambda s: press_key({"text": "x", "target": s})),
    ],
    ids=["click a button", "click a combo", "check", "fill", "select", "press"],
)
def test_every_operation_notices_a_widget_deleted_by_the_focus(
    host: Any, make: Any, operate: Any
) -> None:
    """消えた部品に触ると、C++ が作ったものでは QGIS ごと落ちる。"""
    widget = make(host)
    widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    watcher = _DeleteOnFocus(widget)
    result = operate(_sel("w"))
    assert watcher.fired
    assert result["error"] == "widget_gone", result


def test_a_widget_deleted_when_it_takes_the_focus(host: Any) -> None:
    """前の欄の確定で画面が作り直されると、押す部品がもう無い。"""
    pad = _add(host, _Pad(), "pad")
    pad.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

    class _Delete(QtCore.QObject):
        def eventFilter(self, watched: Any, event: Any) -> bool:  # noqa: N802 - Qt の名前
            if event.type() == QtCore.QEvent.Type.FocusIn:
                watched.removeEventFilter(self)
                gone.append(True)
                watched.destroyed.emit()
            return False

    gone: list[bool] = []
    watcher = _Delete()
    pad.installEventFilter(watcher)
    result = click_widget(_sel("pad"))
    assert gone == [True]
    assert result["error"] == "widget_gone"
    assert pad.pressed == []
