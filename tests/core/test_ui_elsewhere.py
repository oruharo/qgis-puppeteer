"""ほかの窓の数え方（偽の Qt）。sip のように、手放した wrapper は作り直される。"""

from __future__ import annotations

import sys
import weakref
from typing import Any

import pytest

from tests.core import _fake_widgets as qt
from tests.core._fake_qgis import fake_qgis


class _Wrapper:
    def __init__(self, widget: str) -> None:
        self.widget = widget

    def isVisible(self) -> bool:  # noqa: N802
        return True


@pytest.mark.parametrize(
    ("windows", "front", "expected"),
    [
        ({"main": ["ok"], "dock": [], "dialog": ["ok"]}, None, 1),  # main を親にしたダイアログ
        ({"a": ["a.ok"], "b": [], "c": ["c.ok"]}, None, 2),
        ({"front": ["ok"], "b": ["b.ok"], "main": ["ok"]}, "front", 1),
    ],
)
def test_a_widget_is_counted_once_even_if_its_wrapper_is_made_again(
    windows: dict[str, list[str]], front: str | None, expected: int
) -> None:
    alive: weakref.WeakValueDictionary[str, _Wrapper] = weakref.WeakValueDictionary()

    def wrap(widget: str) -> _Wrapper:
        wrapper = alive.get(widget)
        if wrapper is None:
            wrapper = alive[widget] = _Wrapper(widget)
        return wrapper

    qt.QApplication.reset()
    with fake_qgis(qt.fakes()) as load:
        load("ui")
        inspection: Any = sys.modules["qgis_puppeteer.qgis_tools.ui.inspect_widget"]
        tops = {name: qt.QWidget(None, name) for name in windows}
        qt.QApplication.tops.extend(tops.values())
        inspection.front_window = lambda: tops[front] if front is not None else None
        inspection._matches_within = lambda root, _selector: [wrap(w) for w in windows[root._name]]
        assert inspection._shown_elsewhere({"text": "x"})[0] == expected
    qt.QApplication.reset()
