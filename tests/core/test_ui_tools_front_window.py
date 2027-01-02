"""別の窓が前に出ただけで、見えている部品を「隠れた」「0 個」と言わないか。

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

from qgis_puppeteer import waiting  # noqa: E402
from qgis_puppeteer.qgis_tools.ui_tools import check_actionability  # noqa: E402

QApplication = QtWidgets.QApplication


@pytest.fixture
def windows() -> Iterator[tuple[Any, Any]]:
    """``spinner`` のある窓と、その前に出たモーダルの窓。"""
    app = QApplication.instance() or QApplication([])
    back = QtWidgets.QWidget()
    back.setObjectName("back")
    spinner = QtWidgets.QLabel("busy", back)
    spinner.setObjectName("front_window_spinner")
    back.show()
    front = QtWidgets.QDialog()
    front.setObjectName("front")
    front.setModal(True)
    front.show()
    app.processEvents()
    try:
        yield spinner, front
    finally:
        for window in (front, back):
            window.close()
            window.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        app.processEvents()


def _hidden(selector: dict) -> bool:
    return waiting.evaluate_check("hidden", check_actionability(selector))


def _count(selector: dict) -> int:
    return waiting.count_from_check(check_actionability(waiting.count_selector(selector)))


SPINNER = {"object_name": "front_window_spinner"}


def test_a_modal_in_front_does_not_hide_what_is_behind(windows: tuple[Any, Any]) -> None:
    spinner, _front = windows
    check = check_actionability(SPINNER)
    assert waiting.evaluate_check("hidden", check) is False
    assert [w["object_name"] for w in check["diagnostics"]["elsewhere"]] == ["back"]
    assert _count(SPINNER) == 1

    spinner.hide()
    assert _hidden(SPINNER) is True
    assert _count(SPINNER) == 0


def test_a_written_scope_looks_only_there(windows: tuple[Any, Any]) -> None:
    for where in ({"scope": "modal"}, {"root_object_name": "front"}):
        assert _hidden({**SPINNER, **where}) is True
        assert _count({**SPINNER, **where}) == 0
