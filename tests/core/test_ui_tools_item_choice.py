"""行・項目・日付を選ぶときの、値と部品の合わせ方。

既定の設定の表の 2 列目、無効な項目・タブ・行、QGIS の日付・時刻の欄。``qgis.PyQt`` が
import できる環境（QGIS の Python、``scripts/qt_tests.py``）でだけ走る。無ければ全件 skip。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QtWidgets = pytest.importorskip("qgis.PyQt.QtWidgets")
QtCore = pytest.importorskip("qgis.PyQt.QtCore")

from qgis_puppeteer.qgis_tools.ui_tools import fill, select, set_value  # noqa: E402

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
# 既定の設定（SelectItems）の表（B10）
# ------------------------------------------------------------


def _table(host: Any) -> Any:
    table = QtWidgets.QTableWidget(3, 2)
    table.setHorizontalHeaderLabels(["name", "kind"])
    for row, cells in enumerate((("a", "point"), ("b", "line"), ("c", "polygon"))):
        for column, text in enumerate(cells):
            table.setItem(row, column, QtWidgets.QTableWidgetItem(text))
    return _add(host, table)


@pytest.mark.parametrize("value", [{"text": "line", "column": "kind"}, {"text": "line"}])
def test_a_row_is_selected_by_the_text_of_its_second_column(host: Any, value: dict) -> None:
    table = _table(host)
    clicked: list[tuple[int, int]] = []
    table.cellClicked.connect(lambda row, column: clicked.append((row, column)))

    result = select(_sel(), value)

    assert result["success"] is True, result
    assert clicked == [(1, 1)]
    assert table.item(1, 1).isSelected() is True


def test_selecting_twice_in_a_multi_selection_keeps_the_row_selected(host: Any) -> None:
    table = _table(host)
    table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.MultiSelection)
    for _ in range(2):
        assert select(_sel(), {"text": "line", "column": "kind"})["success"] is True
        assert table.item(1, 1).isSelected() is True


def test_a_hidden_column_is_matched_and_a_visible_cell_is_pressed(host: Any) -> None:
    table = _table(host)
    table.setColumnHidden(1, True)
    assert select(_sel(), {"text": "line", "column": "kind"})["success"] is True
    assert table.item(1, 0).isSelected() is True


# ------------------------------------------------------------
# 無効な項目（B14）
# ------------------------------------------------------------


@pytest.mark.parametrize("operation", [select, set_value])
def test_a_disabled_combo_item_is_refused(host: Any, operation: Any) -> None:
    combo = _add(host, QtWidgets.QComboBox())
    combo.addItems(["a", "b"])
    combo.model().item(1).setEnabled(False)
    for value in ("b", 1):
        assert operation(_sel(), value)["error"] == "item_disabled"
    assert combo.currentIndex() == 0


@pytest.mark.parametrize("operation", [select, set_value])
def test_a_disabled_tab_is_refused(host: Any, operation: Any) -> None:
    tabs = _add(host, QtWidgets.QTabWidget())
    for name in ("one", "two"):
        tabs.addTab(QtWidgets.QWidget(), name)
    tabs.setTabEnabled(1, False)
    for value in ("two", 1):
        assert operation(_sel(), value)["error"] == "item_disabled"
    assert tabs.currentIndex() == 0


@pytest.mark.parametrize("operation", [select, set_value])
@pytest.mark.parametrize("value", [1, "b"])
def test_a_disabled_row_is_refused(host: Any, operation: Any, value: Any) -> None:
    rows = _add(host, QtWidgets.QListWidget())
    rows.addItems(["a", "b"])
    rows.item(1).setFlags(Qt.ItemFlag.NoItemFlags)
    assert operation(_sel(), value)["error"] == "cell_disabled"


def test_a_row_with_only_its_number_column_disabled_can_be_chosen(host: Any) -> None:
    table = _add(host, QtWidgets.QTableWidget(2, 2))
    for row in range(2):
        for column in range(2):
            table.setItem(row, column, QtWidgets.QTableWidgetItem(f"{row}{column}"))
        table.item(row, 0).setFlags(Qt.ItemFlag.NoItemFlags)
    assert set_value(_sel(), 1)["success"] is True
    assert table.currentRow() == 1
    assert table.item(1, 1).isSelected()
    table.item(0, 1).setFlags(Qt.ItemFlag.NoItemFlags)
    assert set_value(_sel(), 0)["error"] == "cell_disabled"


def test_set_value_can_choose_a_hidden_item_and_a_hidden_tab(host: Any) -> None:
    combo = _add(host, QtWidgets.QComboBox(), "combo")
    combo.addItems(["a", "b"])
    combo.view().setRowHidden(1, True)
    assert set_value(_sel("combo"), "b")["success"] is True
    tabs = _add(host, QtWidgets.QTabWidget(), "tabs")
    for name in ("one", "two"):
        tabs.addTab(QtWidgets.QWidget(), name)
    tabs.setTabVisible(1, False)
    assert set_value(_sel("tabs"), "two")["success"] is True


# ------------------------------------------------------------
# QGIS の日付・時刻の欄（B13）
# ------------------------------------------------------------

_MOMENTS = [
    ("QgsDateEdit", "2027-01-02"),
    ("QgsTimeEdit", "10:20:30"),
    ("QgsDateTimeEdit", "2027-01-02T10:20:30"),
]


def _qgis_editor(host: Any, name: str) -> Any:
    gui = pytest.importorskip("qgis.gui")
    edit = _add(host, getattr(gui, name)())
    edit.setDisplayFormat(
        {
            "QgsDateEdit": "yyyy-MM-dd",
            "QgsTimeEdit": "HH:mm:ss",
            "QgsDateTimeEdit": "yyyy-MM-dd HH:mm:ss",
        }[name]
    )
    return edit


@pytest.mark.parametrize("operation", [fill, set_value])
@pytest.mark.parametrize(("name", "value"), _MOMENTS)
def test_a_qgis_date_editor_takes_its_own_form(
    host: Any, operation: Any, name: str, value: str
) -> None:
    edit = _qgis_editor(host, name)
    edit.setAllowNull(True)
    edit.clear()

    result = operation(_sel(), value)

    assert result["success"] is True, result
    assert (result["prior_value"], result["value_after"]) == (None, value)
    assert edit.dateTime().isNull() is False


def test_typing_the_date_a_null_field_shows_when_pressed_is_kept(host: Any) -> None:
    """空の欄は、押すと今日が出る。同じ日を打っても空に戻らない。"""
    edit = _qgis_editor(host, "QgsDateEdit")
    edit.setAllowNull(True)
    edit.clear()
    today = QtCore.QDate.currentDate().toString("yyyy-MM-dd")

    result = fill(_sel(), today)

    assert result["success"] is True, result
    assert edit.date() == QtCore.QDate.currentDate()
