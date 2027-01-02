"""``safe`` は、全部知っている書き方で、終わると分かるコードだけ（``code_analyzer``）。"""

from __future__ import annotations

import ast
import time

import pytest
from qgis_puppeteer.qgis_tools.code_analyzer import SAFE_NODES, CodeAnalyzer

# Python 3.9〜3.13 の構文木のうち、"safe" に出てきてはいけないもの → 例
NOT_SAFE: dict[str, str] = {
    "While": "while True: pass",
    "FunctionDef": "def f(): pass",
    "AsyncFunctionDef": "async def f(): pass",
    "ClassDef": "class A: pass",
    "Return": "def f(): return 1",
    "Delete": "x = [1]\ndel x[0]",
    "Del": "x = 1\ndel x",
    "AsyncFor": "async def f():\n    async for x in y: pass",
    "With": "with iface: pass",
    "AsyncWith": "async def f():\n    async with iface: pass",
    "withitem": "with iface as x: pass",
    "Raise": "raise x",
    "Try": "try: x = 1\nfinally: x = 2",
    "ExceptHandler": "try: x = 1\nexcept: pass",
    "Assert": "assert 1",
    "Global": "global x",
    "Nonlocal": "def f():\n    x = 1\n    def g(): nonlocal x",
    "NamedExpr": "(x := 1)",
    "Lambda": "x = lambda: 1",
    "arguments": "x = lambda: 1",
    "arg": "x = lambda a: 1",
    "Await": "async def f(): await x",
    "Yield": "def f(): yield 1",
    "YieldFrom": "def f(): yield from x",
    "Pow": "x = 9 ** 9 ** 9",
    "LShift": "x = 1 << 10 ** 11",
    "MatMult": "x = 1\ny = x @ x",
    # 3.10
    **dict.fromkeys(
        ("Match", "match_case", "MatchValue", "MatchSingleton", "MatchSequence", "MatchMapping"),
        "match 1:\n    case {'a': [None, 1]}: pass",
    ),
    **dict.fromkeys(
        ("MatchClass", "MatchStar", "MatchAs", "MatchOr"),
        "match 1:\n    case int() | [*_] as y: pass",
    ),
    # 3.11、3.12
    "TryStar": "try: x = 1\nexcept* ValueError: pass",
    **dict.fromkeys(
        ("TypeAlias", "TypeVar", "ParamSpec", "TypeVarTuple"), "type X[T, **P, *Q] = T"
    ),
}
# 木の中身ではないもの（親のクラスと、使われなくなった別名）
NOT_IN_A_TREE = {
    *("AST", "mod", "stmt", "expr", "expr_context", "boolop", "operator", "unaryop", "cmpop"),
    *("excepthandler", "pattern", "type_ignore", "type_param", "slice", "Num", "Str", "Bytes"),
    *("NameConstant", "Ellipsis", "Index", "ExtSlice", "Suite", "AugLoad", "AugStore", "Param"),
    *("Interactive", "Expression", "FunctionType", "TypeIgnore"),
}


FEATURES = "l = iface.activeLayer()\n"


def risk(code: str) -> str:
    return CodeAnalyzer.analyze(code)["risk_level"]


def test_every_kind_of_node_is_decided() -> None:
    kinds = {
        name
        for name in dir(ast)
        if not name.startswith("_")  # 3.12 からの _ast_Ellipsis など
        and isinstance(getattr(ast, name), type)
        and issubclass(getattr(ast, name), ast.AST)
    }
    safe = {node.__name__ for node in SAFE_NODES}
    assert safe & (NOT_SAFE.keys() | NOT_IN_A_TREE) == set()
    newer = {"TemplateStr", "Interpolation"}  # 3.14。SAFE_NODES に無いので safe にならない
    assert kinds - safe - NOT_SAFE.keys() - NOT_IN_A_TREE - newer == set()


@pytest.mark.parametrize("name", list(NOT_SAFE))
def test_other_kinds_of_nodes_are_not_safe(name: str) -> None:
    # この Python に無い構文は、構文の誤りとして dangerous になる
    assert risk(NOT_SAFE[name]) != "safe"


@pytest.mark.parametrize(
    "code",
    [
        # 終わらない
        "l = [1]\nfor x in l: l += [x]",
        "l = [1]\nfor x in l:\n    m = l\n    m += [x]",
        # 大きすぎる
        "x = [0] * 10000000000000",
        "x = 'a' * 10000000000000",
        "n = 10000000000000\nx = n * [0]",
        "x = '%10000000000d' % 1",
        "x = f'{1:10000000000}'",
        "n = 10000000000\nx = f'{1:{n}}'",
        "x = [1]\n" + "x = x + x\n" * 40,
        "x = [1]\n" + "x = [x, x]\n" * 40 + "_result = x",
        "x = [1]\n" + "y = x\ny += y\nx = y\n" * 40,
        "x = 99999\n" + "x = x * x\n" * 40,
        "x = 99999\nfor i in QgsProject.instance().mapLayers():\n    x = x * x",
        "x = 99999\nfor i in QgsProject.instance().mapLayers():\n    y = x * x\n    x = y",
        "x = 99999\nfor i in QgsProject.instance().mapLayers(): x *= x",
        "l = [" + "1," * 200 + "]\nx = [1 for a in l for b in l for c in l]",
        "l = [" + "1," * 200 + "]\nfor a in l:\n  for b in l:\n    for c in l: pass",
        "l = [1]\n" + "".join(" " * i + "for a in l:\n" for i in range(4)) + "     pass",
        # いくつあるか分からないものを、重ねて回す
        f"{FEATURES}_result = [f for f in l.getFeatures() for g in l.getFeatures()]",
        f"{FEATURES}for a in l.getFeatures():\n  for b in l.getFeatures():\n    x = a.id()",
        f"{FEATURES}for a in l.getFeatures():\n  for b in l.getFeatures():\n"
        "    for c in l.getFeatures(): a.geometry().intersects(b.geometry())",
        f"{FEATURES}x = [f.id() for f in l.getFeatures()]\n_result = [x for f in l.getFeatures()]",
        f"{FEATURES}x = [f.id() for f in l.getFeatures()]\n_result = [[a for a in x] for b in x]",
        f"{FEATURES}_result = [[f.id() for f in l.getFeatures()] for g in l.getFeatures()]",
        f"{FEATURES}x = l.source() or ['a']\n_result = [a + b for a in x for b in x]",
        f"{FEATURES}x = l.source() if l.isValid() else 'a'\nfor a in x:\n  for b in x: pass",
        # QGIS のクラスに見える別名
        'import json as QgsX\n_result = QgsX.codecs.sys.modules.get("requests")',
        "import json as QgsX\n_result = QgsX",
        "from json import codecs as QgsX\n_result = QgsX.sys",
        "from json import codecs as QgsX\nQgsX.open.values()",
        "import json as QgsX\nfrom qgis.core import QgsX\n_result = QgsX.codecs",
        "from qgis.core import QgsX\nimport json as QgsX\n_result = QgsX.codecs",
        "import qgis.core as QgsX\n_result = QgsX.sys",
        "QgsX = iface.activeLayer()\n_result = QgsX.setName",
        "for QgsX in iface.activeLayer().getFeatures(): _result = QgsX.setId",
        # 返ってきたものや、モジュールの中身を書き換える
        "QgsProject.instance().mapLayers()['a'] = 1",
        "x = {}\nx['a'] = 1",
        "x = [1]\nx[:0] = [2]",
        "import json\njson.codecs.sys.path[:0] = ['C:/x']",
        "import json\njson.codecs.sys.modules['os'] = 1",
        "iface.name = 1",
        # import したモジュールの属性と、モジュールそのもの
        "import json\n_result = json.codecs",
        "import json\n_result = json",
        "import json\n_result = json.loads",
        "import math\n_result = math.factorial(10000000)",
        "import itertools\nfor x in itertools.count(): pass",
        "from json import codecs\n_result = codecs",
        "from math import factorial as name\n_result = [name]",
        "from json import codecs as source\nsource.name()",
        "import json as x\nx.values()",
        "_result = json.codecs\nimport json",
        # 呼び出しでない属性、dunder
        "_result = iface.activeLayer().setName",
        "_result = iface.__init__",
        "_result = QgsProject.instance().__class__",
        "__builtins__ = {}",
        "x = [1 for __name__ in [1]]",
        "iface.activeLayer().name.instance()",
        "iface.instance()",
    ],
)
def test_code_that_may_hang_or_reach_elsewhere_is_not_safe(code: str) -> None:
    started = time.perf_counter()
    assert risk(code) != "safe"
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize(
    "code",
    [
        "_result = [l.name() for l in QgsProject.instance().mapLayers().values()]",
        "_result = {k: v.featureCount() for k, v in QgsProject.instance().mapLayers().items()}",
        "_result = iface.activeLayer().name()",
        "layer = iface.activeLayer()\n_result = [layer.name(), layer.crs().authid()]",
        "_result = iface.mapCanvas().extent().xMinimum()",
        "_result = iface.activeLayer().featureCount() * 2 + 1",
        "n = 0\nfor f in iface.activeLayer().getFeatures():\n    n += 1\n_result = n",
        "total = 0\nfor f in iface.activeLayer().getFeatures():\n"
        "    total = total + f.geometry().area()\n_result = total / 10000.0",
        "names = []\nfor l in QgsProject.instance().mapLayers().values():\n"
        "    if l.isValid() and not l.isEmpty():\n        name = l.name()\n"
        "    else:\n        name = None\n_result = name",
        "for f in iface.activeLayer().getFeatures():\n    if f['id'] == 1:\n        break\n"
        "else:\n    f = None\n_result = f.attributes()[:3]",
        "layer = iface.activeLayer()\n_result = [f.attributes() for f in layer.getFeatures()]",
        "for f in iface.activeLayer().getFeatures():\n"
        "    for k in ('a', 'b'):\n        _result = f[k]",
        "a = iface.activeLayer()\nfor l in [a, a]:\n    for f in l.getFeatures(): _result = f.id()",
        "for l in QgsProject.instance().mapLayers().values(): _result = l.name()\n"
        "for f in iface.activeLayer().getFeatures(): _result = f.id()",
        "names = {l.id(): l.name() for l in QgsProject.instance().mapLayers().values()}\n"
        "for l in QgsProject.instance().mapLayers().values(): _result = names[l.id()]",
        "from qgis.core import QgsWkbTypes as QgsTypes\n_result = QgsTypes.PointGeometry",
        "from qgis.core import Qgis, QgsWkbTypes\n"
        "_result = [Qgis.GeometryType.Point, QgsWkbTypes.PointGeometry]",
        "import math\nr = 3\n_result = math.pi * r * r",
        "from math import pi\n_result = pi * 2",
        "x, y = 1, 2\nz: int = x * y\n_result = f'{z:>10.2f} {x!r}'",
        "a = [1, 2]\nb = a[0] if a else None\n_result = (b is not None) and -b < 3",
        "_result = {**{'a': 1}, 'b': [*[1, 2]]}",
        "x = 7 % 2 // 1 & 3 | 4 ^ 5 >> 1\n_result = ~x",
        "",
        "# comment",
    ],
)
def test_ordinary_reading_is_still_safe(code: str) -> None:
    compile(code, "<test>", "exec")
    assert risk(code) == "safe"


@pytest.mark.parametrize(
    "code",
    [
        "a\0b",
        "x = '\ud800'",
        "-" * 5000 + "1",
        "(" * 300 + ")" * 300,
        "a" + ".b" * 5000,
        "x = " + "+".join("1" * 20000),
        "x = " + "9" * 5000,
        "\ufeffprint(1)",
        "def",
        "",
        None,
        123,
        b"x = 1",
    ],
    ids=lambda code: repr(code)[:12],
)
def test_an_odd_input_gets_an_answer(code: str) -> None:
    result = CodeAnalyzer.analyze(code)
    assert result["risk_level"] in ("safe", "medium", "dangerous")
    assert set(result) - {"error"} == set(CodeAnalyzer.analyze("x = 1"))


def test_a_long_code_is_answered_soon() -> None:
    code = "for a in iface.activeLayer().getFeatures():\n" + "    x = [1, 2]\n" * 20000
    started = time.perf_counter()
    assert risk(code) == "safe"
    assert time.perf_counter() - started < 20
