"""キーを送ったあとの修飾キーの状態と、キャンバスへのショートカット（本物の Qt）。

``qgis.core`` が無ければ全件 skip（``scripts/qt_tests.py`` で流す）。送る順などは
``test_canvas_keys_and_modals.py`` が Qt の代役で確かめる。
"""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("qgis.core")

from tests.core._qgis_child import run_in_qgis  # noqa: E402

pytestmark = pytest.mark.integration

_BODY = """
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtCore import QTimer
from qgis.PyQt.QtGui import QKeySequence
from qgis.PyQt.QtWidgets import QDialog, QLineEdit, QVBoxLayout, QWidget
try:
    from qgis.PyQt.QtGui import QShortcut
except ImportError:  # PyQt5
    from qgis.PyQt.QtWidgets import QShortcut
from qgis_puppeteer.qgis_tools.canvas_tools import press_key

def state():
    flags = _app.keyboardModifiers()
    return int(getattr(flags, "value", flags))

host = QWidget()
host.setObjectName("host")
lay = QVBoxLayout(host)
canvas = QgsMapCanvas(host)
lay.addWidget(canvas)
edit = QLineEdit(host)
edit.setObjectName("edit")
lay.addWidget(edit)
host.resize(300, 300)
host.show()
other = QWidget()
other.setObjectName("other")
other.show()
_app.processEvents()

class Iface:
    def mapCanvas(self):
        return canvas
iface = Iface()

R = {"start": state()}
fired = []
shortcut = QShortcut(QKeySequence("Ctrl+Z"), host)
shortcut.activated.connect(lambda: fired.append(state()))
_app.setActiveWindow(other)
R["shortcut"] = press_key({"key": "z", "modifiers": ["ctrl"]}, iface)
R["fired"] = list(fired)
R["after_shortcut"] = state()

press_key({"text": "aB", "target": {"object_name": "edit"}})
R["typed"] = edit.text()
R["after_capital"] = state()

held = {"key": "x", "modifiers": ["ctrl"]}
press_key({**held, "action": "press"}, iface)
R["held"] = state()
press_key({**held, "action": "release"}, iface)
R["after_release"] = state()

# キーが exec() の窓を開く。その間は、押したままに見えない
during = []
def ask():
    dialog = QDialog(host)
    def look():
        during.append(state())
        dialog.reject()
    QTimer.singleShot(50, look)
    dialog.exec()
opener = QShortcut(QKeySequence("Ctrl+K"), host)
opener.activated.connect(ask)
press_key({"key": "k", "modifiers": ["ctrl"]}, iface)
R["during_exec"] = during
R["after_exec"] = state()
RESULT = R
"""


@pytest.fixture(scope="module")
def r() -> dict[str, Any]:
    return run_in_qgis(_BODY, gui=True)


_CTRL = 0x04000000


def test_modifiers_do_not_stay_after_a_key(r: dict[str, Any]) -> None:
    assert r["start"] == 0
    assert r["after_shortcut"] == 0
    assert r["typed"] == "aB"
    assert r["after_capital"] == 0


def test_a_held_key_keeps_its_modifiers(r: dict[str, Any]) -> None:
    assert r["held"] == _CTRL
    assert r["after_release"] == 0


def test_a_dialog_opened_by_the_key_does_not_see_them(r: dict[str, Any]) -> None:
    assert r["during_exec"] == [0]
    assert r["after_exec"] == 0


def test_a_shortcut_fires_though_another_window_was_active(r: dict[str, Any]) -> None:
    assert r["shortcut"]["success"] is True
    assert "warning" not in r["shortcut"]
    assert r["fired"] == [_CTRL]
    assert r["shortcut"]["active_window"]["object_name"] == "host"
