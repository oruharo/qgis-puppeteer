"""`kept_contexts`: どのコードの変数を残し、いつ手放すか。

外からの参照（シグナルの接続など）は、list に入れることで代える。本物の接続は
`test_python_executor_integration.py` で確かめる。
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from qgis_puppeteer.qgis_tools import kept_contexts


@pytest.fixture(autouse=True)
def _empty() -> Iterator[None]:
    kept_contexts._kept.clear()
    yield
    kept_contexts._kept.clear()


def _run(code: str, connected: list[Callable[..., Any]] | None = None) -> int:
    box: list[dict[str, Any]] = [{"connected": [] if connected is None else connected}]
    exec(code, box[0])
    kept_contexts.keep_if_referenced(box)
    return len(kept_contexts._kept)


@pytest.mark.parametrize(
    "code",
    [
        "x = [1, 2]",
        "def f(x): return x + 1\n_result = f(1)",
        "def f(n): return n and f(n - 1)\n_result = f(5)",
        "_result = sorted([3, 1], key=lambda x: -x)",
        "_result = [i for i in range(3)]",
    ],
)
def test_code_that_leaves_nothing_outside_is_not_kept(code: str) -> None:
    assert _run(code) == 0


@pytest.mark.parametrize(
    "code",
    [
        "connected.append(lambda: 1)",
        "def f(): pass\nconnected.append(f)",
        "def outer():\n    def inner(): pass\n    connected.append(inner)\nouter()",
    ],
)
def test_code_is_kept_while_its_function_is_referenced(code: str) -> None:
    connected: list[Callable[..., Any]] = []
    assert _run(code, connected) == 1
    assert _run("x = 1") == 1  # まだ参照されている
    connected.clear()
    assert _run("x = 1") == 0


def test_code_that_defines_a_class_is_kept() -> None:
    """メソッドの接続は参照として見えないので、残す側に倒す。"""
    assert _run("class A:\n    def f(self): pass\na = A()") == 1


def test_reloading_the_plugin_does_not_lose_the_kept_variables() -> None:
    connected: list[Callable[..., Any]] = []
    assert _run("connected.append(lambda: 1)", connected) == 1
    importlib.reload(kept_contexts)
    assert len(kept_contexts._kept) == 1
