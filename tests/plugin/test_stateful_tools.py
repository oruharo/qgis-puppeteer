"""状態を持つ道具が、外すときの片付けの一覧に載っているか（ADR-0009 D10）。

本物の Qt で片付くことは ``tests/core/test_release_on_unload.py`` が確かめる。
"""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).parents[2] / "plugins/qgis_puppeteer"
TOOLS = PACKAGE / "qgis_tools"

# 書き換わるが、片付けるものが無いモジュールと、その理由
NOTHING_TO_RELEASE = {
    "queued": "held() が、抜けるときに必ず戻す",
    "python_executor": "許可の記録だけ。QGIS には何もつないでいない",
    "widget": "見つけたクラスの控え",
}


def _registered() -> tuple[str, ...]:
    tree = ast.parse((PACKAGE / "qgis_plugin/plugin.py").read_text("utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "STATEFUL_TOOLS":
            return ast.literal_eval(node.value)
    raise AssertionError("STATEFUL_TOOLS is gone")


def _keeps_state(tree: ast.Module) -> bool:
    """モジュールの変数を関数の中で置き換えるか、空の入れ物・登録簿を持つ。"""
    if any(isinstance(node, ast.Global) for node in ast.walk(tree)):
        return True
    for node in tree.body:
        value = node.value if isinstance(node, (ast.Assign, ast.AnnAssign)) else None
        if isinstance(value, (ast.Dict, ast.List)) and not ast.unparse(value)[1:-1]:
            return True
        if isinstance(value, ast.Call) and ast.unparse(value.func).endswith("Registry"):
            return True
    return False


def test_every_tool_with_state_is_released_on_unload() -> None:
    stateful = {
        path.stem
        for path in TOOLS.rglob("*.py")
        if _keeps_state(ast.parse(path.read_text("utf-8")))
    }
    assert stateful == {*_registered(), *NOTHING_TO_RELEASE}


def test_every_listed_tool_has_a_release() -> None:
    for name in _registered():
        tree = ast.parse((TOOLS / f"{name}.py").read_text("utf-8"))
        assert "release" in {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}, name
