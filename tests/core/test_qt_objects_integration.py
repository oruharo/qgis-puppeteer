"""``qt_objects`` を本物の Qt で確かめる。``scripts/qt_tests.py`` でだけ走る。

番地の使い回しは狙って起こせない（起きたときの直しは ``test_qt_objects.py``）。ここでは、
正しい wrapper を古いものと取り違えないことを確かめる。
"""

from __future__ import annotations

import os
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QtWidgets = pytest.importorskip("qgis.PyQt.QtWidgets")
QtCore = pytest.importorskip("qgis.PyQt.QtCore")

from qgis.PyQt import sip  # noqa: E402
from qgis_puppeteer.qgis_tools.qt_objects import children, real  # noqa: E402


@pytest.fixture(scope="module")
def app() -> Any:
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app: Any) -> Any:
    return QtWidgets.QMainWindow()


def test_good_wrappers_are_kept(window: Any) -> None:
    class Mixin:
        pass

    class Mine(Mixin, QtWidgets.QDialog):
        pass

    class Plain(Mine):
        pass

    plain: Any = Plain  # Mixin が先なので、型の上では引数を取らないことになる
    made = [plain(window), QtWidgets.QCalendarWidget(window), QtWidgets.QFontDialog(window)]
    made += [QtWidgets.QTableWidget(2, 2, window), QtWidgets.QTextEdit(window)]
    made.append(window.menuBar().addMenu("m"))
    for widget in made:
        assert real(widget) is widget
    everything = window.findChildren(QtCore.QObject)
    assert len(everything) > 50  # 中の部品（C++ が作ったもの）も入っている
    for child in everything:
        assert real(child) is child
        assert not sip.isdeleted(child)


def test_children_finds_what_find_children_finds(window: Any) -> None:
    for name in ("a", "b", "a"):
        QtWidgets.QPushButton(window).setObjectName(name)
    QtWidgets.QLabel(window).setObjectName("a")
    QtWidgets.QPushButton(window)  # 名前なし
    for kind in (QtWidgets.QAbstractButton, QtWidgets.QWidget, QtWidgets.QLabel):
        for name in ("", "a", "b"):
            expected = window.findChildren(kind, name) if name else window.findChildren(kind)
            assert children(window, kind, name) == expected
    assert len(children(window, QtWidgets.QAbstractButton, "a")) == 2


def test_a_base_class_wrapper_becomes_the_real_class(window: Any) -> None:
    calendar = QtWidgets.QCalendarWidget(window)
    button = calendar.findChildren(QtWidgets.QToolButton)[0]  # Qt が作った部品
    base: Any = sip.cast(button, QtWidgets.QWidget)  # 前の QWidget の wrapper が残っていた形
    found = real(base)
    assert type(found) is QtWidgets.QToolButton
    assert real(base) is found
    found.setText("hello")
    assert button.text() == "hello"
    assert base.isEnabled()  # 元の wrapper も使える
