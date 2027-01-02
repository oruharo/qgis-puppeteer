"""伏せ字にならない部品に秘密を出す QGIS の画面を伏せるか。

画面は、QGIS と同じ型の名前・objectName の部品を組んで代える（Qt の型の名前で見るので
同じ判定を通る）。``qgis.PyQt`` が import できる環境（QGIS の Python、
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

from qgis_puppeteer.qgis_tools import ui_tools  # noqa: E402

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


SECRET = "s3cret-token"


def _screen(host: Any, class_name: str, field: Any, field_name: str) -> Any:
    screen = type(class_name, (QtWidgets.QWidget,), {})()
    layout = QtWidgets.QVBoxLayout(screen)
    field.setObjectName(field_name)
    layout.addWidget(field)
    _add(host, screen, "screen")
    return field


def _table() -> Any:
    table = QtWidgets.QTableWidget(1, 2)
    table.setItem(0, 0, QtWidgets.QTableWidgetItem("Authorization"))
    table.setItem(0, 1, QtWidgets.QTableWidgetItem(SECRET))
    return table


@pytest.mark.parametrize(
    ("class_name", "field_name"),
    [
        ("QgsAuthEsriTokenEdit", "mTokenEdit"),
        ("QgsAuthMapTilerHmacSha256Edit", "mTokenEdit"),
        ("QgsAuthConfigUriEdit", "teDataUri"),
    ],
)
def test_a_secret_in_a_plain_text_edit_does_not_come_out(
    host: Any, class_name: str, field_name: str
) -> None:
    edit = _screen(host, class_name, QtWidgets.QPlainTextEdit(SECRET), field_name)
    results = [
        ui_tools.snapshot_ui(include_invisible=True),
        ui_tools._describe_widget(host, 8, True),
        ui_tools.click_widget(_sel(field_name)),
        ui_tools.fill(_sel(field_name), SECRET),
        ui_tools.set_value(_sel(field_name), SECRET),
        ui_tools.select(_sel(field_name), SECRET),
    ]
    assert SECRET not in str(results)
    assert results[3]["success"] is True
    assert edit.toPlainText() == SECRET
    found = ui_tools.check_actionability({"text_contains": SECRET, "root_object_name": "host"})
    assert found["exists"] is False


@pytest.mark.parametrize(
    ("class_name", "field_name"),
    [
        ("QgsAuthApiHeaderEdit", "tblwdgHeaderPairs"),
        ("QgsAuthOAuth2Edit", "tblwdgQueryPairs"),
        ("QgsHttpHeaderWidget", "tblwdgQueryPairs"),
    ],
)
def test_a_secret_in_a_table_does_not_come_out(host: Any, class_name: str, field_name: str) -> None:
    table = _screen(host, class_name, _table(), field_name)
    table.editItem(table.item(0, 1))  # セルの中の編集の欄も秘密
    QApplication.processEvents()
    selector = _sel(field_name)

    rows = ui_tools.read_rows({"selector": selector})
    cell = ui_tools.read_rows({"selector": selector, "cell": {"row": 0, "column": 1}})
    missing = ui_tools.click_widget(selector, cell={"text": SECRET, "column": 0})

    assert (rows["rows"], rows["row_count"], rows["masked"]) == ([[None, None]], 1, True)
    assert (cell["value"], cell["masked"]) == (None, True)
    assert missing["error"] == "row_not_found"
    tree = ui_tools._describe_widget(host, 8, True)
    assert SECRET not in str([rows, cell, missing, tree])


def test_ordinary_fields_are_still_shown(host: Any) -> None:
    _screen(host, "MyPanel", QtWidgets.QPlainTextEdit("hello"), "mTokenEdit")
    assert "hello" in str(ui_tools._describe_widget(host, 8, True))
    table = _add(host, _table(), "rows")
    assert ui_tools.read_rows({"selector": _sel("rows")})["rows"] == [["Authorization", SECRET]]
    assert table.item(0, 1).text() == SECRET


def test_a_shown_password_stays_masked(host: Any) -> None:
    """3.34 のパスワードの欄は、「表示」を押すとふつうの QLineEdit になる。"""
    _screen(host, "QgsAuthBasicEdit", QtWidgets.QLineEdit(SECRET), "lePassword")
    assert SECRET not in str(ui_tools._describe_widget(host, 8, True))


def test_the_real_esri_token_screen_is_masked(host: Any) -> None:
    """本物の認証の画面（QGIS のソースで見た名前が合っているか）。"""
    core = pytest.importorskip("qgis.core")
    manager = core.QgsApplication.authManager()
    method = manager.authMethod("EsriToken") if manager is not None else None
    if method is None:
        pytest.skip("the ESRI token method is not loaded")
    screen = method.editWidget(host)
    _add(host, screen, "screen")
    edit = screen.findChild(QtWidgets.QPlainTextEdit, "mTokenEdit")
    assert edit is not None
    edit.setPlainText(SECRET)
    assert SECRET not in str(ui_tools._describe_widget(host, 8, True))
