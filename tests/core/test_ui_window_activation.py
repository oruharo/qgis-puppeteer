"""人の道の前に窓を Qt の中でアクティブにし、操作のあとで戻す（ADR-0007 D2.6・D8）。

テスト中の QGIS は前に出ていないことが多く、窓がアクティブでないと、フォーカスを
移しても FocusIn / FocusOut が送られない（表のセルのエディタが確定しない）。人は窓を
押してから操作するので、その状態に合わせる。フォーカスを残さない操作は、人が QGIS で
打っている最中でも人の打鍵の行き先と人の確定を崩さないよう、元の窓とフォーカスへ戻す。

窓がアクティブでない状態から始める（fixture が窓をアクティブにしていると、アクティブに
する処理を消してもテストが通ってしまう、D9）。``qgis.PyQt`` が import できる環境
（QGIS の Python、``scripts/qt_tests.py``）でだけ走る。無ければ全件 skip。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QtWidgets = pytest.importorskip("qgis.PyQt.QtWidgets")
QtCore = pytest.importorskip("qgis.PyQt.QtCore")
QtGui = pytest.importorskip("qgis.PyQt.QtGui")

from qgis_puppeteer.qgis_tools import exception_recorder, queued  # noqa: E402
from qgis_puppeteer.qgis_tools.ui import click_widget  # noqa: E402
from qgis_puppeteer.qgis_tools.ui.window import acting_as_a_person  # noqa: E402

QApplication = QtWidgets.QApplication
Qt = QtCore.Qt


@pytest.fixture(scope="module")
def app() -> Any:
    return QApplication.instance() or QApplication([])


def _window(name: str) -> Any:
    window = QtWidgets.QWidget()
    window.setObjectName(name)
    window.setLayout(QtWidgets.QVBoxLayout())
    window.resize(300, 200)
    window.show()
    return window


@pytest.fixture
def windows(app: Any) -> Iterator[dict[str, Any]]:
    """AI が操作する窓 "host" と、人が打っている窓 "human"。どちらもアクティブでない。"""
    host = _window("host")
    human = _window("human")
    # offscreen の Qt は、表示した窓を少し遅れてアクティブにする。それを済ませてから外す
    for _ in range(3):
        QApplication.processEvents()
    QApplication.setActiveWindow(None)
    QApplication.processEvents()
    assert QApplication.activeWindow() is None
    exception_recorder.clear()
    try:
        yield {"host": host, "human": human, "app": app}
    finally:
        for window in (host, human):
            window.close()
            window.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        app.processEvents()
        QApplication.setActiveWindow(None)
        exception_recorder.clear()


def _add(window: Any, widget: Any, name: str) -> Any:
    widget.setObjectName(name)
    window.layout().addWidget(widget)
    QApplication.processEvents()
    return widget


def _typing(window: Any, name: str = "typing") -> tuple[Any, list[str]]:
    """人が打ちかけている欄。``editingFinished`` を数える。"""
    field = _add(window, QtWidgets.QLineEdit(), name)
    QApplication.setActiveWindow(window)
    field.setFocus(Qt.FocusReason.MouseFocusReason)
    QApplication.processEvents()
    field.insert("abc")
    finished: list[str] = []
    field.editingFinished.connect(lambda: finished.append(field.text()))
    return field, finished


def _type_key(window: Any, text: str) -> None:
    """人の打鍵：OS と同じく窓へ送り、Qt がその窓のフォーカスのある部品へ回す。"""
    target = window.focusWidget() or window
    for char in text:
        for kind in (QtCore.QEvent.Type.KeyPress, QtCore.QEvent.Type.KeyRelease):
            QApplication.sendEvent(
                target, QtGui.QKeyEvent(kind, 0, Qt.KeyboardModifier.NoModifier, char)
            )


def test_a_click_commits_the_cell_editor_even_when_the_window_was_not_active(
    windows: dict[str, Any],
) -> None:
    """窓がアクティブでないと、押す前にフォーカスを移しても表のセルが確定しなかった。"""
    host = windows["host"]
    table = _add(host, QtWidgets.QTableWidget(1, 1), "table")
    table.setItem(0, 0, QtWidgets.QTableWidgetItem("row0"))
    QApplication.setActiveWindow(host)
    table.editItem(table.item(0, 0))
    QApplication.processEvents()
    editor = QApplication.focusWidget()
    assert isinstance(editor, QtWidgets.QLineEdit), editor
    editor.setText("edited")
    QApplication.setActiveWindow(windows["human"])  # 人が別の窓へ移った
    QApplication.processEvents()
    seen: list[str] = []
    button = _add(host, QtWidgets.QPushButton("保存"), "save")
    button.clicked.connect(lambda: seen.append(table.item(0, 0).text()))

    result = click_widget({"object_name": "save", "root_object_name": "host"})

    assert result["success"] is True
    assert seen == ["edited"]
    assert QApplication.activeWindow() is host  # click は戻さない（D8）
    assert result["active_window"]["object_name"] == "host"


def test_an_operation_in_another_window_gives_the_window_and_focus_back(
    windows: dict[str, Any],
) -> None:
    host, human = windows["host"], windows["human"]
    field, finished = _typing(human)
    target = _add(host, QtWidgets.QLineEdit(), "target")

    with acting_as_a_person(target, restore=True) as info:
        assert QApplication.activeWindow() is host
        target.setFocus(Qt.FocusReason.MouseFocusReason)
    QApplication.processEvents()

    assert info["restored"] is True
    assert info["window"]["object_name"] == "host"
    assert QApplication.activeWindow() is human
    assert QApplication.focusWidget() is field
    assert field.selectedText() == ""  # 戻すときに全体を選ばない（OtherFocusReason）
    _type_key(human, "d")
    assert field.text() == "abcd"  # 人の打鍵はそのまま人の欄へ
    assert finished == ["abc"]  # 人の打ちかけの欄は、AI の欄にフォーカスが移ったときに確定する


def test_an_operation_in_the_same_window_gives_the_focus_back(windows: dict[str, Any]) -> None:
    human = windows["human"]
    field, _finished = _typing(human)
    target = _add(human, QtWidgets.QLineEdit(), "target")

    with acting_as_a_person(target, restore=True):
        target.setFocus(Qt.FocusReason.MouseFocusReason)
        target.clearFocus()  # fill は欄を離れて終わる
    QApplication.processEvents()

    _type_key(human, "d")
    assert field.text() == "abcd"
    assert target.text() == ""


def test_nothing_was_active_before_so_nothing_is_active_after(windows: dict[str, Any]) -> None:
    """QGIS が前に出ていないテストでは、アクティブな窓を「無し」に戻す。"""
    target = _add(windows["host"], QtWidgets.QLineEdit(), "target")
    assert QApplication.activeWindow() is None

    with acting_as_a_person(target, restore=True) as info:
        assert QApplication.activeWindow() is windows["host"]
        target.setFocus(Qt.FocusReason.MouseFocusReason)
    QApplication.processEvents()

    assert info["restored"] is True
    assert QApplication.activeWindow() is None


def test_a_modal_that_opened_during_the_operation_keeps_the_activation(
    windows: dict[str, Any],
) -> None:
    """モーダルの裏の窓をアクティブにすると、モーダルの打ちかけの欄が確定してしまう。"""
    host, human = windows["host"], windows["human"]
    _typing(human)
    target = _add(host, QtWidgets.QPushButton("go"), "target")
    dialog = QtWidgets.QDialog(host)
    dialog.setModal(True)
    try:
        with acting_as_a_person(target, restore=True) as info:
            dialog.show()
            QApplication.processEvents()
        assert info["restored"] is False
        assert QApplication.activeWindow() is not human
    finally:
        dialog.close()
        dialog.deleteLater()


def test_a_focus_widget_that_went_away_is_not_given_focus(windows: dict[str, Any]) -> None:
    host, human = windows["host"], windows["human"]
    field, _finished = _typing(human)
    target = _add(host, QtWidgets.QLineEdit(), "target")

    with acting_as_a_person(target, restore=True) as info:
        target.setFocus(Qt.FocusReason.MouseFocusReason)
        field.hide()
    QApplication.processEvents()

    assert info["restored"] is True  # 窓は戻す
    assert QApplication.activeWindow() is human
    assert QApplication.focusWidget() is not field


def test_restore_false_leaves_the_operated_window_active(windows: dict[str, Any]) -> None:
    """click / press など、フォーカスを残すのが目的の操作は戻さない。"""
    host, human = windows["host"], windows["human"]
    _typing(human)
    target = _add(host, QtWidgets.QLineEdit(), "target")

    with acting_as_a_person(target, restore=False) as info:
        target.setFocus(Qt.FocusReason.MouseFocusReason)

    assert "restored" not in info
    assert QApplication.activeWindow() is host
    assert QApplication.focusWidget() is target


def test_a_queued_operation_waits_while_the_activation_is_settled(
    windows: dict[str, Any],
) -> None:
    """戻す前に OS の知らせを届けるとき、積んだ click などを操作の途中で動かさない。"""
    host, human = windows["host"], windows["human"]
    _typing(human)
    target = _add(host, QtWidgets.QLineEdit(), "target")
    ran: list[bool] = []

    with acting_as_a_person(target, restore=True):
        target.setFocus(Qt.FocusReason.MouseFocusReason)
        queued.run_later(lambda: ran.append(True), what="test")

    # 届けた（offscreen の Qt は、QGIS が前に出ているときと同じく OS の知らせを後から送る）
    assert QtGui.QGuiApplication.focusWindow() is host.windowHandle()
    assert ran == []
    QApplication.processEvents()
    assert ran == [True]
    assert QApplication.activeWindow() is human
