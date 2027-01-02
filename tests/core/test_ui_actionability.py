"""人にできない操作を Worker で断る（ADR-0007 D2.3・D2.4・D5）。

見えない部品・モーダルの裏の部品には、MCP から呼んでも値が入らず、押せない。
``qgis_inspect_widget`` と操作の直前の確かめは同じ判断をする。``wait=False`` で
積んだ処理は、実行するときにもう一度確かめる。部品と合わない値の操作は
``wrong_method``。状況作りの ``set_value`` は、見えない部品にも入る。
``qgis.PyQt`` が import できる環境（QGIS の Python、``scripts/qt_tests.py``）で
だけ走る。無ければ全件 skip。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QtWidgets = pytest.importorskip("qgis.PyQt.QtWidgets")
QtCore = pytest.importorskip("qgis.PyQt.QtCore")

from qgis_puppeteer.errors import RETRYABLE_ERRORS  # noqa: E402
from qgis_puppeteer.qgis_tools import exception_recorder, queued  # noqa: E402
from qgis_puppeteer.qgis_tools.ui import (  # noqa: E402
    check,
    click_widget,
    close_widget,
    fill,
    inspect_widget,
    is_not_covered_by_modal,
    select,
    set_value,
)

QApplication = QtWidgets.QApplication


@pytest.fixture(scope="module")
def app() -> Any:
    return QApplication.instance() or QApplication([])


@pytest.fixture
def host(app: Any) -> Iterator[Any]:
    window = QtWidgets.QWidget()
    window.setObjectName("host")
    window.setLayout(QtWidgets.QVBoxLayout())
    window.show()
    exception_recorder.clear()
    opened: list[Any] = []
    window.opened = opened  # テストで開いたモーダル。後で閉じる
    try:
        yield window
    finally:
        for dialog in opened:
            dialog.close()
            dialog.deleteLater()
        window.close()
        window.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        app.processEvents()
        exception_recorder.clear()


def _add(host: Any, widget: Any, name: str) -> Any:
    widget.setObjectName(name)
    host.layout().addWidget(widget)
    QApplication.processEvents()
    return widget


def _modal(host: Any) -> Any:
    """exec() せずに開いたモーダル（テストを止めない）。"""
    dialog = QtWidgets.QDialog(host)
    dialog.setObjectName("modal")
    dialog.setWindowTitle("Busy")
    dialog.setModal(True)
    dialog.show()
    host.opened.append(dialog)
    QApplication.processEvents()
    return dialog


def _sel(name: str, root: str = "host") -> dict:
    return {"object_name": name, "root_object_name": root}


def test_a_widget_on_a_hidden_tab_is_not_filled_or_clicked(host: Any) -> None:
    tabs = _add(host, QtWidgets.QTabWidget(), "tabs")
    tabs.addTab(QtWidgets.QWidget(), "front")
    back = QtWidgets.QWidget()
    back.setLayout(QtWidgets.QVBoxLayout())
    edit = QtWidgets.QLineEdit()
    edit.setObjectName("edit")
    button = QtWidgets.QPushButton("Go")
    button.setObjectName("go")
    pressed: list[bool] = []
    button.clicked.connect(lambda: pressed.append(True))
    back.layout().addWidget(edit)
    back.layout().addWidget(button)
    tabs.addTab(back, "back")
    QApplication.processEvents()

    filled = fill(_sel("edit"), "x", wait=False)
    clicked = click_widget(_sel("go"))

    assert filled["error"] == "widget_not_visible"
    assert clicked["error"] == "widget_not_visible"
    assert edit.text() == ""
    assert pressed == []
    assert inspect_widget(_sel("edit"))["visible"] is False
    assert inspect_widget(_sel("edit"), operation="fill")["actionable"] is False

    # 状況作りは見えるかを確かめない（見えていないタブの欄に前提を入れる、D5）
    assert inspect_widget(_sel("edit"), operation="set_value")["actionable"] is True
    result = set_value(_sel("edit"), "x")
    assert result["success"] is True
    assert result["operation"] == "set_value"
    assert edit.text() == "x"


def test_a_widget_behind_a_modal_is_refused_with_the_modal_named(host: Any) -> None:
    edit = _add(host, QtWidgets.QLineEdit(), "edit")
    _modal(host)

    result = fill(_sel("edit"), "x")

    assert result["error"] == "widget_covered"
    assert result["details"]["operation"] == "fill"
    assert result["details"]["covered_by"]["title"] == "Busy"
    assert edit.text() == ""
    assert click_widget(_sel("edit"))["error"] == "widget_covered"
    assert close_widget(_sel("edit"))["error"] == "widget_covered"
    check = inspect_widget(_sel("edit"))
    assert check["not_covered"] is False
    assert check["actionable"] is False


def test_a_widget_inside_the_modal_can_be_used(host: Any) -> None:
    dialog = _modal(host)
    dialog.setLayout(QtWidgets.QVBoxLayout())
    edit = QtWidgets.QLineEdit()
    edit.setObjectName("inner")
    dialog.layout().addWidget(edit)
    QApplication.processEvents()

    result = fill({"object_name": "inner", "scope": "modal"}, "x")

    assert result["success"] is True
    assert edit.text() == "x"


def test_a_read_only_field_is_refused_before_anything_else(host: Any) -> None:
    edit = _add(host, QtWidgets.QLineEdit("keep"), "edit")
    edit.setReadOnly(True)

    assert fill(_sel("edit"), "x")["error"] == "widget_readonly"
    assert set_value(_sel("edit"), "x")["error"] == "widget_readonly"
    assert edit.text() == "keep"


def test_a_queued_click_is_checked_again_when_it_runs(host: Any) -> None:
    """積んだあとでモーダルが開けば、押さずに失敗を残す。"""
    button = _add(host, QtWidgets.QPushButton("Go"), "go")
    pressed: list[bool] = []
    button.clicked.connect(lambda: pressed.append(True))

    queued_result = click_widget(_sel("go"), wait=False)
    _modal(host)  # 積んだ処理が走る前に開く（processEvents の中で積んだ処理も走る）

    assert queued_result["queued"] is True
    assert pressed == []
    records = exception_recorder.get_recent()
    assert len(records) == 1
    assert records[0]["type"] == queued.QUEUED_FAILURE_TYPE
    assert "widget_covered" in records[0]["message"]


def test_a_queued_value_is_checked_again_when_it_runs(host: Any) -> None:
    edit = _add(host, QtWidgets.QLineEdit(), "edit")

    fill(_sel("edit"), "x", wait=False)
    edit.hide()
    QApplication.processEvents()

    assert edit.text() == ""
    records = exception_recorder.get_recent()
    assert len(records) == 1
    assert "widget_not_visible" in records[0]["message"]


def test_an_operation_that_does_not_fit_the_widget_is_refused(host: Any) -> None:
    """check() を入力欄に呼ぶと、これまでは "True" が入って成功していた。"""
    edit = _add(host, QtWidgets.QLineEdit(), "edit")
    combo = _add(host, QtWidgets.QComboBox(), "combo")
    combo.addItems(["a", "b"])

    checked = check(_sel("edit"))
    filled = fill(_sel("combo"), "b")

    assert checked["error"] == "wrong_method"
    assert checked["details"]["operation"] == "check"
    assert "fill" in checked["details"]["hint"]
    assert filled["error"] == "wrong_method"
    assert "select" in filled["details"]["hint"]
    assert edit.text() == ""
    assert combo.currentText() == "a"
    assert "wrong_method" not in RETRYABLE_ERRORS


def test_the_wrong_method_is_told_before_the_widget_is_waited_for(host: Any) -> None:
    """待っても直らない理由を先に返す（見えない部品でも wrong_method）。"""
    edit = _add(host, QtWidgets.QLineEdit(), "edit")
    edit.hide()
    QApplication.processEvents()

    assert select(_sel("edit"), "x")["error"] == "wrong_method"


def test_a_row_check_is_a_check_not_a_select(host: Any) -> None:
    view = _add(host, QtWidgets.QListWidget(), "rows")
    item = QtWidgets.QListWidgetItem("a")
    item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
    item.setCheckState(QtCore.Qt.CheckState.Unchecked)
    view.addItem(item)

    result = check(_sel("rows"), cell={"row": 0})

    assert result["success"] is True
    assert item.checkState() == QtCore.Qt.CheckState.Checked
    assert check(_sel("rows"))["error"] == "wrong_method"


def test_an_open_menu_is_not_covered_by_the_modal_under_it(host: Any) -> None:
    """親の無いメニューはモーダルの子孫でないが、開いていれば人が押せる。"""
    _modal(host)
    menu = QtWidgets.QMenu()
    action = menu.addAction("Item")
    menu.popup(QtCore.QPoint(0, 0))
    QApplication.processEvents()
    try:
        assert is_not_covered_by_modal(action) is True
        menu.close()
        QApplication.processEvents()
        assert is_not_covered_by_modal(action) is False
    finally:
        menu.close()
        menu.deleteLater()


def test_the_refusals_from_these_checks_are_retryable() -> None:
    """Locator が試し直すのは、ここで返す理由（待てば直るもの）。"""
    assert {
        "widget_not_visible",
        "widget_covered",
        "widget_disabled",
        "widget_readonly",
        "point_covered",
    } <= RETRYABLE_ERRORS
    assert "invalid_value" not in RETRYABLE_ERRORS
    assert "value_not_applied" not in RETRYABLE_ERRORS
