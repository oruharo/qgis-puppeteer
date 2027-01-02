"""``QtWebSockets`` が無いとき、入れるパッケージの名前を言うか（Debian / Ubuntu）。

偽の PyQt を使うので、PyQt の無い環境でも動く。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest
import qgis_puppeteer

QT_PY = Path(qgis_puppeteer.__file__).parent / "_qt.py"


class _AnyName(ModuleType):
    def __getattr__(self, name: str) -> object:
        if name.startswith("__"):
            raise AttributeError(name)
        return type(name, (), {"__module__": self.__name__})


@pytest.mark.parametrize(
    ("binding", "package"),
    [("PyQt5", "python3-pyqt5.qtwebsockets"), ("PyQt6", "python3-pyqt6.qtwebsockets")],
)
def test_the_message_names_the_package_to_install(
    monkeypatch: pytest.MonkeyPatch, binding: str, package: str
) -> None:
    for name in (binding, f"{binding}.QtCore", f"{binding}.QtNetwork", "qgis", "qgis.PyQt"):
        monkeypatch.setitem(sys.modules, name, _AnyName(name))
    core = ModuleType("qgis.PyQt.QtCore")
    core.QObject = type("QObject", (), {"__module__": f"{binding}.QtCore"})  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "qgis.PyQt.QtCore", core)
    monkeypatch.setitem(sys.modules, f"{binding}.QtWebSockets", None)

    spec = importlib.util.spec_from_file_location("_qt_without_websockets", QT_PY)
    assert spec is not None and spec.loader is not None
    with pytest.raises(ModuleNotFoundError) as caught:
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
    assert f"{binding}.QtWebSockets" in str(caught.value)
    assert f"sudo apt install {package} " in str(caught.value)
