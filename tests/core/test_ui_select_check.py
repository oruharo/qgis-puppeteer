"""``select`` / ``check`` / ``uncheck`` は人と同じ道で選ぶ。

setter と違い、人の操作の合図（``activated``・``clicked``・``tabBarClicked`` など）が出る。
人が選べない項目（無効・隠れている）は断る。すでに望む状態の ``check`` / ``uncheck`` は
何もしない。窓がアクティブでない状態から始め、Windows 系と fusion のスタイルで試す。
``qgis.PyQt`` が import できる環境（QGIS の Python、``scripts/qt_tests.py``）でだけ走る。
無ければ全件 skip。
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QtWidgets = pytest.importorskip("qgis.PyQt.QtWidgets")
QtCore = pytest.importorskip("qgis.PyQt.QtCore")
QtGui = pytest.importorskip("qgis.PyQt.QtGui")
QtTest = pytest.importorskip("qgis.PyQt.QtTest")

from qgis_puppeteer.errors import RETRYABLE_ERRORS  # noqa: E402
from qgis_puppeteer.qgis_tools import exception_recorder  # noqa: E402
from qgis_puppeteer.qgis_tools.ui import check, inspect_widget, select, snapshot_ui, uncheck  # noqa: E402

QApplication = QtWidgets.QApplication
Qt = QtCore.Qt

STYLES = ["windows", "fusion"]


@pytest.fixture(scope="module")
def app() -> Any:
    return QApplication.instance() or QApplication([])


@pytest.fixture(params=STYLES)
def host(app: Any, request: Any) -> Iterator[Any]:
    """部品のスタイルを ``request.param`` にした窓。アクティブでない状態で渡す。"""
    style = QtWidgets.QStyleFactory.create(request.param)
    window = QtWidgets.QWidget()
    window.setObjectName("host")
    window.setLayout(QtWidgets.QVBoxLayout())
    window.resize(400, 400)
    window.style_ = style  # 部品より長く生かす
    window.show()
    for _ in range(3):  # offscreen の Qt は表示した窓を少し遅れてアクティブにする
        QApplication.processEvents()
    QApplication.setActiveWindow(None)
    QApplication.processEvents()
    exception_recorder.clear()
    try:
        yield window
    finally:
        window.close()
        window.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        app.processEvents()
        QApplication.setActiveWindow(None)
        exception_recorder.clear()


def _add(host: Any, widget: Any, name: str = "w") -> Any:
    widget.setObjectName(name)
    widget.setStyle(host.style_)
    host.layout().addWidget(widget)
    QApplication.processEvents()
    return widget


def _sel(name: str = "w") -> dict:
    return {"object_name": name, "root_object_name": "host"}


def _record(signal: Any) -> list[Any]:
    seen: list[Any] = []
    signal.connect(lambda *args: seen.append(args[0] if args else True))
    return seen


def _combo(host: Any) -> Any:
    combo = _add(host, QtWidgets.QComboBox())
    combo.addItems(["a", "b", "c"])
    return combo


def test_a_combo_item_is_chosen_from_its_list(host: Any) -> None:
    combo = _combo(host)
    activated = _record(combo.activated)

    result = select(_sel(), "b")

    assert result["success"] is True
    assert result["value_after"] == "b"
    assert activated == [1]  # setCurrentIndex では出ない
    assert combo.view().isVisible() is False
    assert result["window_restored"] is True
    assert QApplication.activeWindow() is None

    select(_sel(), "b")  # 同じ項目でも選び直す（人と同じく activated が出る）
    assert activated == [1, 1]


def test_the_combo_list_does_not_open_again_after_its_animation(host: Any) -> None:
    """開くアニメーションは約 150ms 続く。閉じた一覧が、そのあとで現れて残らない。"""
    combo = _combo(host)
    # UI_General が off だと、どの効果も効かない（offscreen の既定）
    QApplication.setEffectEnabled(Qt.UIEffect.UI_General, True)
    QApplication.setEffectEnabled(Qt.UIEffect.UI_AnimateCombo, True)
    assert QApplication.isEffectEnabled(Qt.UIEffect.UI_AnimateCombo) is True
    try:
        select(_sel(), 2)
        QtTest.QTest.qWait(400)

        assert combo.currentIndex() == 2
        assert combo.view().isVisible() is False
        assert QApplication.activePopupWidget() is None
        assert QApplication.isEffectEnabled(Qt.UIEffect.UI_AnimateCombo) is True  # 戻した
    finally:
        QApplication.setEffectEnabled(Qt.UIEffect.UI_AnimateCombo, False)
        QApplication.setEffectEnabled(Qt.UIEffect.UI_General, False)


def test_a_disabled_or_hidden_combo_item_is_refused(host: Any) -> None:
    combo = _combo(host)
    combo.model().item(1).setEnabled(False)
    combo.view().setRowHidden(2, True)

    disabled = select(_sel(), "b")
    hidden = select(_sel(), "c")

    assert disabled["error"] == "item_disabled"
    assert hidden["error"] == "item_hidden"
    assert combo.currentIndex() == 0
    assert {"item_disabled", "item_hidden"} <= RETRYABLE_ERRORS


def test_a_check_box_is_clicked_and_an_already_checked_one_is_left(host: Any) -> None:
    box = _add(host, QtWidgets.QCheckBox("x"))
    clicked = _record(box.clicked)

    assert check(_sel())["value_after"] is True
    assert clicked == [True]
    assert check(_sel())["success"] is True  # もう付いている：押さない
    assert clicked == [True]
    assert uncheck(_sel())["value_after"] is False
    assert clicked == [True, False]


def test_a_tristate_check_box_is_clicked_until_it_is_checked(host: Any) -> None:
    """1 回の click で「一部」になる（isChecked は True）。望む状態まで押す。"""
    box = _add(host, QtWidgets.QCheckBox("x"))
    box.setTristate(True)

    result = check(_sel())

    assert result["success"] is True
    assert box.checkState() == Qt.CheckState.Checked
    box.setCheckState(Qt.CheckState.PartiallyChecked)
    state = inspect_widget(_sel())
    assert (state["checked"], state["value"]) == ("partial", "partial")
    assert '"checked": "partial"' in json.dumps(snapshot_ui())
    assert uncheck(_sel())["prior_value"] == "partial"
    assert box.checkState() == Qt.CheckState.Unchecked


def test_a_radio_button_in_an_exclusive_group_cannot_be_unchecked(host: Any) -> None:
    first = _add(host, QtWidgets.QRadioButton("a"), "first")
    _add(host, QtWidgets.QRadioButton("b"), "second")
    clicked = _record(first.clicked)

    assert check(_sel("first"))["success"] is True
    assert clicked == [True]
    result = uncheck(_sel("first"))

    assert result["error"] == "value_not_applied"
    assert first.isChecked() is True


def test_a_tab_is_chosen_by_its_place_on_the_tab_bar(host: Any) -> None:
    tabs = _add(host, QtWidgets.QTabWidget())
    for name in ("one", "two", "three"):
        tabs.addTab(QtWidgets.QWidget(), name)
    clicked = _record(tabs.tabBarClicked)
    tabs.setTabEnabled(2, False)

    result = select(_sel(), "two")

    assert result["success"] is True
    assert tabs.currentIndex() == 1
    assert clicked == [1]
    assert select(_sel(), "three")["error"] == "item_disabled"
    tabs.setTabEnabled(2, True)
    tabs.setTabVisible(2, False)
    assert select(_sel(), "three")["error"] == "item_hidden"
    assert tabs.currentIndex() == 1


def test_a_list_row_is_clicked(host: Any) -> None:
    rows = _add(host, QtWidgets.QListWidget())
    rows.addItems(["a", "b", "c"])
    clicked = _record(rows.itemClicked)

    result = select(_sel(), "b")

    assert result["success"] is True
    assert rows.currentRow() == 1
    assert [item.text() for item in clicked] == ["b"]
    assert rows.item(1).isSelected() is True


def test_a_selected_row_of_a_multi_selection_is_not_clicked_off(host: Any) -> None:
    rows = _add(host, QtWidgets.QListWidget())
    rows.addItems(["a", "b"])
    rows.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.MultiSelection)
    rows.item(1).setSelected(True)
    clicked = _record(rows.itemClicked)

    result = select(_sel(), 1)

    assert result["success"] is True
    assert clicked == []
    assert rows.item(1).isSelected() is True


def test_a_table_row_is_clicked_by_its_text(host: Any) -> None:
    table = _add(host, QtWidgets.QTableWidget(3, 2))
    table.setHorizontalHeaderLabels(["name", "kind"])
    for row, name in enumerate(("alpha", "beta", "gamma")):
        table.setItem(row, 0, QtWidgets.QTableWidgetItem(name))
        table.setItem(row, 1, QtWidgets.QTableWidgetItem("k"))
    table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
    clicked = _record(table.cellClicked)

    result = select(_sel(), {"text": "gamma", "column": "name"})

    assert result["success"] is True
    assert table.currentRow() == 2
    assert clicked == [2]


def _checkable_list(host: Any) -> Any:
    rows = _add(host, QtWidgets.QListWidget())
    for text in ("a", "b"):
        item = QtWidgets.QListWidgetItem(text)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Unchecked)
        rows.addItem(item)
    return rows


def test_a_row_check_is_clicked_at_its_check_box(host: Any) -> None:
    rows = _checkable_list(host)
    changed = _record(rows.itemChanged)
    clicked = _record(rows.clicked)

    result = check(_sel(), cell={"row": 1})

    assert result["success"] is True
    assert result["value_after"] == "checked"
    assert rows.item(1).checkState() == Qt.CheckState.Checked
    assert [item.text() for item in changed] == ["b"]
    assert len(clicked) == 1  # setData では出ない
    assert check(_sel(), cell={"row": 1})["success"] is True  # もう付いている：押さない
    assert len(clicked) == 1
    assert uncheck(_sel(), cell={"row": 1})["value_after"] == "unchecked"


def test_a_tree_child_and_a_table_second_column_check(host: Any) -> None:
    model = QtGui.QStandardItemModel()
    model.setHorizontalHeaderLabels(["name", "x"])
    parent = QtGui.QStandardItem("group")
    child = QtGui.QStandardItem("layer")
    child.setCheckable(True)
    parent.appendRow([child, QtGui.QStandardItem("1")])
    model.appendRow([parent, QtGui.QStandardItem("0")])
    tree = _add(host, QtWidgets.QTreeView(), "tree")
    tree.setModel(model)
    table = _add(host, QtWidgets.QTableView(), "table")
    table_model = QtGui.QStandardItemModel(2, 2)
    for row in range(2):
        table_model.setItem(row, 0, QtGui.QStandardItem(f"r{row}"))
        item = QtGui.QStandardItem("on")
        item.setCheckable(True)
        table_model.setItem(row, 1, item)
    table.setModel(table_model)
    QApplication.processEvents()

    in_tree = check(_sel("tree"), cell={"path": ["group", "layer"]})
    in_table = check(_sel("table"), cell={"row": 1, "column": 1})

    assert in_tree["success"] is True
    assert in_tree["expanded"]  # 畳まれた段は開いてから押す
    assert child.checkState() == Qt.CheckState.Checked
    assert in_table["success"] is True
    assert table_model.item(1, 1).checkState() == Qt.CheckState.Checked
