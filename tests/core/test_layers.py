"""モジュールの依存の向き（ADR-0009 D6）。

下のものが上のものを使い始めると、片方だけを直したり試したりできなくなる。
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "plugins" / "qgis_puppeteer"
CORE, PYTEST = "qgis_puppeteer", "pytest_qgis_puppeteer"

# Qt か QGIS を使ってよい所。ほかは、どちらも無い Python で動く
USES_QT = ("_qt", "hub", "worker", "qgis_plugin", "qgis_tools")
# いま残っている循環。減らすだけで、足さない
KNOWN_CYCLES = [{f"{PYTEST}.automation_client", f"{PYTEST}.locator"}]


def _modules() -> dict[str, Path]:
    found = {}
    for path in ROOT.rglob("*.py"):
        parts = list(path.relative_to(ROOT.parent).with_suffix("").parts)
        if "for_python" in parts:
            parts = parts[parts.index("for_python") + 1 :]
        if parts[-1] == "__init__":
            parts.pop()
        found[".".join(parts)] = path
    return found


MODULES = _modules()


def _is_type_checking(node: ast.AST) -> bool:
    return isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test)


def _imported(module: str) -> set[str]:
    """``module`` が import する名前（関数の中も。型検査のためだけのものは除く）。"""
    path = MODULES[module]
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    found: set[str] = set()
    todo: list[ast.AST] = [ast.parse(path.read_text(encoding="utf-8"))]
    while todo:
        node = todo.pop()
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".")
                above = parts[: len(parts) - node.level + 1]
                base = ".".join([*above, *([node.module] if node.module else [])])
            names = {f"{base}.{alias.name}" for alias in node.names}
            found.update(name if name in MODULES else base for name in names)
        if not _is_type_checking(node):
            todo.extend(ast.iter_child_nodes(node))
    return found - {module}


GRAPH = {module: _imported(module) for module in MODULES}
USES = {module: names & MODULES.keys() for module, names in GRAPH.items()}


def _area(module: str) -> str:
    """一番上の段の名前（``qgis_puppeteer.hub`` なら ``hub``）。"""
    return PYTEST if module.startswith(PYTEST) else (module.split(".") + [""])[1]


def _users_outside(target: str, allowed: tuple[str, ...]) -> set[tuple[str, str]]:
    return {
        (module, name)
        for module, names in USES.items()
        for name in names
        if _area(name) == target and _area(module) not in (target, *allowed)
    }


def test_only_the_qgis_side_uses_qt() -> None:
    users = {
        module
        for module, names in GRAPH.items()
        if any(name.split(".")[0] in ("PyQt5", "PyQt6", "qgis") for name in names)
    }
    assert users, "nothing was found, so the check itself is broken"
    assert {module for module in users if _area(module) not in USES_QT} == set()


def test_each_area_is_used_only_from_above() -> None:
    assert _users_outside("qgis_tools", ("qgis_plugin",)) == set()
    assert _users_outside("qgis_plugin", ("",)) == set()  # "" は classFactory のある __init__
    assert _users_outside("worker", ("qgis_plugin",)) == set()
    assert _users_outside("hub", ("_hub_bootstrap",)) == set()
    assert _users_outside("gateways", ("_mcp_bootstrap",)) == set()
    assert _users_outside("client", ("", "gateways", PYTEST)) == set()
    assert _users_outside(PYTEST, ()) == set()


def test_the_modules_inside_ui_are_used_only_through_their_package() -> None:
    package = f"{CORE}.qgis_tools.ui"
    users = {
        (module, name)
        for module, names in USES.items()
        for name in names
        if name.startswith(f"{package}.") and not f"{module}.".startswith(f"{package}.")
    }
    assert users == set()


def _reachable(start: str) -> set[str]:
    seen: set[str] = set()
    todo = list(USES[start])
    while todo:
        module = todo.pop()
        if module not in seen:
            seen.add(module)
            todo.extend(USES[module])
    return seen


def test_no_modules_import_each_other_in_a_circle() -> None:
    reach = {module: _reachable(module) for module in MODULES}
    circles = [
        {other for other in MODULES if other in reach[module] and module in reach[other]}
        for module in MODULES
        if module in reach[module]
    ]
    assert [c for c in circles if c not in KNOWN_CYCLES] == []
    assert all(known in circles for known in KNOWN_CYCLES), "remove what is solved"
