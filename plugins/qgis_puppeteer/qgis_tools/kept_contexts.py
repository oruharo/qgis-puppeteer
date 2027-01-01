"""``execute_python`` のコードの変数を、つないだ関数が生きている間だけ残す。

コードの中で ``layer.selectionChanged.connect(lambda ...)`` とつなぐと、``layer`` の
ラッパと lambda が、コードの変数の辞書を通して互いを参照する。辞書を手放すと、次の
ガベージコレクションがこの輪をまとめて片付ける。しかし Qt 側の接続は残るので、次に
シグナルが出ると QGIS がアクセス違反で落ちる（PyQt5 / PyQt6 のどちらでも）。

全部の辞書を残すと、Python が持ち主のレイヤ（プロジェクトに入れていないもの）が
消えず、開いたファイルもつかんだままになる。そこで、コードが作った関数がコードの外
（シグナルの接続、タイマーなど）から参照されている辞書だけを残し、参照が無くなったら
次の実行で手放す。クラスを定義したコードは、外から参照されているか分からないので残す。

辞書は ``[辞書]`` の形で受け取る。呼び出し側の変数から参照すると、参照の数が変わるため。
"""

from __future__ import annotations

import sys
from types import FunctionType
from typing import Any

# プラグインを読み込み直すとこのモジュールは作り直される。そのとき残した辞書を失うと
# 落ちるので、モジュールの外に置く。
_kept: list[list[dict[str, Any]]] = sys.__dict__.setdefault("_qgis_puppeteer_kept_contexts", [])


def keep_if_referenced(box: list[dict[str, Any]]) -> None:
    """``box`` の辞書を、要るなら残す。前に残したもののうち、要らなくなったものは手放す。"""
    _kept[:] = [kept for kept in _kept if _is_referenced(kept)]
    if _is_referenced(box):
        _kept.append(box)


def _references(container: Any, key: Any) -> int:
    return sys.getrefcount(container[key])


# container だけが参照しているときの数（数え方そのものの分を含む）
_ONLY_CONTAINER = _references([{}], 0)


def _is_referenced(box: list[dict[str, Any]]) -> bool:
    """コードが作った関数などが、コードの外から参照されているか。"""
    own_functions = 0
    for name in list(box[0]):
        if type(box[0][name]) is FunctionType and box[0][name].__globals__ is box[0]:
            if _references(box[0], name) > _ONLY_CONTAINER:
                return True
            own_functions += 1  # 辞書の中だけにある関数。辞書を 1 つずつ参照している
    return _references(box, 0) > _ONLY_CONTAINER + own_functions
