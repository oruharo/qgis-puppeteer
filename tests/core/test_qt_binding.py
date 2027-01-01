"""``_qt`` が、動いている QGIS に合う PyQt を選ぶか。"""

from __future__ import annotations

import sys
from types import ModuleType

import pytest

_qt = pytest.importorskip("qgis_puppeteer._qt")


def _fake_qgis(monkeypatch: pytest.MonkeyPatch, binding: str | None) -> None:
    """``qgis.PyQt`` を、``binding`` の QObject を出すものに替える（None なら QGIS なし）。"""
    if binding is None:
        for name in ("qgis", "qgis.PyQt", "qgis.PyQt.QtCore"):
            monkeypatch.setitem(sys.modules, name, None)
        return
    core = ModuleType("qgis.PyQt.QtCore")
    core.QObject = type("QObject", (), {"__module__": f"{binding}.QtCore"})  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "qgis", ModuleType("qgis"))
    monkeypatch.setitem(sys.modules, "qgis.PyQt", ModuleType("qgis.PyQt"))
    monkeypatch.setitem(sys.modules, "qgis.PyQt.QtCore", core)


def _installed(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    monkeypatch.setattr(_qt, "find_spec", lambda name: object() if name in names else None)


@pytest.mark.parametrize("binding", ["PyQt5", "PyQt6"])
def test_the_binding_of_the_running_qgis_wins(
    monkeypatch: pytest.MonkeyPatch, binding: str
) -> None:
    # OSGeo4W に QGIS 3 と 4 を両方入れると、PyQt5 も PyQt6 もある
    _installed(monkeypatch, "PyQt5", "PyQt6")
    _fake_qgis(monkeypatch, binding)
    assert _qt._find_binding() == binding


@pytest.mark.parametrize("binding", ["PyQt5", "PyQt6"])
def test_without_qgis_the_installed_binding_is_used(
    monkeypatch: pytest.MonkeyPatch, binding: str
) -> None:
    _installed(monkeypatch, binding)
    _fake_qgis(monkeypatch, None)
    assert _qt._find_binding() == binding


def test_neither_binding_is_a_missing_module(monkeypatch: pytest.MonkeyPatch) -> None:
    _installed(monkeypatch)
    _fake_qgis(monkeypatch, None)
    with pytest.raises(ModuleNotFoundError, match="Neither PyQt5 nor PyQt6"):
        _qt._find_binding()


def test_the_classes_come_from_the_chosen_binding() -> None:
    for name in ("QTimer", "QHostAddress", "QWebSocket"):
        assert getattr(_qt, name).__module__.startswith(f"{_qt.QT_BINDING}.")
