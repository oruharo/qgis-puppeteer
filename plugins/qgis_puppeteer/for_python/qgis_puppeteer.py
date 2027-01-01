"""QGIS の外の Python に、プラグインの中の `qgis_puppeteer` を見せる（ADR-0008 D7）。

このフォルダ（`for_python/`）が `sys.path` に入っているとき、`import qgis_puppeteer` は
まずこのファイルを読み、1 つ上のプラグインのフォルダをパッケージとして読み込んで入れ替わる。
プラグインの置き場そのものを `sys.path` に足すと、隣のプラグインのフォルダ名がほかの
パッケージを隠しうるので、足さない。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_folder = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "qgis_puppeteer", _folder / "__init__.py", submodule_search_locations=[str(_folder)]
)
if _spec is None or _spec.loader is None:
    raise ImportError(f"cannot load qgis_puppeteer from {_folder}")
_module = importlib.util.module_from_spec(_spec)
# import 文は、読み終わったときに sys.modules にあるものを返す
sys.modules["qgis_puppeteer"] = _module
_spec.loader.exec_module(_module)
