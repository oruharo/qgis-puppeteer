"""``test.wait_for_signal`` を ``QEventLoop`` の代役で見る（本物の Qt では確かめていない）。"""

from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest import mock

import pytest

from tests.core._fake_qgis import FakeSignal
from tests.plugin.test_handlers import _install_fake_tools


@pytest.mark.parametrize("gone", [True, False])
def test_a_signal_of_a_deleted_widget_ends_the_wait(gone: bool) -> None:
    widget = SimpleNamespace(destroyed=FakeSignal())
    quits: list[bool] = []
    started = [False]

    class Loop:
        def quit(self) -> None:
            quits.append(True)

        def exec(self) -> None:
            started[0] = True
            widget.destroyed.emit("arg")

    def is_secret(_: Any) -> bool:
        if gone and started[0]:
            raise RuntimeError("wrapped C/C++ object has been deleted")
        return False

    core = ModuleType("qgis.PyQt.QtCore")
    core.QEventLoop = Loop  # type: ignore[attr-defined]
    core.QTimer = SimpleNamespace(singleShot=lambda *_: None)  # type: ignore[attr-defined]
    with mock.patch.dict(sys.modules):
        from qgis_puppeteer.qgis_tools import signal_spy

        fakes = _install_fake_tools()
        sys.modules["qgis_puppeteer.qgis_tools"].signal_spy = signal_spy  # type: ignore[attr-defined]
        sys.modules["qgis_puppeteer.qgis_tools.signal_spy"] = signal_spy
        sys.modules["qgis"] = ModuleType("qgis")
        sys.modules["qgis.PyQt"] = ModuleType("qgis.PyQt")
        sys.modules["qgis.PyQt.QtCore"] = core
        fakes["ui"].find_widget = lambda _: (widget, None)
        fakes["ui"].is_secret_widget = is_secret
        from qgis_puppeteer.qgis_plugin.handlers import build_test_handlers

        handlers = build_test_handlers(object())
        result = handlers["test.wait_for_signal"]({"selector": {}, "signal": "destroyed"})
    assert quits == [True]
    assert result["fired"] is True
    assert result["timed_out"] is False
    assert result.get("masked", False) is gone
    assert ("arg" in str(result["args"])) is not gone
