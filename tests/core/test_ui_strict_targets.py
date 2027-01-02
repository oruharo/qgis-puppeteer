"""その場の widget を探す側と自動の答えが、書き間違いや曖昧な指定で別の物に当たらないこと。

実 Qt widget を作るので、``qgis.PyQt`` が import できる環境（``scripts/qt_tests.py``）で
だけ走る。無ければ全件 skip。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QtWidgets = pytest.importorskip("qgis.PyQt.QtWidgets")
QtCore = pytest.importorskip("qgis.PyQt.QtCore")

from qgis_puppeteer.qgis_tools import dialog_handler_tools  # noqa: E402
from qgis_puppeteer.qgis_tools.ui import (  # noqa: E402
    check_actionability,
    click_widget,
    find_widget,
    select,
    set_value,
    snapshot_ui,
)
from qgis_puppeteer.qgis_tools.ui.describe import describe_widget  # noqa: E402
from qgis_puppeteer.waiting import count_from_check, count_selector, evaluate_check  # noqa: E402

QApplication = QtWidgets.QApplication


@pytest.fixture(scope="module")
def app() -> Any:
    return QApplication.instance() or QApplication([])


@pytest.fixture
def dialog(app: Any) -> Iterator[Any]:
    window = QtWidgets.QDialog()
    window.setObjectName("host")
    window.setWindowTitle("Delete?")
    window.setLayout(QtWidgets.QVBoxLayout())
    window.show()
    QApplication.processEvents()
    try:
        yield window
    finally:
        window.close()
        window.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        app.processEvents()
        QApplication.setActiveWindow(None)


def _add(dialog: Any, widget: Any, name: str = "w") -> Any:
    widget.setObjectName(name)
    dialog.layout().addWidget(widget)
    QApplication.processEvents()
    return widget


def _sel(**keys: Any) -> dict:
    return {"root_object_name": "host", **keys}


def _count(selector: dict) -> int:
    return count_from_check(check_actionability(count_selector(selector)))


# ------------------------------------------------------------
# 書き間違い
# ------------------------------------------------------------


@pytest.mark.parametrize("bad", [{"objectName": "w"}, {"scope": "modl"}, {"text_re": "("}])
def test_a_selector_mistake_is_refused_everywhere(dialog: Any, bad: dict) -> None:
    button = _add(dialog, QtWidgets.QPushButton("OK"))
    clicked: list[bool] = []
    button.clicked.connect(lambda: clicked.append(True))

    result = click_widget({**_sel(index=0), **bad})
    assert (result["success"], result["error"]) == (False, "invalid_selector")
    assert result["message"]
    assert clicked == []
    chained = {"object_name": "w", "_scope_chain": [_sel(object_name="host"), bad]}
    _, diagnostics = find_widget(chained)
    assert diagnostics["reason"] == "invalid_selector"
    check = check_actionability(bad)
    assert (check["success"], check["error"], check["exists"]) == (False, "invalid_selector", False)


def test_a_predicate_mistake_is_refused() -> None:
    dialog_handler_tools.get_registry().clear()
    result = dialog_handler_tools.register_dialog_handler(
        {"name": "h", "predicate": {"window_title": "x"}, "action": "button", "button": "Yes"}
    )
    assert (result["success"], result["error"]) == (False, "invalid_selector")
    assert dialog_handler_tools.list_dialog_handlers({})["handlers"] == []


@pytest.mark.parametrize("cell", [{"row": 1, "col": 1}, {"text": "b", "colum": "name"}])
def test_an_unknown_cell_key_is_refused(dialog: Any, cell: dict) -> None:
    table = _add(dialog, QtWidgets.QTableWidget(2, 2))
    table.setItem(1, 1, QtWidgets.QTableWidgetItem("b"))
    for result in (
        click_widget(_sel(object_name="w"), cell=cell),
        select(_sel(object_name="w"), cell),
    ):
        assert (result["success"], result["error"]) == (False, "invalid_value")
        assert "unknown keys" in result["message"]


# ------------------------------------------------------------
# チェックの状態
# ------------------------------------------------------------


def test_only_checkable_widgets_report_a_check_state(dialog: Any) -> None:
    box = QtWidgets.QGroupBox("Options")
    assert "checked" not in describe_widget(box, 0, True)
    box.setCheckable(True)
    assert describe_widget(box, 0, True)["checked"] is True
    box.setChecked(False)
    assert describe_widget(box, 0, True)["checked"] is False

    class Switch(QtWidgets.QAbstractButton):
        def paintEvent(self, event: Any) -> None:  # noqa: N802 - Qt の名前
            del event

    switch = Switch()
    assert "checked" not in describe_widget(switch, 0, True)
    switch.setCheckable(True)
    switch.setChecked(True)
    assert describe_widget(switch, 0, True)["checked"] is True


# ------------------------------------------------------------
# 数えるときの QAction、探す場所が無いとき
# ------------------------------------------------------------


def test_counting_by_title_label_or_placeholder_leaves_actions_out(dialog: Any) -> None:
    for i in range(5):
        dialog.addAction(QtWidgets.QAction(f"action {i}", dialog))

    assert _count(_sel(title="Delete?")) == 1
    for key in ("title", "label", "placeholder"):
        assert _count(_sel(**{key: "none"})) == 0
    # QAction だと分かる指定なら、今まで通り数える
    assert _count(_sel(text="action 3")) == 1
    assert _count(_sel(**{"class": "QAction"})) == 5


def test_an_inactive_qgis_is_told_apart_from_a_closed_window(dialog: Any) -> None:
    _add(dialog, QtWidgets.QLabel("busy"), "spinner")
    QApplication.setActiveWindow(None)
    QApplication.processEvents()
    if QApplication.activeWindow() is not None:
        pytest.skip("this platform keeps a window active")

    visible = check_actionability({"object_name": "spinner"})
    assert visible["diagnostics"]["reason"] == "no_root_widget"
    assert evaluate_check("hidden", visible) is False
    assert _count({"object_name": "spinner"}) == 1
    assert evaluate_check("hidden", check_actionability({"object_name": "closed"})) is True
    chained = {"object_name": "spinner", "_scope_chain": [{"object_name": "host"}]}
    assert evaluate_check("hidden", check_actionability(chained)) is False


# ------------------------------------------------------------
# ラベルから欄
# ------------------------------------------------------------


def test_labels_find_fields_that_cpp_made(app: Any) -> None:
    """C++ が作った部品は、Python の参照が無いと wrapper が捨てられて番地が変わる。

    ``QFontDialog`` は中の部品を全部 C++ で作り、ラベルに buddy を付けている。
    """
    fonts = QtWidgets.QFontDialog()
    fonts.setOption(QtWidgets.QFontDialog.FontDialogOption.DontUseNativeDialog, True)
    fonts.setObjectName("fonts")
    fonts.show()
    app.processEvents()
    try:
        # 部品の参照は残さない（残すと wrapper が捨てられず、確かめにならない）
        texts = [
            label.text()
            for label in fonts.findChildren(QtWidgets.QLabel)
            if label.buddy() is not None and label.isVisible() and label.buddy().isVisible()
        ]
        assert len(texts) > 1
        for text in texts:
            found, _ = find_widget({"root_object_name": "fonts", "label": text})
            assert found is not None, text
            labels = [x for x in fonts.findChildren(QtWidgets.QLabel) if x.text() == text]
            assert any(label.buddy() is found for label in labels), text

        labelled: list[str] = []

        def walk(node: dict) -> None:
            if "label" in node:
                labelled.append(node["label"])
            for child in node.get("children", ()):
                walk(child)

        for root in snapshot_ui()["visible_dialogs"]:
            if root["object_name"] == "fonts":
                walk(root)
        assert sorted(labelled) == sorted(texts)
    finally:
        fonts.close()
        fonts.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        app.processEvents()


# ------------------------------------------------------------
# 同じ文字の項目
# ------------------------------------------------------------


@pytest.mark.parametrize("operation", [select, set_value])
def test_duplicate_combo_items_are_ambiguous(dialog: Any, operation: Any) -> None:
    combo = _add(dialog, QtWidgets.QComboBox())
    combo.addItems(["roads", "rivers", "roads"])
    combo.setCurrentIndex(1)

    result = operation(_sel(object_name="w"), "roads")
    assert (result["success"], result["error"]) == (False, "item_ambiguous")
    assert result["candidates"] == [{"index": 0, "text": "roads"}, {"index": 2, "text": "roads"}]
    assert combo.currentIndex() == 1

    assert operation(_sel(object_name="w"), 2)["success"] is True
    assert combo.currentIndex() == 2
    assert operation(_sel(object_name="w"), "rivers")["success"] is True


def test_a_combo_item_chosen_by_number_is_read_back_by_number(dialog: Any) -> None:
    """アプリが同じ文字の別の項目に戻したら、文字が同じでも成功にしない。"""
    combo = _add(dialog, QtWidgets.QComboBox())
    combo.addItems(["roads", "roads"])
    combo.currentIndexChanged.connect(lambda _i: combo.setCurrentIndex(0))

    result = set_value(_sel(object_name="w"), 1)
    assert (result["success"], result["error"]) == (False, "value_not_applied")
    assert result["index_after"] == 0


@pytest.mark.parametrize("operation", [select, set_value])
def test_duplicate_tabs_are_ambiguous(dialog: Any, operation: Any) -> None:
    dialog.resize(600, 300)  # 狭いと、端のタブがスクロールの矢印に隠れて押せない
    tabs = _add(dialog, QtWidgets.QTabWidget())
    for name in ("Style", "Labels", "Style"):
        tabs.addTab(QtWidgets.QWidget(), name)
    tabs.setCurrentIndex(1)

    result = operation(_sel(object_name="w"), "Style")
    assert (result["success"], result["error"]) == (False, "item_ambiguous")
    assert [c["index"] for c in result["candidates"]] == [0, 2]
    assert tabs.currentIndex() == 1
    assert operation(_sel(object_name="w"), 2)["success"] is True
    assert tabs.currentIndex() == 2


# ------------------------------------------------------------
# dialog handler のボタンと、窓の印
# ------------------------------------------------------------


def _button_box(dialog: Any) -> tuple[Any, list[bool]]:
    box = _add(
        dialog, QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok), "box"
    )
    ok = box.button(QtWidgets.QDialogButtonBox.StandardButton.Ok)
    clicked: list[bool] = []
    ok.clicked.connect(lambda: clicked.append(True))
    return ok, clicked


@pytest.mark.parametrize("name", ["Ok", "text"])
def test_a_button_nobody_can_press_is_a_failure(dialog: Any, name: str) -> None:
    ok, clicked = _button_box(dialog)
    button = ok.text() if name == "text" else name

    ok.setEnabled(False)
    result = dialog_handler_tools._click_button(dialog, button)
    assert (result["success"], result["error"]) == (False, "widget_disabled")
    ok.setEnabled(True)
    ok.hide()
    result = dialog_handler_tools._click_button(dialog, button)
    assert (result["success"], result["error"]) == (False, "widget_not_visible")
    assert clicked == []

    ok.show()
    assert dialog_handler_tools._click_button(dialog, button) == {"success": True}
    assert clicked == [True]


def test_window_keys_are_unique_and_only_open_windows_are_listed(dialog: Any) -> None:
    other = QtWidgets.QDialog()
    try:
        key = dialog_handler_tools._modal_key(dialog)
        other_key = dialog_handler_tools._modal_key(other)
        assert key != other_key
        assert dialog_handler_tools._modal_key(dialog) == key
        assert key in dialog_handler_tools._open_keys()
        assert other_key not in dialog_handler_tools._open_keys()  # 開いていない
    finally:
        other.deleteLater()
