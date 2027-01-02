"""QGIS が無いと skip されるテストが、``scripts/qt_tests.py`` の一覧にあるか。

CI には QGIS が無いので、一覧に無いものはどこでも走らず、落ちても分からない。
"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# これが import できないと skip するテストは、手元の Windows でも CI でも走らないことがある
NEEDED = ("qgis", "qgis_puppeteer._qt")


def _listed() -> list[str]:
    spec = importlib.util.spec_from_file_location("qt_tests", REPO / "scripts" / "qt_tests.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.QT_TEST_FILES


def _skips_without_qgis(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        called, name = ast.unparse(node.func), node.args[0]
        if (
            called.endswith(("importorskip", "find_spec"))
            and isinstance(name, ast.Constant)
            and isinstance(name.value, str)
            and any(name.value == n or name.value.startswith(f"{n}.") for n in NEEDED)
        ):
            return True
    return False


def test_every_test_that_needs_qgis_is_run_by_qt_tests() -> None:
    needing = {
        p.relative_to(REPO).as_posix()
        for p in (REPO / "tests").rglob("test_*.py")
        if _skips_without_qgis(p.read_text("utf-8"))
    }
    assert needing  # 探し方が壊れていない
    missing = sorted(needing - set(_listed()))
    assert not missing, f"add to QT_TEST_FILES in scripts/qt_tests.py: {missing}"


def test_the_list_has_no_mistakes() -> None:
    listed = _listed()
    assert len(listed) == len(set(listed))
    assert [f for f in listed if not (REPO / f).is_file()] == []
