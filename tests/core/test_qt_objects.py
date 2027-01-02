"""古い wrapper を見分けて包み直す（偽の sip）。本物の Qt は ``..._integration`` の方。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from tests.core._fake_qgis import fake_qgis

# Qt のクラスの系譜（下 → 上）
_BASES = {
    "QPushButton": "QAbstractButton",
    "QAbstractButton": "QWidget",
    "QLabel": "QWidget",
    "QMessageBox": "QDialog",
    "QDialog": "QWidget",
    "HostPanel": "QPushButton",  # C++ のプラグインのクラス。PyQt は知らない
    "QWidget": None,
}


class _Meta:
    def __init__(self, name: str) -> None:
        self._name = name

    def className(self) -> str:  # noqa: N802
        if not self._name.isascii():
            raise UnicodeDecodeError("ascii", b"\xe8", 0, 1, "ordinal not in range(128)")
        return self._name

    def superClass(self) -> _Meta | None:  # noqa: N802
        base = _BASES[self._name]
        return None if base is None else _Meta(base)


class _Place:
    """C++ の番地。``actual`` が今ある部品の型、``wrappers`` が sip の表（先頭が先に返る）。"""

    def __init__(self, actual: str) -> None:
        self.actual, self.wrappers = actual, []  # type: ignore[var-annotated]

    def stale(self, kind: type) -> Any:
        self.wrappers.append(kind(self))
        return self.wrappers[-1]


class QWidget:
    staticMetaObject = _Meta("QWidget")  # noqa: N815
    __module__ = "PyQt5.QtWidgets"

    def __init__(self, place: _Place, *, by_python: bool = False) -> None:
        self.place, self.by_python, self.deleted = place, by_python, False

    def inherits(self, name: str) -> bool:
        meta: _Meta | None = _Meta(self.place.actual)
        while meta is not None and meta._name != name:
            meta = meta.superClass()
        return meta is not None

    def metaObject(self) -> _Meta:  # noqa: N802
        return _Meta(self.place.actual)


def _kind(name: str, base: type) -> type:
    meta = {"staticMetaObject": _Meta(name), "__module__": "PyQt5.QtWidgets"}
    return type(name, (base,), meta)


AbstractButton = _kind("QAbstractButton", QWidget)
Button = _kind("QPushButton", AbstractButton)
Label = _kind("QLabel", QWidget)
Dialog = _kind("QDialog", QWidget)
MessageBox = _kind("QMessageBox", Dialog)
KINDS = {k.__name__: k for k in (QWidget, AbstractButton, Button, Label, Dialog, MessageBox)}


def _set_deleted(wrapper: Any) -> None:
    wrapper.deleted = True
    wrapper.place.wrappers.remove(wrapper)


def _wrap(place: _Place, _base: Any) -> Any:
    return place.wrappers[0] if place.wrappers else KINDS[place.actual](place)


def _cast(wrapper: Any, kind: type) -> Any:
    assert issubclass(kind, type(wrapper))
    return kind(wrapper.place)


FAKES = {
    "qgis.PyQt": {
        "sip": SimpleNamespace(
            ispycreated=lambda w: w.by_python,
            unwrapinstance=lambda w: w.place,
            setdeleted=_set_deleted,
            wrapinstance=_wrap,
            cast=_cast,
        )
    },
    "qgis.PyQt.QtCore": {"QObject": object},
}


def test_only_a_stale_wrapper_is_replaced() -> None:
    with fake_qgis(FAKES) as load:
        real = load("qt_objects").real
        fresh, by_python = Button(_Place("QPushButton")), Button(_Place("Mine"), by_python=True)
        assert real(None) is None
        assert real(fresh) is fresh
        assert real(by_python) is by_python
        assert not by_python.deleted
        stale = _Place("QLabel").stale(Button)
        assert type(real(stale)) is Label
        assert stale.deleted


def test_every_stale_wrapper_of_one_address_is_passed_over() -> None:
    place = _Place("QLabel")
    first = place.stale(Button)
    place.stale(Dialog)
    with fake_qgis(FAKES) as load:
        assert type(load("qt_objects").real(first)) is Label


def test_a_base_class_wrapper_gets_the_class_of_today_and_stays_usable() -> None:
    with fake_qgis(FAKES) as load:
        real = load("qt_objects").real
        held = _Place("QMessageBox").stale(Dialog)
        box = real(held)
        assert type(box) is MessageBox
        assert real(held) is box  # 同じ部品は、次も同じもの（is や id() で比べる）
        assert not held.deleted  # 生きている部品を持っている人がいるかもしれない
        # 別の部品がその番地にできたら、覚えたものは使わない
        held.place.actual = "QDialog"
        assert real(held) is held


def test_a_class_pyqt_does_not_know_is_wrapped_as_its_nearest_base() -> None:
    with fake_qgis(FAKES) as load:
        real = load("qt_objects").real
        good = Button(_Place("HostPanel"))
        assert real(good) is good
        assert type(real(_Place("HostPanel").stale(QWidget))) is Button


def test_a_python_class_with_a_japanese_name_does_not_stop_the_search() -> None:
    panel = Dialog(_Place("設定パネル"), by_python=True)
    panel.staticMetaObject = _Meta("設定パネル")
    button = Button(_Place("QPushButton"))
    parent = SimpleNamespace(findChildren=lambda _kind, _name: [panel, button])
    with fake_qgis(FAKES) as load:
        assert load("qt_objects").children(parent, Button) == [button]


def test_children_are_chosen_by_what_they_are_now() -> None:
    gone = [_Place("QLabel").stale(Button)]
    gone += [_Place("QPushButton").stale(kind) for kind in (Label, QWidget)]
    parent = SimpleNamespace(findChildren=lambda _kind, _name: gone)
    with fake_qgis(FAKES) as load:
        children = load("qt_objects").children
        assert [type(c) for c in children(parent, AbstractButton)] == [Button, Button]


def test_a_widget_whose_class_was_replaced_in_python_is_kept() -> None:
    """C++ が作った部品（``.ui`` の欄など）の ``__class__`` を、アプリが差し替えた形。"""

    class Mixin:
        pass

    with fake_qgis(FAKES) as load:
        real = load("qt_objects").real
        for name in ("MyButton", "設定ボタン"):  # PyQt は、Python のクラスにも自分の名前を付ける
            mine = type(name, (Mixin, Button), {"staticMetaObject": _Meta(name)})
            held = _Place("QPushButton").stale(mine)
            assert real(held) is held
            assert not held.deleted
            # 画面に出ている型のほうが新しくても、アプリが差し替えたものをそのまま返す
            held.place.actual = "HostPanel"
            assert real(held) is held
            # その部品が消えて、別の部品が同じ番地にできたら、古いものとして外す
            held.place.actual = "QLabel"
            assert type(real(held)) is Label
            assert held.deleted
