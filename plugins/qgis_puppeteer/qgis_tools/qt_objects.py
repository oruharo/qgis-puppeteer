"""Qt から受け取った部品を、本当の型で扱う。

C++ が作って消した部品を、PyQt は気付かない。その Python の wrapper がどこかに残って
いるうちに、同じ番地に別の部品が作られると、``findChildren()`` などは **前の部品の
wrapper** を返す。``QLabel`` が ``QPushButton`` として返り、``isinstance`` も通るので、
``text()`` を呼ぶと QGIS ごと落ちる。逆に、本当のボタンが別の型で返って見落とすこともある
（窓を続けて開くテストで実際に起き、QGIS の Python が落ちた）。

Qt の側の型（``metaObject()``）は今の部品のものなので、食い違いはそれで分かる。

防げない形：前の部品の **途中の番地**（``QWidget`` の中の ``QPaintDevice``）に新しい部品が
できたとき。wrapper は消えた部品の先頭を指すので、調べること自体が消えたメモリを読む。
Python の側からは見分けられない。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Any

# 同じ番地に残っている古い wrapper を外す回数の上限
_MAX_STALE = 20
# C++ のクラスを包んだものが入っているモジュール。``qgis.gui`` などの中身は ``qgis._gui``
_BINDINGS = ("PyQt5.", "PyQt6.", "qgis._")


def real(obj: Any) -> Any:
    """``obj`` の wrapper が前の部品のものなら、今の部品の型で包み直して返す。

    合っていれば ``obj`` をそのまま返す。None もそのまま返す。``obj`` は、今ある部品として
    Qt から受け取ったばかりのものであること（消えた部品は、ここでも触ると落ちる）。
    """
    if _bound_class(type(obj)) is None:
        return obj
    from qgis.PyQt import sip
    from qgis.PyQt.QtCore import QObject

    for _ in range(_MAX_STALE):
        # Python で作ったものは、消えたことを PyQt が知っている。クラス名が日本語だと、
        # className() は UnicodeDecodeError になる
        if sip.ispycreated(obj):
            return obj
        bound = _bound_class(type(obj))
        if bound is None:
            return obj
        # staticMetaObject は、Q_OBJECT の無いクラスでは基底のもの。クラス名で比べるより確か
        static = bound.staticMetaObject.className()
        if _is_kind_of(obj, static):
            # アプリが Python のクラスに差し替えた部品は、そのまま返す
            return _as_derived(obj, static) if bound is type(obj) else obj
        address: Any = sip.unwrapinstance(obj)
        # 前の部品はもう無い。wrapper を「消えた」にすると、次からこの番地は新しく包まれる。
        # 古い wrapper がもう 1 つ残っていれば sip はそれを返すので、合うまで繰り返す
        sip.setdeleted(obj)
        base: Any = QObject  # sip が、そこから今の部品の型を見つける
        obj = sip.wrapinstance(address, base)
    return obj


def _is_kind_of(obj: Any, name: str) -> bool:
    """``obj`` が今、``name`` のクラスかその下位のものか。

    ``inherits()`` は、Qt の中だけで使うクラス（``QMdiArea`` が作る
    ``QMdi::ControlLabel`` など）では、基底の名前でも False を返すことがある。
    """
    if obj.inherits(name):
        return True
    meta = obj.metaObject()
    while meta is not None:
        try:
            if meta.className() == name:
                return True
        except UnicodeDecodeError:  # 日本語の名前の、Python のクラス
            pass
        meta = meta.superClass()
    return False


def _bound_class(kind: type) -> Any:
    """``kind`` の系譜のうち、C++ のクラスに当たる一番下のもの。無ければ None。

    C++ が作った部品でも、アプリが ``widget.__class__`` を Python のクラスに差し替えている
    ことがある（``.ui`` の欄に機能を足すときなど）。そのクラスの名前は Qt の側の型には
    出てこないので、比べると、生きている部品を古い wrapper と取り違える。
    """
    for base in kind.__mro__:
        if base.__module__.startswith(_BINDINGS) and hasattr(base, "staticMetaObject"):
            return base
    return None


def _as_derived(obj: Any, static: str) -> Any:
    """``obj`` の型が今の部品の基底でしかなければ、PyQt が知る一番下の型にする。

    前の部品が ``QDialog``、今の部品が ``QMessageBox`` のとき。作っている途中に包まれた、
    生きている部品の wrapper も同じ形になる。見分けられないので、元の wrapper は消さずに
    （持っている人がいる）別の wrapper を足し、次も同じものを返すように元の方へ覚える。
    """
    try:
        actual = obj.metaObject().className()
    except UnicodeDecodeError:  # Python のクラス。wrapper は作ったときのもの
        return obj
    if actual == static:
        return obj
    kind = _derived_kind(type(obj), _names_below(obj.metaObject(), static))
    if kind is None:
        return obj
    kept = getattr(obj, "_qpuppeteer_real", None)
    if type(kept) is not kind:
        from qgis.PyQt import sip

        kept = sip.cast(obj, kind)
        obj._qpuppeteer_real = kept
    return kept


def _names_below(meta: Any, static: str) -> tuple[str, ...]:
    """``meta`` の系譜のうち ``static`` より下のクラスの名前（下から）。"""
    names = []
    while meta is not None:
        name = meta.className()
        if name == static:
            break
        names.append(name)
        meta = meta.superClass()
    return tuple(names)


@lru_cache(maxsize=4096)
def _derived_kind(kind: type, names: tuple[str, ...]) -> Any:
    """``names`` のうち、``kind`` の下位にある最初の PyQt のクラス。無ければ None。

    QGIS のクラスは見ない。QGIS の部品は、PyQt が基底の型（``QWidget`` など）で包むのが
    ふつうのことがある。
    """
    known = _pyqt_subclasses(kind)
    return next((known[name] for name in names if name in known), None)


@lru_cache(maxsize=512)
def _pyqt_subclasses(kind: type) -> dict[str, type]:
    found: dict[str, type] = {}
    todo = list(type.__subclasses__(kind))
    while todo:
        sub = todo.pop()
        if sub.__module__.startswith(("PyQt5.", "PyQt6.")):
            found[sub.__name__] = sub
            todo += type.__subclasses__(sub)
    return found


@contextmanager
def watching(obj: Any) -> Iterator[list[bool]]:
    """この間に ``obj`` が消えたか（``[True]`` になる）。

    C++ が作った部品は、消えても wrapper が気付かず、触ると落ちるので ``destroyed`` で見る。
    """
    from qgis.PyQt.QtCore import QObject

    gone = [False]
    connection = obj.destroyed.connect(lambda *_: gone.__setitem__(0, True))
    try:
        yield gone
    finally:
        if not gone[0]:
            QObject.disconnect(connection)


def children(parent: Any, kind: Any, name: str = "") -> list[Any]:
    """``parent`` の下にある ``kind`` の部品。``findChildren(kind, name)`` の安全な形。"""
    from qgis.PyQt.QtCore import QObject

    # kind で絞ると、別の型で返る部品を見落とすので、全部を包み直してから選ぶ
    found = map(real, parent.findChildren(QObject, name or None))
    return [child for child in found if isinstance(child, kind)]
