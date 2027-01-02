"""プラグインを外すと、状態を持つ道具が全部片付く（ADR-0009 D10）。本物の Qt。

``qgis.core`` が無ければ skip（``scripts/qt_tests.py`` で流す）。どのモジュールが状態を持つかは
``tests/plugin/test_stateful_tools.py`` が見張る。
"""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("qgis.core")

from tests.core._qgis_child import run_in_qgis  # noqa: E402

pytestmark = pytest.mark.integration

_BODY = """
import sys, time
from unittest.mock import MagicMock
from qgis.core import Qgis, QgsMessageLog
from qgis.PyQt.QtCore import QObject, QTimer, pyqtSignal
from qgis.PyQt.QtWidgets import QDialog, QLineEdit
from qgis_puppeteer.qgis_plugin.plugin import QgisPuppeteerPlugin
from qgis_puppeteer.qgis_tools import (
    dialog_handler_tools, exception_recorder, message_recorder, screenshot_tools, signal_spy,
)
from qgis_puppeteer.qgis_tools.canvas_tools import press_key

def modifiers():
    flags = _app.keyboardModifiers()
    return int(getattr(flags, "value", flags))

def use_everything():
    message_recorder.install()
    exception_recorder.install_excepthook()
    spy_id = signal_spy.start_spy(
        widget_resolver=lambda _selector: (edit, None),
        selector={"object_name": "edit"}, signal_name="textChanged")["spy_id"]
    dialog_handler_tools.register_dialog_handler(
        {"name": "n", "predicate": {"title": "never"}, "action": "accept"})
    R.setdefault("keys", []).append(press_key({
        "key": "Left", "action": "press", "modifiers": ["ctrl"],
        "target": {"object_name": "edit"}}))
    return signal_spy.get_registry().get(spy_id)

def state(spy):
    before = spy.count, len(message_recorder.get_recent())
    edit.setText(edit.text() + "x")
    QgsMessageLog.logMessage("hello", "Tag", Qgis.MessageLevel.Info)
    return {
        "spied": spy.count - before[0],
        "logged": len(message_recorder.get_recent()) - before[1],
        "hooked": sys.excepthook is not hook,
        "handlers": len(dialog_handler_tools.list_dialog_handlers({})["handlers"]),
        "modifiers": modifiers(),
    }

class Canvas(QObject):
    renderStarting = pyqtSignal()
    def isDrawing(self):
        return True

edit = QLineEdit()
edit.setObjectName("edit")
edit.show()
_app.processEvents()
hook = sys.excepthook
R = {"start": modifiers()}
plugin = QgisPuppeteerPlugin(MagicMock())
spy = use_everything()
R["used"] = state(spy)
plugin.unload()
R["unloaded"] = state(spy)
plugin.unload()  # 2 度呼ばれても落ちない
R["again"] = state(use_everything())
plugin.unload()

QTimer.singleShot(100, plugin.unload)
t0 = time.monotonic()
R["drawn"] = screenshot_tools._wait_until_drawn(Canvas(), 20)
R["waited"] = time.monotonic() - t0
RESULT = R
"""


@pytest.fixture(scope="module")
def seen() -> dict[str, Any]:
    return run_in_qgis(_BODY)


def test_while_in_use(seen: dict[str, Any]) -> None:
    assert seen["keys"][0]["success"], seen["keys"]
    used = dict(seen["used"])
    assert used.pop("modifiers") != seen["start"], seen["keys"]
    assert used == {"spied": 1, "logged": 1, "hooked": True, "handlers": 1}


def test_nothing_is_left_after_unload(seen: dict[str, Any]) -> None:
    assert seen["unloaded"] == {
        "spied": 0,
        "logged": 0,
        "hooked": False,
        "handlers": 0,
        "modifiers": seen["start"],
    }


def test_the_tools_work_again_after_a_reload(seen: dict[str, Any]) -> None:
    again = seen["again"]
    assert (again["spied"], again["logged"], again["handlers"]) == (1, 1, 1)


def test_a_screenshot_that_waits_for_the_map_stops(seen: dict[str, Any]) -> None:
    assert seen["drawn"] is False
    assert seen["waited"] < 10
