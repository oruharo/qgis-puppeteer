"""selector の部分一致・正規表現・role・attr のキーが、操作の解決（live）でも効く。

snapshot の解決（``record_matches_selector``）と同じ結果になること。実 Qt widget を
作るので、``qgis.PyQt`` が import できる環境（``scripts/qt_tests.py``）でだけ走る。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QtWidgets = pytest.importorskip("qgis.PyQt.QtWidgets")
QtCore = pytest.importorskip("qgis.PyQt.QtCore")
QtGui = pytest.importorskip("qgis.PyQt.QtGui")

from qgis_puppeteer.qgis_tools.ui import click_widget, find_widget  # noqa: E402
from qgis_puppeteer.qgis_tools.ui.describe import describe_widget  # noqa: E402
from qgis_puppeteer.qgis_tools.widget_role import widget_role  # noqa: E402

QApplication = QtWidgets.QApplication


@pytest.fixture(scope="module")
def app() -> Any:
    return QApplication.instance() or QApplication([])


@pytest.fixture
def dialog(app: Any) -> Iterator[Any]:
    dlg = QtWidgets.QDialog()
    dlg.setObjectName("keys")
    dlg.setWindowTitle("レイヤのプロパティ — 建物")
    layout = QtWidgets.QVBoxLayout(dlg)
    for name, text in (("save", "保存(&S)"), ("delete", "削除"), ("count", "項目 12 件")):
        button = QtWidgets.QPushButton(text, dlg)
        button.setObjectName(name)
        layout.addWidget(button)
    dlg.show()
    QApplication.processEvents()
    try:
        yield dlg
    finally:
        dlg.close()
        dlg.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        app.processEvents()


def _name(selector: dict) -> str | None:
    widget, _ = find_widget({"scope": "any", "root_object_name": "keys", **selector})
    return widget.objectName() if widget is not None else None


def test_text_contains_and_text_re_pick_one_widget(dialog: Any) -> None:
    assert _name({"class": "QPushButton", "text_contains": "保存"}) == "save"
    assert _name({"class": "QPushButton", "text_re": r"\d+ 件"}) == "count"
    assert _name({"class": "QPushButton", "text_contains": "無い"}) is None


def test_title_contains_matches_part_of_a_window_title(dialog: Any) -> None:
    """#35"""
    assert _name({"class": "QDialog", "title_contains": "プロパティ"}) == "keys"
    assert _name({"class": "QDialog", "title_contains": "属性"}) is None


def test_attr_and_role_narrow_the_match(dialog: Any) -> None:
    dialog.findChild(QtWidgets.QPushButton, "delete").setEnabled(False)
    assert _name({"class": "QPushButton", "text_contains": "削除", "attr": {"enabled": False}}) == (
        "delete"
    )
    assert _name({"class": "QPushButton", "text": "削除", "attr": {"enabled": True}}) is None


def test_role_picks_a_widget_and_is_in_the_snapshot(dialog: Any) -> None:
    edit = QtWidgets.QLineEdit(dialog)
    edit.setObjectName("name")

    assert _name({"role": "EditableText"}) == "name"
    assert _name({"role": "Button", "text_contains": "保存"}) == "save"
    assert _name({"role": "ComboBox"}) is None
    record = describe_widget(dialog, 1, True)
    assert record["role"] == "Dialog"
    assert [child["role"] for child in record["children"]] == ["Button"] * 3 + ["EditableText"]


def _checkable(cls: Any, *, exclusive: bool = False) -> Any:
    button = cls()
    button.setCheckable(True)
    button.setAutoExclusive(exclusive)
    return button


def _with_menu(cls: Any, popup_mode: str | None = None) -> Any:
    button = cls()
    button.setMenu(QtWidgets.QMenu(button))
    if popup_mode is not None:
        button.setPopupMode(getattr(QtWidgets.QToolButton.ToolButtonPopupMode, popup_mode))
    return button


# 期待値は、QGIS 3.34 の Qt の QAccessible::queryAccessibleInterface() が返した役割
@pytest.mark.parametrize(
    ("make", "expected"),
    [
        (lambda: QtWidgets.QPushButton(), "Button"),
        (lambda: QtWidgets.QToolButton(), "Button"),
        (lambda: _checkable(QtWidgets.QPushButton), "CheckBox"),
        (lambda: _checkable(QtWidgets.QPushButton, exclusive=True), "RadioButton"),
        (lambda: _checkable(QtWidgets.QToolButton, exclusive=True), "CheckBox"),
        (lambda: _with_menu(QtWidgets.QPushButton), "ButtonMenu"),
        (lambda: _with_menu(QtWidgets.QToolButton, "DelayedPopup"), "ButtonDropDown"),
        (lambda: _with_menu(QtWidgets.QToolButton, "InstantPopup"), "ButtonMenu"),
        (lambda: QtWidgets.QCheckBox(), "CheckBox"),
        (lambda: QtWidgets.QRadioButton(), "RadioButton"),
        (lambda: QtWidgets.QGroupBox(), "Grouping"),
        (lambda: _checkable_group_box(), "CheckBox"),
        (lambda: QtWidgets.QDateEdit(), "SpinBox"),
        (lambda: QtWidgets.QLabel("名前"), "StaticText"),
        (lambda: _picture_label(), "Graphic"),
        (lambda: _movie_label(), "Animation"),
        (lambda: QtWidgets.QTextBrowser(), "StaticText"),
        (lambda: QtWidgets.QTreeWidget(), "Tree"),
        (lambda: QtWidgets.QMessageBox(), "AlertMessage"),
        (lambda: QtWidgets.QFrame(), "Border"),
        # Qt で Client になる部品（基底の QFrame の役割を引き継がない）
        (lambda: QtWidgets.QScrollArea(), None),
        (lambda: QtWidgets.QHeaderView(QtCore.Qt.Orientation.Horizontal), None),
        (lambda: QtWidgets.QTabWidget(), None),
        (lambda: QtWidgets.QWidget(), None),
        (lambda: QtWidgets.QAction(), None),
    ],
)
def test_role_is_the_one_qt_reports(app: Any, make: Any, expected: str | None) -> None:
    assert widget_role(make()) == expected


def _picture_label() -> Any:
    label = QtWidgets.QLabel()
    label.setPixmap(QtGui.QPixmap(4, 4))
    return label


def _movie_label() -> Any:
    label = QtWidgets.QLabel()
    label.setMovie(QtGui.QMovie(label))
    return label


def _checkable_group_box() -> Any:
    box = QtWidgets.QGroupBox()
    box.setCheckable(True)
    return box


def test_role_of_a_python_subclass_and_of_a_spin_box_line_edit(app: Any) -> None:
    class MyEdit(QtWidgets.QLineEdit):
        pass

    spin = QtWidgets.QSpinBox()

    assert widget_role(MyEdit()) == "EditableText"
    # 中の入力欄は、Qt ではスピンボックスの一部
    assert widget_role(spin.findChild(QtWidgets.QLineEdit)) is None


def test_a_click_reaches_the_widget_matched_by_text_contains(dialog: Any) -> None:
    clicked: list[str] = []
    dialog.findChild(QtWidgets.QPushButton, "save").clicked.connect(lambda: clicked.append("s"))

    result = click_widget({"scope": "any", "class": "QPushButton", "text_contains": "保存"})

    assert result["success"] is True
    assert clicked == ["s"]


def test_title_is_only_the_title_a_person_sees(app: Any) -> None:
    """#37: 窓でない部品の windowTitle（Designer の既定の "Form" など）には当てない。"""
    main = QtWidgets.QMainWindow()
    main.setObjectName("titles")
    main.setWindowTitle("検索")
    central = QtWidgets.QWidget()
    central.setWindowTitle("検索")  # 埋め込んだ .ui の部品（人には見えない題名）
    layout = QtWidgets.QVBoxLayout(central)
    for _ in range(2):
        form = QtWidgets.QWidget()
        form.setWindowTitle("Form")
        layout.addWidget(form)
    box = QtWidgets.QGroupBox("条件")
    layout.addWidget(box)
    main.setCentralWidget(central)
    dock = QtWidgets.QDockWidget("凡例", main)
    main.addDockWidget(QtCore.Qt.DockWidgetArea.LeftDockWidgetArea, dock)
    main.show()
    QApplication.processEvents()
    try:

        def find(selector: dict) -> Any:
            widget, _ = find_widget({"scope": "any", "root_object_name": "titles", **selector})
            return widget

        assert find({"title": "検索"}) is main  # 中の部品の同じ題名には当たらない
        assert find({"title": "Form"}) is None
        assert find({"title_contains": "Fo"}) is None
        assert find({"title": "条件"}) is box  # 枠の題名
        assert find({"title": "凡例"}) is dock  # ドックしていても題名の帯に出る
        assert "title" not in describe_widget(central, 0, True)
        assert describe_widget(box, 0, True)["title"] == "条件"
    finally:
        main.close()
        main.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        app.processEvents()


def test_window_matches_only_windows(dialog: Any) -> None:
    """#38"""
    assert _name({"window": True}) == "keys"
    assert _name({"class": "QPushButton", "window": True}) is None
    assert _name({"object_name": "save", "window": False}) == "save"


def test_window_and_class_inherits_count_every_open_dialog(dialog: Any) -> None:
    """#38: どの窓も開いていない、を数える指定。窓の中の部品と、窓でない部品は数えない。"""
    child = QtWidgets.QMessageBox(dialog)  # 親のある窓（topLevelWidgets にも親の子にも出る）
    child.setObjectName("child")
    child.setModal(False)
    child.show()
    inner = QtWidgets.QDialog(dialog)  # QDialog だが窓でない（埋め込み）
    # コンストラクタのフラグが 0 だと QDialog は Qt::Dialog を足すので、あとで外す
    inner.setWindowFlags(QtCore.Qt.WindowType.Widget)
    inner.setObjectName("inner")
    assert not inner.isWindow()
    QApplication.processEvents()
    try:
        selector = {"scope": "any", "window": True, "class_inherits": "QDialog"}
        widget, diagnostics = find_widget(selector)
        assert widget is None
        assert diagnostics["reason"] == "selector_ambiguous"
        # 親のある窓を、トップレベルとしてと親の子としての 2 回は数えない
        assert diagnostics["match_count"] == 2
        assert {c["object_name"] for c in diagnostics["candidates"]} == {"keys", "child"}
    finally:
        child.close()
        child.deleteLater()


class _PythonDialog(QtWidgets.QDialog):
    pass


def test_class_inherits_matches_a_python_subclass_by_either_name(app: Any) -> None:
    """#38"""
    dlg = _PythonDialog()
    dlg.setObjectName("py")
    dlg.show()
    QApplication.processEvents()
    try:

        def find(selector: dict) -> Any:
            widget, _ = find_widget({"scope": "any", "root_object_name": "py", **selector})
            return widget

        assert find({"class_inherits": "_PythonDialog"}) is dlg
        assert find({"class_inherits": "QDialog", "window": True}) is dlg
        assert find({"class_inherits": "QMessageBox"}) is None
    finally:
        dlg.close()
        dlg.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        app.processEvents()


def test_class_inherits_sees_a_cpp_type_that_python_sees_as_its_base(dialog: Any) -> None:
    """#38: C++ だけの型（sip は基底の型で包む）は class では当たらず、class_inherits で当たる。

    QComboBox のポップアップの入れ物は Qt の内部の型 QComboBoxPrivateContainer で、
    Python からは QFrame に見える（QGIS の QgsAttributeDialog が QDialog に見えるのと同じ）。
    """
    combo = QtWidgets.QComboBox(dialog)
    container = combo.view().parentWidget()
    assert type(container).__name__ == "QFrame"
    assert _name({"class": "QComboBoxPrivateContainer"}) is None
    widget, _ = find_widget(
        {"scope": "any", "root_object_name": "keys", "class_inherits": "QComboBoxPrivateContainer"}
    )
    assert widget is container


def test_object_name_re_picks_a_widget_by_part_of_its_name(dialog: Any) -> None:
    """#39"""
    assert _name({"class": "QPushButton", "object_name_re": r"^del"}) == "delete"
    assert _name({"class": "QPushButton", "object_name_re": r"^nothing"}) is None


def test_text_and_text_contains_see_the_same_text(dialog: Any) -> None:
    """snapshot に出る文字と、``text`` / ``text_contains`` が見る文字は同じ。"""
    note, spin = QtWidgets.QPlainTextEdit("一行目\n二行目"), QtWidgets.QSpinBox()
    spin.setSuffix(" m")
    spin.setValue(5)
    for name, widget in (("note", note), ("spin", spin)):
        widget.setObjectName(name)
        dialog.layout().addWidget(widget)
    QApplication.processEvents()
    for name, whole, part in (("note", "一行目\n二行目", "二行"), ("spin", "5 m", "5 m")):
        widget = dialog.findChild(QtWidgets.QWidget, name)
        assert describe_widget(widget, 0, True)["text"] == whole
        # スピンボックスの中の欄も同じ文字を持つ
        keys = {"class": type(widget).__name__}
        assert _name({**keys, "text": whole}) == name
        assert _name({**keys, "text_contains": part}) == name


def test_a_label_outside_the_parent_locator_counts(dialog: Any) -> None:
    label, group = QtWidgets.QLabel("名前", dialog), QtWidgets.QGroupBox("枠", dialog)
    group.setObjectName("group")
    field = QtWidgets.QLineEdit(group)
    field.setObjectName("field")
    label.setBuddy(field)
    dialog.layout().addWidget(label)
    dialog.layout().addWidget(group)
    QApplication.processEvents()
    parent = {"scope": "any", "object_name": "group"}
    widget, _ = find_widget({"_scope_chain": [parent], "label": "名前"})
    assert widget is field


def test_menu_items_are_matched_by_their_state(app: Any) -> None:
    menu = QtWidgets.QMenu()
    try:
        for text, checked in (("表示", True), ("固定", False)):
            action = menu.addAction(text)
            action.setCheckable(True)
            action.setChecked(checked)
        menu.popup(QtCore.QPoint(0, 0))
        found, diagnostics = find_widget(
            {"scope": "popup", "class": "QAction", "attr": {"checked": True, "visible": True}}
        )
        assert found is not None, diagnostics
        assert found.text() == "表示"
    finally:
        menu.close()
