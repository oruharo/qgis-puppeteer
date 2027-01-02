"""``qgis_tools.ui`` を Qt 無しで動かすための、小さな部品の木。

``fake_qgis`` に渡す代役。位置・重なり・親へ流れるイベントだけを Qt と同じ規則で真似る
（``QApplication::notify`` と ``QAbstractScrollArea::event``）。本物の Qt の動きは
``test_ui_*.py`` を ``scripts/qt_tests.py`` で流して確かめる。
"""

from __future__ import annotations

import enum
from types import SimpleNamespace
from typing import Any, ClassVar

from tests.core._fake_qgis import FakeSignal


class Point:
    def __init__(self, x: int = 0, y: int = 0) -> None:
        self._xy = (x, y)

    def x(self) -> int:
        return self._xy[0]

    def y(self) -> int:
        return self._xy[1]

    def moved(self, dx: int, dy: int) -> Point:
        return Point(self._xy[0] + dx, self._xy[1] + dy)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Point) and other._xy == self._xy

    __hash__ = None  # type: ignore[assignment]


class Rect:
    def __init__(self, x: int = 0, y: int = 0, w: int = 0, h: int = 0) -> None:
        self.x, self.y, self.w, self.h = x, y, w, h

    def center(self) -> Point:
        return Point(self.x + self.w // 2, self.y + self.h // 2)

    def contains(self, p: Point) -> bool:
        return self.x <= p.x() < self.x + self.w and self.y <= p.y() < self.y + self.h

    def isEmpty(self) -> bool:  # noqa: N802 - Qt の名前
        return self.w <= 0 or self.h <= 0

    def intersected(self, other: Rect) -> Rect:
        x, y = max(self.x, other.x), max(self.y, other.y)
        right = min(self.x + self.w, other.x + other.w)
        bottom = min(self.y + self.h, other.y + other.h)
        return Rect(x, y, right - x, bottom - y)


class Meta:
    def __init__(self, cls: type) -> None:
        self._cls = cls

    def className(self) -> str:  # noqa: N802 - Qt の名前
        return self._cls.__name__

    def superClass(self) -> Meta | None:  # noqa: N802 - Qt の名前
        base = self._cls.__bases__[0]
        return None if base is object else Meta(base)


class QObject:
    def __init__(self, parent: Any = None, name: str = "") -> None:
        self._name, self._parent, self._children = name, parent, []
        self.destroyed = FakeSignal()
        if parent is not None:
            parent._children.append(self)

    def objectName(self) -> str:  # noqa: N802 - Qt の名前
        return self._name

    def parent(self) -> Any:
        return self._parent

    def children(self) -> list[Any]:
        return list(self._children)

    def metaObject(self) -> Meta:  # noqa: N802 - Qt の名前
        return Meta(type(self))

    def inherits(self, name: str) -> bool:
        return any(c.__name__ == name for c in type(self).__mro__)

    def findChildren(self, kind: type, name: str | None = None) -> list[Any]:  # noqa: N802
        found = []
        for child in self._children:
            if isinstance(child, kind) and name in (None, child._name):
                found.append(child)
            found += child.findChildren(kind, name)
        return found

    @staticmethod
    def disconnect(connection: tuple[FakeSignal, Any]) -> None:
        signal, slot = connection
        signal.disconnect(slot)


class QWidget(QObject):
    def __init__(
        self,
        parent: Any = None,
        name: str = "",
        rect: tuple[int, int, int, int] = (0, 0, 100, 100),
        *,
        visible: bool = True,
        takes: tuple[str, ...] = (),
    ) -> None:
        super().__init__(parent, name)
        self.x, self.y, self.w, self.h = rect
        self.shown, self.takes = visible, takes
        self.events: list[tuple[str, tuple[int, int]]] = []

    def geometry(self) -> Any:
        sizes = {"x": self.x, "y": self.y, "width": self.w, "height": self.h}
        return SimpleNamespace(**{name: lambda n=n: n for name, n in sizes.items()})

    def isWindow(self) -> bool:  # noqa: N802 - Qt の名前
        return self._parent is None or isinstance(self, QDialog)

    def window(self) -> Any:
        return self if self.isWindow() else self._parent.window()

    def windowTitle(self) -> str:  # noqa: N802 - Qt の名前
        return ""

    def windowType(self) -> Any:  # noqa: N802 - Qt の名前
        return None

    def parentWidget(self) -> Any:  # noqa: N802 - Qt の名前
        return self._parent

    def isVisible(self) -> bool:  # noqa: N802 - Qt の名前
        return self.shown and (self.isWindow() or self._parent.isVisible())

    def isEnabled(self) -> bool:  # noqa: N802 - Qt の名前
        return True

    def focusPolicy(self) -> int:  # noqa: N802 - Qt の名前
        return 1

    def focusWidget(self) -> Any:  # noqa: N802 - Qt の名前
        return None

    def setFocus(self, _reason: Any) -> None:  # noqa: N802 - Qt の名前
        pass

    def isAncestorOf(self, other: Any) -> bool:  # noqa: N802 - Qt の名前
        current = other._parent
        while current is not None:
            if current is self:
                return True
            current = current._parent
        return False

    def rect(self) -> Rect:
        return Rect(0, 0, self.w, self.h)

    def mapTo(self, ancestor: Any, pos: Point) -> Point:  # noqa: N802 - Qt の名前
        current = self
        while current is not ancestor:
            pos = pos.moved(current.x, current.y)
            current = current._parent
        return pos

    def mapFrom(self, ancestor: Any, pos: Point) -> Point:  # noqa: N802 - Qt の名前
        offset = self.mapTo(ancestor, Point())
        return pos.moved(-offset.x(), -offset.y())

    def mapToGlobal(self, pos: Point) -> Point:  # noqa: N802 - Qt の名前
        return self.mapTo(self.window(), pos)

    def mapFromGlobal(self, pos: Point) -> Point:  # noqa: N802 - Qt の名前
        return self.mapFrom(self.window(), pos)

    def childAt(self, pos: Point) -> Any:  # noqa: N802 - Qt の名前
        for child in reversed(self._children):
            if not isinstance(child, QWidget) or child.isWindow() or not child.shown:
                continue
            local = pos.moved(-child.x, -child.y)
            if child.rect().contains(local):
                return child.childAt(local) or child
        return None

    def handle(self, event: Any, pos: Point) -> bool:
        """受け取ったら True。``takes`` に種類があれば受け取る。"""
        self.events.append((event.kind, (pos.x(), pos.y())))
        return event.kind in self.takes


class QDialog(QWidget):
    pass


class QAbstractScrollArea(QWidget):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._viewport = QWidget(self, "viewport", (0, 0, self.w, self.h))

    def viewport(self) -> QWidget:
        return self._viewport

    def handle(self, event: Any, pos: Point) -> bool:
        """本体に来たマウスのイベントは受け取らない（``QAbstractScrollArea::event``）。"""
        self.events.append((f"frame {event.kind}", (pos.x(), pos.y())))
        return False


class QScrollArea(QAbstractScrollArea):
    """中身を縦にだけ動かす。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._widget = QWidget(self._viewport, "contents", (0, 0, self.w, 1000))

    def widget(self) -> QWidget:
        return self._widget

    def ensureWidgetVisible(self, child: QWidget) -> None:  # noqa: N802 - Qt の名前
        if self._widget.isAncestorOf(child):
            self.ensureVisible(0, child.mapTo(self._widget, child.rect().center()).y())

    def ensureVisible(self, _x: int, y: int) -> None:  # noqa: N802 - Qt の名前
        if not 0 <= y + self._widget.y < self.h:
            self._widget.y = self.h // 2 - y


class QGroupBox(QWidget):
    """チェックの印は左上の 10x10。"""

    checkable = False
    checked = False

    def title(self) -> str:
        return "Group"

    def alignment(self) -> int:
        return 1

    def isFlat(self) -> bool:  # noqa: N802 - Qt の名前
        return False

    def isCheckable(self) -> bool:  # noqa: N802 - Qt の名前
        return self.checkable

    def isChecked(self) -> bool:  # noqa: N802 - Qt の名前
        return self.checked

    def setChecked(self, checked: bool) -> None:  # noqa: N802 - Qt の名前
        self.checked = checked

    def style(self) -> Any:
        return self

    def subControlRect(self, *_args: Any) -> Rect:  # noqa: N802 - QStyle の名前
        return Rect(0, 0, 10, 10)

    def hitTestComplexControl(self, *_args: Any) -> Any:  # noqa: N802 - QStyle の名前
        return QStyle.SubControl.SC_GroupBoxCheckBox

    def handle(self, event: Any, pos: Point) -> bool:
        super().handle(event, pos)
        on_check = self.checkable and Rect(0, 0, 10, 10).contains(pos)
        if on_check and event.kind == "release":
            self.checked = not self.checked
        return on_check


class QAction(QObject):
    def __init__(self, parent: Any = None, text: str = "", menu: Any = None) -> None:
        super().__init__(parent)
        self._text, self._menu, self.hosts, self.triggered = text, menu, [], 0

    def text(self) -> str:
        return self._text

    def menu(self) -> Any:
        return self._menu

    def isVisible(self) -> bool:  # noqa: N802 - Qt の名前
        return True

    def isEnabled(self) -> bool:  # noqa: N802 - Qt の名前
        return True

    def isSeparator(self) -> bool:  # noqa: N802 - Qt の名前
        return False

    def associatedObjects(self) -> list[Any]:  # noqa: N802 - Qt の名前
        return list(self.hosts)

    def trigger(self) -> None:
        self.triggered += 1


class QMenu(QWidget):
    def title(self) -> str:
        return ""

    def actions(self) -> list[QAction]:
        return []


class QMenuBar(QWidget):
    """項目は左から幅 20 ずつ。``room`` は、帯に入る項目の数。"""

    room = 99

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.items: list[QAction] = []

    def add(self, action: QAction) -> QAction:
        action.hosts.append(self)
        self.items.append(action)
        return action

    def actionGeometry(self, action: QAction) -> Rect:  # noqa: N802 - Qt の名前
        place = self.items.index(action)
        return Rect(place * 20, 0, 20, self.h) if place < self.room else Rect()

    def actionAt(self, pos: Point) -> QAction | None:  # noqa: N802 - Qt の名前
        place = pos.x() // 20
        return self.items[place] if place < len(self.items) else None

    def handle(self, event: Any, pos: Point) -> bool:
        super().handle(event, pos)
        action = self.actionAt(pos)
        if event.kind == "press" and action is not None and action.menu() is not None:
            action.menu().shown = not action.menu().shown
        return True


class QAbstractButton(QWidget):
    clicks = 0

    def text(self) -> str:
        return ""

    def isCheckable(self) -> bool:  # noqa: N802 - Qt の名前
        return False

    def click(self) -> None:
        self.clicks += 1


class QToolButton(QAbstractButton):
    class ToolButtonPopupMode(enum.Enum):
        DelayedPopup = 0
        MenuButtonPopup = 1
        InstantPopup = 2

    mode = ToolButtonPopupMode.MenuButtonPopup
    menus = 0

    def menu(self) -> Any:
        return None

    def popupMode(self) -> Any:  # noqa: N802 - Qt の名前
        return self.mode

    def showMenu(self) -> None:  # noqa: N802 - Qt の名前
        self.menus += 1


class QLineEdit(QWidget):
    class EchoMode(enum.Enum):
        Normal = 0
        Password = 2

    def __init__(self, *args: Any, text: str = "", **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._text = text

    def text(self) -> str:
        return self._text

    def echoMode(self) -> Any:  # noqa: N802 - Qt の名前
        return self.EchoMode.Normal

    def setProperty(self, name: str, value: Any) -> None:  # noqa: N802 - Qt の名前
        self.__dict__.setdefault("properties", {})[name] = value

    def property(self, name: str) -> Any:
        return self.__dict__.get("properties", {}).get(name)

    def placeholderText(self) -> str:  # noqa: N802 - Qt の名前
        return ""

    def isReadOnly(self) -> bool:  # noqa: N802 - Qt の名前
        return False


class QPlainTextEdit(QAbstractScrollArea):
    content = ""

    def toPlainText(self) -> str:  # noqa: N802 - Qt の名前
        return self.content

    def isReadOnly(self) -> bool:  # noqa: N802 - Qt の名前
        return False


class QTabWidget(QWidget):
    """``tabs`` は（文字, 有効か）の並び。"""

    tabs: ClassVar[list[tuple[str, bool]]] = [("one", True), ("two", False)]
    current = 0

    def count(self) -> int:
        return len(self.tabs)

    def tabText(self, i: int) -> str:  # noqa: N802 - Qt の名前
        return self.tabs[i][0]

    def isTabEnabled(self, i: int) -> bool:  # noqa: N802 - Qt の名前
        return self.tabs[i][1]

    def currentIndex(self) -> int:  # noqa: N802 - Qt の名前
        return self.current

    def setCurrentIndex(self, i: int) -> None:  # noqa: N802 - Qt の名前
        self.current = i


class QStyle:
    class SubControl(enum.IntFlag):
        SC_GroupBoxCheckBox = 1
        SC_GroupBoxLabel = 2
        SC_GroupBoxFrame = 8

    class StateFlag(enum.IntFlag):
        State_On = 1
        State_Off = 2

    class ComplexControl(enum.Enum):
        CC_GroupBox = 1


class QStyleOptionGroupBox:
    state = 0

    def initFrom(self, _widget: Any) -> None:  # noqa: N802 - Qt の名前
        pass


class QEvent:
    class Type(enum.Enum):
        MouseButtonPress = "press"
        MouseButtonRelease = "release"
        MouseButtonDblClick = "double"


class _Event:
    def __init__(self, kind: str, pos: Point) -> None:
        self.kind, self.pos, self._accepted = kind, pos, True

    def isAccepted(self) -> bool:  # noqa: N802 - Qt の名前
        return self._accepted


def mouse_event(kind: Any, pos: Point, *_args: Any) -> _Event:
    return _Event(kind.value, pos)


class ContextMenuEvent(_Event):
    class Reason(enum.Enum):
        Mouse = 0

    def __init__(self, _reason: Any, pos: Point, *_args: Any) -> None:
        super().__init__("menu", pos)


class QApplication:
    tops: ClassVar[list[QWidget]] = []
    modal: ClassVar[Any] = None
    active: ClassVar[Any] = None
    effects: ClassVar[list[bool]] = []

    @classmethod
    def reset(cls) -> None:
        cls.tops, cls.modal, cls.active, cls.effects = [], None, None, []

    @classmethod
    def instance(cls) -> Any:
        return cls

    @classmethod
    def topLevelWidgets(cls) -> list[QWidget]:  # noqa: N802 - Qt の名前
        return list(cls.tops)

    @classmethod
    def activeModalWidget(cls) -> Any:  # noqa: N802 - Qt の名前
        return cls.modal

    @classmethod
    def activePopupWidget(cls) -> Any:  # noqa: N802 - Qt の名前
        return None

    @classmethod
    def activeWindow(cls) -> Any:  # noqa: N802 - Qt の名前
        return cls.active

    @classmethod
    def setActiveWindow(cls, window: Any) -> None:  # noqa: N802 - Qt の名前
        cls.active = window

    @classmethod
    def widgetAt(cls, _pos: Point) -> Any:  # noqa: N802 - Qt の名前
        return None  # 画面に出ていないので、窓の childAt に回る

    @classmethod
    def isEffectEnabled(cls, _effect: Any) -> bool:  # noqa: N802 - Qt の名前
        return True

    @classmethod
    def setEffectEnabled(cls, _effect: Any, on: bool) -> None:  # noqa: N802 - Qt の名前
        cls.effects.append(on)

    @classmethod
    def sendEvent(cls, target: QWidget, event: _Event) -> None:  # noqa: N802 - Qt の名前
        """受け取られなければ親へ流し、結果を元のイベントに書き戻す（``notify``）。"""
        current, pos = target, event.pos
        while True:
            event._accepted = current.handle(event, pos)
            if event._accepted or current.isWindow():
                return
            pos = pos.moved(current.x, current.y)
            current = current._parent


_PLAIN = {
    QWidget: "QMainWindow QLabel QDockWidget QMdiSubWindow QComboBox QAbstractSpinBox QToolBar "
    "QTabBar",
    QAbstractButton: "QPushButton QCheckBox QRadioButton",
    QAbstractScrollArea: "QAbstractItemView QTextEdit",
}


def fakes() -> dict[str, dict[str, Any]]:
    """``fake_qgis`` に渡す中身。"""
    widgets: dict[str, Any] = {
        cls.__name__: cls
        for cls in (
            QWidget,
            QDialog,
            QAbstractScrollArea,
            QScrollArea,
            QGroupBox,
            QAction,
            QMenu,
            QMenuBar,
            QAbstractButton,
            QToolButton,
            QLineEdit,
            QPlainTextEdit,
            QTabWidget,
            QStyle,
            QStyleOptionGroupBox,
            QApplication,
        )
    }
    for base, names in _PLAIN.items():
        widgets.update({name: type(name, (base,), {}) for name in names.split()})
    view = widgets["QAbstractItemView"]
    for name in ("QListView", "QTableView", "QTreeView", "QHeaderView"):
        widgets[name] = type(name, (view,), {})
    widgets["QListWidget"] = type("QListWidget", (widgets["QListView"],), {})
    spin = widgets["QAbstractSpinBox"]
    for name in ("QSpinBox", "QDoubleSpinBox", "QDateTimeEdit"):
        widgets[name] = type(name, (spin,), {})
    for name in ("QDateEdit", "QTimeEdit"):
        widgets[name] = type(name, (widgets["QDateTimeEdit"],), {})
    return {
        "qgis": {"gui": SimpleNamespace()},  # Qt だけの環境と同じく、QGIS の部品は無い
        "qgis.PyQt.QtWidgets": widgets,
        "qgis.PyQt.QtCore": {"QEvent": QEvent, "QPointF": lambda p: p, "QObject": QObject},
        "qgis.PyQt.QtGui": {"QMouseEvent": mouse_event, "QContextMenuEvent": ContextMenuEvent},
    }
