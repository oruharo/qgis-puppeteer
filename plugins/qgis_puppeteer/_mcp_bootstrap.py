"""QGIS プラグインの中の MCP gateway を起こす bootstrap（ADR-0008 D4）。

プラグインが書く固定の起動ファイルが、QGIS 付属の Python でこのファイルを直接実行する：

    python -I <プラグイン>/qgis_puppeteer/_mcp_bootstrap.py      （Windows）
    python -s <プラグイン>/qgis_puppeteer/_mcp_bootstrap.py      （macOS・Linux）

macOS の QGIS の Python は -I では動かない（`mcp_launcher.render_launcher`）。-I が無いと、
Python はこのファイルのフォルダを `sys.path` の先頭に足す。中のモジュールの名前が標準
ライブラリを隠しうるので、ほかを読み込む前に外す。

`qgis_puppeteer` は、このファイルのあるフォルダから読む。プラグインの置き場を
`sys.path` に足すと、隣のプラグインのフォルダ名が標準ライブラリや別のパッケージを
隠しうるので、足さない。QGIS の Python に別の `qgis_puppeteer` が入っていても、
起動ファイルの指すプラグインの中のものが動く。
"""

from __future__ import annotations

import os
import sys


def _drop_own_folder() -> None:
    folder = os.path.realpath(os.path.dirname(__file__))
    sys.path[:] = [p for p in sys.path if os.path.realpath(p) != folder]


def _load_package() -> None:
    import importlib.util

    folder = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location(
        "qgis_puppeteer",
        os.path.join(folder, "__init__.py"),
        submodule_search_locations=[folder],
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load qgis_puppeteer from {folder}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["qgis_puppeteer"] = module
    spec.loader.exec_module(module)


if __name__ == "__main__":
    _drop_own_folder()
    _load_package()
    from qgis_puppeteer.gateways.mcp import main

    raise SystemExit(main())
