"""危険度の表示（``code_analyzer``）：知らないものを ``safe`` にしない。"""

from __future__ import annotations

import pytest
from qgis_puppeteer.qgis_tools.code_analyzer import CodeAnalyzer


@pytest.mark.parametrize(
    "code",
    [
        "_result = QgsProject.instance().mapLayers()",
        "from qgis.core import QgsProject\n_result = QgsProject.instance().mapLayers()",
        "x = 1 + 2\n_result = {'a': [x, f'{x}']}",
        "import math\n_result = math.pi",
        "for name in QgsProject.instance().mapLayers():\n    _result = name",
        "_result = [k for k in QgsProject.instance().mapLayers() if k != 'a']",
    ],
)
def test_known_read_only_code_is_safe(code: str) -> None:
    assert CodeAnalyzer.analyze(code)["risk_level"] == "safe"


@pytest.mark.parametrize(
    "code",
    [
        # 別名・添字・式の結果を呼ぶ
        "[eval][0]('1')",
        "{'f': eval}['f']('1')",
        "f = eval\nf('1')",
        "name = eval\nname('1')",
        "(lambda: eval)()('1')",
        "(eval if True else 1)('1')",
        "run = QgsProject.instance().clear\nrun()",
        # import の別名。SAFE_READONLY_METHODS にある名前にしても同じ
        "from nt import system as name\nname('calc')",
        "from ctypes import windll as source\nsource.user32",
        "from builtins import eval as name\nname('1')",
        "import socket",
        "from . import x",
        "from math import *",
        # 知っている名前・メソッドの付け替え
        "QgsProject = eval",
        "QgsProject.instance = eval\nQgsProject.instance('1')",
        "from ctypes import CDLL as QgsProject\nQgsProject.instance()",
        "for QgsProject.instance in [eval]:\n    QgsProject.instance('1')",
        # 呼び出しの形をとらずに呼ぶ
        "@eval\ndef f(): pass",
        "class A(metaclass=eval): pass",
        "with x: pass",
        "().__class__.__base__",
        "print(1)",
    ],
)
def test_what_is_not_known_is_not_safe(code: str) -> None:
    assert CodeAnalyzer.analyze(code)["risk_level"] != "safe"


@pytest.mark.parametrize(
    "code",
    ["import os.path as p\np.os.system('calc')", "from os import system as name\nname('calc')"],
)
def test_a_part_of_a_dangerous_module_is_dangerous(code: str) -> None:
    assert CodeAnalyzer.analyze(code)["risk_level"] == "dangerous"


def test_a_call_without_a_name_is_listed() -> None:
    assert CodeAnalyzer.analyze("[eval][0]('1')")["methods_used"] == ["[eval][0]"]
