"""部品のアクセシビリティの役割（selector の ``role``）。

Qt は ``QAccessible`` で役割を返すが、PyQt5 にも PyQt6 にも ``QAccessible`` が無い。
Qt の部品の役割は、クラスの系譜と、ボタンのいくつかの状態だけで決まるので、同じ
決め方をここに持つ（Qt の qaccessiblewidgetfactory.cpp と、各部品の ``role()``）。
名前は ``QAccessible::Role`` の名前。
"""

from __future__ import annotations

from typing import Any

from qgis.PyQt.QtWidgets import QGroupBox, QPushButton, QToolButton, QWidget

# Qt のクラス名 → 役割。系譜を自分から基底へたどり、最初に載っているものを使う。
# 値が None のクラスは、Qt では Client（決まった役割の無い部品）になる。基底の役割を
# 引き継がせないために載せてある。
_ROLES: dict[str, str | None] = {
    # 入力
    "QLineEdit": "EditableText",
    "QTextEdit": "EditableText",
    "QPlainTextEdit": "EditableText",
    "QsciScintillaBase": "EditableText",
    "QComboBox": "ComboBox",
    "QAbstractSpinBox": "SpinBox",
    "QAbstractSlider": "Slider",
    "QDial": "Dial",
    "QScrollBar": "ScrollBar",
    # 表示
    "QLCDNumber": "StaticText",
    "QWebView": "Document",
    "QTextBrowser": "StaticText",
    "QProgressBar": "ProgressBar",
    # 一覧
    "QListView": "List",
    "QTreeView": "Tree",
    "QTableView": "Table",
    "QCalendarWidget": "Table",
    # 窓
    "QDialog": "Dialog",
    "QMessageBox": "AlertMessage",
    "QMainWindow": "Window",
    "QDockWidget": "Window",
    "QMdiSubWindow": "Window",
    # メニューと帯
    "QMenu": "PopupMenu",
    "QMenuBar": "MenuBar",
    "QToolBar": "ToolBar",
    "QStatusBar": "StatusBar",
    "QTabBar": "PageTabList",
    # 入れ物
    "QGroupBox": "Grouping",
    "QDialogButtonBox": "Grouping",
    "QStackedWidget": "LayeredPane",
    "QToolBox": "LayeredPane",
    "QMdiArea": "LayeredPane",
    "QSplitter": "Splitter",
    "QSplitterHandle": "Grip",
    "QSizeGrip": "Grip",
    "QRubberBand": "Border",
    "QFrame": "Border",
    "QAbstractScrollArea": None,
}


def widget_role(widget: Any) -> str | None:
    """部品の役割の名前（``"Button"`` / ``"EditableText"`` など）。

    決まった役割の無い部品（Qt では ``Client``）と、QAction など QWidget でない
    ものは None。
    """
    if not isinstance(widget, QWidget):
        return None
    meta = widget.metaObject()
    while meta is not None:
        name = meta.className()
        if name == "QToolButton":
            return _tool_button_role(widget)
        if isinstance(widget, QPushButton) and widget.menu() is not None:
            return "ButtonMenu"
        if name == "QAbstractButton":
            return _button_role(widget)
        if name == "QLabel":
            return _label_role(widget)
        if isinstance(widget, QGroupBox) and widget.isCheckable():
            return "CheckBox"
        # スピンボックスの中の入力欄は、Qt ではスピンボックスの一部として扱われる
        if name == "QLineEdit" and widget.objectName() == "qt_spinbox_lineedit":
            return None
        if name in _ROLES:
            return _ROLES[name]
        meta = meta.superClass()
    return None


def _label_role(label: Any) -> str:
    # 無いとき、PyQt5 は None、PyQt6 は空の QPixmap / QPicture
    for image in (label.pixmap(), label.picture()):
        if image is not None and not image.isNull():
            return "Graphic"
    return "StaticText" if label.movie() is None else "Animation"


def _button_role(button: Any) -> str:
    """見た目のクラスではなく、押したときの動きで決まる（Qt と同じ）。"""
    if not button.isCheckable():
        return "Button"
    return "RadioButton" if button.autoExclusive() else "CheckBox"


def _tool_button_role(button: Any) -> str:
    if button.menu() is None:
        return "CheckBox" if button.isCheckable() else "Button"
    if button.popupMode() == QToolButton.ToolButtonPopupMode.DelayedPopup:
        return "ButtonDropDown"
    return "ButtonMenu"
