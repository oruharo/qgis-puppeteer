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
from qgis_puppeteer.qgis_tools.ui_tools import click_widget, select  # noqa: E402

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
