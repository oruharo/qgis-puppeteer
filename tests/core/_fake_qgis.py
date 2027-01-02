"""QGIS の無い環境で ``qgis_puppeteer.qgis_tools`` を読み込むための代役。

本物の Qt / QGIS の動きは確かめられない（それは ``*_integration.py`` を
``scripts/qt_tests.py`` で流す）。呼ぶ順や、失敗したときに何をしないかを見るテスト用。
抜けるときに元へ戻すので、QGIS の Python で本物を使うほかのテストには影響しない。
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock

_TOOLS = "qgis_puppeteer.qgis_tools"
_QGIS = (
    "qgis",
    "qgis.core",
    "qgis.gui",
    "qgis.PyQt",
    "qgis.PyQt.QtCore",
    "qgis.PyQt.QtGui",
    "qgis.PyQt.QtWidgets",
)


class FakeSignal:
    """``connect`` / ``disconnect`` / ``emit`` だけの signal。"""

    def __init__(self) -> None:
        self.slots: list[Callable[..., Any]] = []

    def connect(self, slot: Callable[..., Any]) -> tuple[FakeSignal, Callable[..., Any]]:
        self.slots.append(slot)
        return self, slot

    def disconnect(self, slot: Callable[..., Any]) -> None:
        self.slots.remove(slot)

    def emit(self, *args: Any) -> None:
        for slot in list(self.slots):
            slot(*args)


@contextmanager
def fake_qgis(
    fakes: dict[str, dict[str, Any]] | None = None,
) -> Iterator[Callable[[str], ModuleType]]:
    """``qgis`` を代役にして、``qgis_tools`` のモジュールを読む関数を渡す。

    Args:
        fakes: モジュール名 → 差し替える中身（``{"qgis.core": {"QgsProject": ...}}``）。
            ``qgis_tools`` のモジュールの名前（``"ui_tools"``）も渡せる。その場合は、
            まるごと代役にする。
    """
    package = importlib.import_module("qgis_puppeteer")

    def ours(name: str) -> bool:
        return name.split(".")[0] == "qgis" or name == _TOOLS or name.startswith(_TOOLS + ".")

    saved = {name: module for name, module in sys.modules.items() if ours(name)}
    saved_tools = package.__dict__.get("qgis_tools")
    for name in saved:
        del sys.modules[name]
    try:
        for name in _QGIS:
            sys.modules[name] = MagicMock(name=name)
        for name, members in (fakes or {}).items():
            if name in _QGIS:
                for key, value in members.items():
                    setattr(sys.modules[name], key, value)
                continue
            tools = importlib.import_module(_TOOLS)
            module = ModuleType(f"{_TOOLS}.{name}")
            module.__dict__.update(members)
            sys.modules[module.__name__] = module
            setattr(tools, name, module)
        yield lambda name: importlib.import_module(f"{_TOOLS}.{name}")
    finally:
        for name in [name for name in sys.modules if ours(name)]:
            del sys.modules[name]
        sys.modules.update(saved)
        if saved_tools is not None:
            package.__dict__["qgis_tools"] = saved_tools
        else:
            package.__dict__.pop("qgis_tools", None)
