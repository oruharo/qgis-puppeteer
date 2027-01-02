"""``qgis_press_key`` の送り先が、フォーカスを受けない部品や ``QAction`` のとき。

本体に送ったキーは Qt が捨てるので、そのまま送ると、届かないのに成功に見える。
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

from qgis_puppeteer.qgis_tools.canvas_tools import press_key  # noqa: E402
from qgis_puppeteer.qgis_tools.ui import snapshot_ui  # noqa: E402

QApplication = QtWidgets.QApplication


@pytest.fixture
def host() -> Iterator[Any]:
    app = QApplication.instance() or QApplication([])
    window = QtWidgets.QWidget()
    window.setObjectName("host")
    window.setLayout(QtWidgets.QVBoxLayout())
    window.show()
    app.processEvents()
    try:
        yield window
    finally:
        window.close()
        window.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        app.processEvents()


def _compound(host: Any, fields: int) -> Any:
    """``QgsFileWidget`` のように、中の欄だけがフォーカスを受ける部品。"""
    box = QtWidgets.QWidget(host)
    box.setObjectName("box")
    box.setLayout(QtWidgets.QHBoxLayout())
    for _ in range(fields):
        box.layout().addWidget(QtWidgets.QLineEdit(box))
    box.layout().addWidget(QtWidgets.QToolButton(box))
    host.layout().addWidget(box)
    QApplication.processEvents()
    return box


def _press(text: str, name: str = "box") -> dict:
    return press_key({"text": text, "target": {"object_name": name, "root_object_name": "host"}})


def test_keys_go_to_the_only_field_inside(host: Any) -> None:
    box = _compound(host, 1)
    assert _press("abc")["success"] is True
    assert box.findChild(QtWidgets.QLineEdit).text() == "abc"


def test_a_spin_box_inside_counts_once(host: Any) -> None:
    box = _compound(host, 0)
    spin = QtWidgets.QSpinBox(box)
    box.layout().addWidget(spin)
    QApplication.processEvents()
    assert _press("7")["success"] is True
    assert "7" in spin.text()


def test_keys_for_a_window_with_several_fields(host: Any) -> None:
    """窓を指した Escape や Return は窓のもの。文字は、どの欄か分からないので断る。"""
    _compound(host, 2)
    dialog = QtWidgets.QDialog(host)
    dialog.setObjectName("dialog")
    dialog.setLayout(QtWidgets.QVBoxLayout())
    for _ in range(2):
        dialog.layout().addWidget(QtWidgets.QLineEdit(dialog))
    dialog.show()
    QApplication.processEvents()
    for field in dialog.findChildren(QtWidgets.QLineEdit):
        field.clearFocus()
    target = {"object_name": "dialog", "scope": "any"}
    assert press_key({"text": "abc", "target": target})["error"] == "no_focus_widget"
    assert dialog.isVisible()
    assert press_key({"key": "Escape", "target": target})["success"] is True
    assert not dialog.isVisible()


def test_a_password_stays_hidden_after_the_space_key_shows_it(host: Any) -> None:
    """その窓をまだ操作も snapshot もしていないときでも、表示する前に覚える。"""
    field = QtWidgets.QLineEdit("s3cret", host)
    field.setObjectName("password")
    field.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
    show = QtWidgets.QCheckBox("show", host)
    show.toggled.connect(lambda _on: field.setEchoMode(QtWidgets.QLineEdit.EchoMode.Normal))
    for widget in (field, show):
        host.layout().addWidget(widget)
    QApplication.setActiveWindow(host)
    show.setFocus()
    QApplication.processEvents()
    assert press_key({"key": "Space", "target": "focus"})["success"] is True
    assert show.isChecked()
    assert "s3cret" not in str(snapshot_ui())


def test_several_fields_are_refused(host: Any) -> None:
    box = _compound(host, 2)
    result = _press("abc")
    assert result["error"] == "no_focus_widget"
    assert len(result["details"]["candidates"]) == 2
    assert [f.text() for f in box.findChildren(QtWidgets.QLineEdit)] == ["", ""]


@pytest.mark.parametrize("focused", [True, False])
def test_an_action_is_refused(host: Any, focused: bool) -> None:
    action = QtWidgets.QAction("保存", host)
    action.setObjectName("save")
    if focused:
        _compound(host, 1).findChild(QtWidgets.QLineEdit).setFocus()
    assert _press("a", "save")["error"] == "unsupported_widget_type"
