"""コードの中身の指紋（#17）。pytest や MCP の側と、QGIS の中の版の食い違いを見つける。

Hub / Worker / クライアントは別のプロセスで、別の場所や別の時点のプラグインのフォルダを
読んでいることがある。フォルダは git の commit などの情報を持たないので、両側で使う
コードの中身から指紋を作って比べる:

- QGIS の画面側と、QGIS の外に見せる入口（``qgis_plugin/`` や ``for_python/`` など、
  `NOT_SHARED`）と ``__pycache__`` は入れない
- 改行（CRLF / LF）は checkout の設定で変わるので、LF にそろえてから読む

指紋は版の名前ではない。同じかどうかしか分からない。
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

# 片側だけが使うもの（トップレベルの名前）
NOT_SHARED = frozenset(
    {"qgis_plugin", "for_python", "metadata.txt", "icon.png", "LICENSE", "README.md"}
)
_IGNORED_DIRS = frozenset({"__pycache__"})
_LENGTH = 12


def compute_fingerprint(root: Path) -> str:
    """``root``（``qgis_puppeteer`` パッケージのフォルダ）の中身の指紋。"""
    digest = hashlib.sha256()
    files = []
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if not path.is_file() or _IGNORED_DIRS & set(rel.parts):
            continue
        if rel.parts[0] in NOT_SHARED or path.suffix in (".pyc", ".pyo"):
            continue
        files.append((rel.as_posix(), path))
    for rel_name, path in sorted(files):
        digest.update(rel_name.encode("utf-8") + b"\0")
        digest.update(path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()[:_LENGTH]


@lru_cache(maxsize=1)
def source_fingerprint() -> str:
    """いま import されている ``qgis_puppeteer`` の指紋（プロセスで 1 回だけ計算）。"""
    return compute_fingerprint(Path(__file__).resolve().parent)
