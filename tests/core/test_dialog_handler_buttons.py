"""dialog handler：ボタン入れ（QDialogButtonBox）の無い窓と、開き直される窓（本物の Qt）。

``qgis.PyQt`` が import できる環境（``scripts/qt_tests.py``）でだけ走る。答えられずに
``exec()`` で止まらないよう、数秒で閉じる安全装置を付けている（閉じたらテストは落ちる）。
"""

from __future__ import annotations

import gc
import os
import weakref
from collections.abc import Iterator
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QtWidgets = pytest.importorskip("qgis.PyQt.QtWidgets")
QtCore = pytest.importorskip("qgis.PyQt.QtCore")

from qgis_puppeteer.qgis_tools import dialog_handler_tools, exception_recorder  # noqa: E402

QDialog = QtWidgets.QDialog


@pytest.fixture
def rescued() -> Iterator[list[str]]:
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    exception_recorder.clear()
    dialog_handler_tools.get_registry().clear()
    names: list[str] = []

    def rescue() -> None:
        modal = app.activeModalWidget()
        if modal is not None:
            names.append(type(modal).__name__)
            modal.close()

    # 本番と同じ間隔。答えてから開き直すまでの間に、見回りは入らない
    ticker, safety = QtCore.QTimer(), QtCore.QTimer()
    ticker.timeout.connect(dialog_handler_tools.tick)
    safety.timeout.connect(rescue)
    ticker.start(250)
    safety.start(3000)
    yield names
    ticker.stop()
    safety.stop()
    dialog_handler_tools.get_registry().clear()
    exception_recorder.clear()


def _answer(button: str, **predicate: Any) -> None:
    dialog_handler_tools.register_dialog_handler(
        {"name": "h", "predicate": predicate, "action": "button", "button": button}
    )


def test_the_same_dialog_object_is_answered_each_time(rescued: list[str]) -> None:
    dialog = QDialog()
    dialog_handler_tools.register_dialog_handler(
        {"name": "h", "predicate": {}, "action": "accept", "once": False}
    )
    results = [dialog.exec() for _ in range(3)]
    assert rescued == []
    assert [int(r) for r in results] == [1, 1, 1]


def test_the_buttons_of_a_wizard(rescued: list[str]) -> None:
    wizard = QtWidgets.QWizard()
    wizard.setWizardStyle(QtWidgets.QWizard.WizardStyle.ClassicStyle)
    wizard.addPage(QtWidgets.QWizardPage())
    wizard.setButtonText(QtWidgets.QWizard.WizardButton.FinishButton, "Done")
    _answer("Done")
    assert int(wizard.exec()) == 1
    assert rescued == []


def test_the_button_of_a_progress_dialog(rescued: list[str]) -> None:
    progress = QtWidgets.QProgressDialog("Working", "Stop it", 0, 10)
    progress.setWindowModality(QtCore.Qt.WindowModality.ApplicationModal)
    _answer("Stop it")
    progress.exec()
    assert progress.wasCanceled()
    assert rescued == []


def test_plain_buttons_and_the_same_text_twice(rescued: list[str]) -> None:
    dialog = QDialog()
    layout = QtWidgets.QVBoxLayout(dialog)
    for text in ("Go", "Twice", "Twice"):
        button = QtWidgets.QPushButton(text)
        button.clicked.connect(dialog.accept)
        layout.addWidget(button)
    _answer("Go")
    assert int(dialog.exec()) == 1

    _answer("Twice")
    QtCore.QTimer.singleShot(600, dialog.reject)
    assert int(dialog.exec()) == 0
    messages = [r["message"] for r in exception_recorder.get_recent()]
    assert len(messages) == 1
    assert "dialog_button_ambiguous" in messages[0]
    assert rescued == []


def test_an_answered_dialog_is_let_go_at_once(rescued: list[str]) -> None:
    """積んだ答えが循環参照になると、窓は GC まで残り、消えるときに見張りが例外を出す。"""
    gc.collect()
    gc.disable()
    try:
        dialog = QDialog()
        gone = weakref.ref(dialog)
        dialog_handler_tools.register_dialog_handler(
            {"name": "h", "predicate": {}, "action": "accept"}
        )
        assert int(dialog.exec()) == 1
        QtWidgets.QApplication.processEvents()
        del dialog
        assert gone() is None
    finally:
        gc.enable()
    assert rescued == []
