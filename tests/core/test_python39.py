"""プラグインが Python 3.9 の QGIS でも動くか。

QGIS 3.34 以降の macOS 版には、Python 3.9 のものがある。開発用の環境は 3.10 以上なので、
3.9 に無い書き方を、構文木で探す（``for_python/`` は QGIS の外の Python 3.10 以上で動くので
除く）。gateway は、3.9 に無いものを消した Python でも起こしてみる。

CI の 3.9 の job では、このファイルも本物の 3.9 で走る。標準ライブラリの細かい違いは
pyright（pyproject.toml の executionEnvironments）が見る。
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "plugins" / "qgis_puppeteer"
FILES = sorted(p for p in PLUGIN.rglob("*.py") if "for_python" not in p.relative_to(PLUGIN).parts)

# 3.10 以降に入った名前
NEW_NAMES = {
    "asyncio": {"Runner", "TaskGroup", "timeout", "timeout_at"},
    "builtins": {"BaseExceptionGroup", "EncodingWarning", "ExceptionGroup", "aiter", "anext"},
    "contextlib": {"aclosing", "chdir"},
    "datetime": {"UTC"},
    "enum": {"StrEnum", "ReprEnum", "verify", "member", "nonmember"},
    "inspect": {"get_annotations"},
    "itertools": {"batched", "pairwise"},
    "sys": {"orig_argv", "stdlib_module_names"},
    "tomllib": {"load", "loads"},
    "types": {"EllipsisType", "NoneType", "NotImplementedType", "UnionType"},
    "typing": {
        "Concatenate",
        "LiteralString",
        "Never",
        "NotRequired",
        "ParamSpec",
        "Required",
        "Self",
        "TypeAlias",
        "TypeGuard",
        "Unpack",
        "assert_never",
        "override",
    },
}
# 3.10 以降に入ったキーワード引数
NEW_KEYWORDS = {"zip": {"strict"}, "dataclass": {"slots", "kw_only", "match_args"}}
BUILTIN_TYPES = {
    *("bool", "bytes", "dict", "float", "frozenset", "int"),
    *("list", "object", "set", "str", "tuple", "type"),
}


def _is_type(node: ast.expr) -> bool:
    """``|`` の片側が型に見えるか（Qt のフラグは ``Qt.X | Qt.Y`` なので当たらない）。"""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _is_type(node.left) or _is_type(node.right)
    if isinstance(node, ast.Subscript):
        return _is_type(node.value)
    if isinstance(node, ast.Constant):
        return node.value is None
    return isinstance(node, ast.Name) and (
        node.id in BUILTIN_TYPES or (node.id[:1].isupper() and not node.id.isupper())
    )


def _type_unions(tree: ast.AST) -> Iterator[ast.BinOp]:
    """型の ``X | Y``。``X | Y | Z`` は全体で 1 つ。"""
    if isinstance(tree, ast.BinOp) and isinstance(tree.op, ast.BitOr) and _is_type(tree):
        yield tree
        return
    for child in ast.iter_child_nodes(tree):
        yield from _type_unions(child)


def _unevaluated(tree: ast.Module) -> set[ast.AST]:
    """動いているときに評価されない注釈の中の節。"""
    if not any(isinstance(n, ast.ImportFrom) and n.module == "__future__" for n in tree.body):
        return set()
    found: set[ast.AST] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # MCP のツールの注釈は、get_type_hints が評価する
            if any(ast.unparse(d).startswith("mcp.tool(") for d in node.decorator_list):
                continue
            a = node.args
            every = [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg]
            annotations = [node.returns, *(arg.annotation for arg in every if arg)]
        elif isinstance(node, ast.AnnAssign):
            annotations = [node.annotation]
        else:
            continue
        for annotation in annotations:
            if annotation is not None:
                found.update(ast.walk(annotation))
    return found


def problems(source: str) -> list[str]:
    """3.9 で動かない所。``行: 理由`` の一覧。"""
    try:
        tree = ast.parse(source, feature_version=(3, 9))
    except SyntaxError as e:
        return [f"{e.lineno}: {e.msg}"]
    skipped = _unevaluated(tree)
    found: list[tuple[int, str]] = []
    for node in _type_unions(tree):
        if node not in skipped:
            found.append((node.lineno, f"evaluates {ast.unparse(node)}"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0:
            names = {a.name for a in node.names} & NEW_NAMES.get(node.module or "", set())
            found += [(node.lineno, f"{node.module}.{name}") for name in sorted(names)]
        elif isinstance(node, ast.Import):
            found += [(node.lineno, a.name) for a in node.names if a.name == "tomllib"]
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.attr in NEW_NAMES.get(node.value.id, ()):
                found.append((node.lineno, f"{node.value.id}.{node.attr}"))
        elif isinstance(node, ast.Name) and node.id in NEW_NAMES["builtins"]:
            found.append((node.lineno, node.id))
        elif isinstance(node, ast.Call):
            called = ast.unparse(node.func).rpartition(".")[2]
            new = {k.arg for k in node.keywords} & NEW_KEYWORDS.get(called, set())
            found += [(node.lineno, f"{called}({name}=)") for name in sorted(map(str, new))]
    return [f"{line}: {reason}" for line, reason in sorted(set(found))]


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.relative_to(PLUGIN).as_posix())
def test_the_plugin_runs_on_python_39(path: Path) -> None:
    found = problems(path.read_text("utf-8"))
    assert not found, (
        f"{path.relative_to(PLUGIN).as_posix()} does not run on Python 3.9 "
        "(use Optional / Union, or `from __future__ import annotations` for annotations):\n"
        + "\n".join(found)
    )


FUTURE = "from __future__ import annotations\n"


@pytest.mark.parametrize(
    "source",
    [
        "def f(a: str | None) -> None: ...",
        "class A:\n    x: int | None = None",
        "Message = Hello | Bye",
        FUTURE + "isinstance(x, int | str)",
        FUTURE + "Arg = Annotated[list[int] | None, 1]",
        FUTURE + "@mcp.tool(title='t')\nasync def f(a: dict[str, Any] | int) -> str: ...",
        FUTURE + "@mcp.tool(title='t')\nasync def f() -> str | Result: ...",
        "match x:\n    case 1: ...",
        "zip(a, b, strict=True)",
        "@dataclass(frozen=True, slots=True)\nclass A: ...",
        "types.UnionType",
        "from itertools import pairwise",
        "import tomllib",
        "anext(x)",
    ],
)
def test_what_python_39_cannot_run_is_found(source: str) -> None:
    assert problems(source)


@pytest.mark.parametrize(
    "source",
    [
        FUTURE + "def f(a: str | None, *b: int | str) -> list[int] | None:\n    x: int | None = a",
        FUTURE + "@functools.wraps(f)\ndef g(a: str | None) -> None: ...",
        "flags = Qt.AlignLeft | Qt.AlignTop | extra",
        "flags = re.DOTALL | re.MULTILINE",
        "names = a | b | {1}",
        "mode = READ | WRITE",
        "Arg = Annotated[Optional[str], 1]",
        'getattr(types, "UnionType", Union)',
        "zip(a, b)",
    ],
)
def test_what_python_39_can_run_is_left_alone(source: str) -> None:
    assert problems(source) == []


# 3.9 のつもりにする。`types` は、標準ライブラリが使う本物はそのままにし、あとから
# import した側にだけ、UnionType の無いものを見せる
PRETEND_39 = """
import asyncio, dataclasses, functools, importlib.metadata, inspect, logging.handlers, types, typing
old = types.ModuleType("types")
old.__dict__.update({k: v for k, v in vars(types).items() if k not in NEW})
sys.modules["types"] = old
real = typing.get_type_hints
def get_type_hints(fn, **options):
    for name, text in fn.__annotations__.items():
        if "|" in str(text):
            raise TypeError(f"unsupported operand type(s) for |: {name}: {text}")
    return real(fn, **options)
typing.get_type_hints = get_type_hints
"""


PRETEND = pytest.param(
    True,
    id="as-python-39",
    marks=pytest.mark.skipif(
        sys.version_info >= (3, 11), reason="its own functools needs types.UnionType"
    ),
)


@pytest.mark.parametrize("pretend", [pytest.param(False, id="this-python"), PRETEND])
def test_the_gateway_starts_and_answers(tmp_path: Path, pretend: bool) -> None:
    """起動ファイルと同じ起こし方で、ツールの一覧と呼び出しに答える。"""
    bootstrap = str(PLUGIN / "_mcp_bootstrap.py")
    code = "import runpy, sys\n"
    if pretend:
        code += PRETEND_39.replace("NEW", repr(NEW_NAMES["types"]))
    code += f"sys.argv = [{bootstrap!r}]\nrunpy.run_path({bootstrap!r}, run_name='__main__')\n"
    requests = [
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"id": 2, "method": "tools/list"},
        {"id": 3, "method": "tools/call", "params": {"name": "qgis_list_instances"}},
    ]
    done = subprocess.run(
        [sys.executable, "-I", "-c", code],
        input=b"".join(json.dumps({"jsonrpc": "2.0", **r}).encode() + b"\n" for r in requests),
        capture_output=True,
        timeout=60,
        env={
            **os.environ,
            "QPUPPETEER_HUB_FILE": str(tmp_path / "hub.json"),
            "QPUPPETEER_GATEWAY_LOG": str(tmp_path / "gateway.log"),
        },
    )
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    answers = {a["id"]: a["result"] for a in map(json.loads, done.stdout.splitlines())}
    assert answers[1]["serverInfo"]["name"] == "qgis-puppeteer"
    assert len(answers[2]["tools"]) > 30
    assert "hub_unreachable" in answers[3]["content"][0]["text"]
