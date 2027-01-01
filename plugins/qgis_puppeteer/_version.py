"""このプロジェクトの版。

プラグインのフォルダは pip の配布物ではないので、``importlib.metadata`` ではなく定数で持つ。
metadata.txt と ``for_python/`` の dist-info の版も同じにする（テストで突き合わせている）。
"""

from __future__ import annotations

__version__ = "0.1.0"
