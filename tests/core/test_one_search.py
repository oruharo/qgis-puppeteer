"""読み取り・確かめ・操作が、同じ 1 つの探し方で同じ部品に当たること（ADR-0009 D1）。

Locator と ``expect`` から、Worker の関数を通して、本物の Qt の部品まで動かす（間の通信だけ
省く）。見出しの番号は ADR-0009 の不具合の表。``qgis.PyQt`` が import できる環境
（``scripts/qt_tests.py``）でだけ走る。無ければ全件 skip。
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QtWidgets = pytest.importorskip("qgis.PyQt.QtWidgets")
QtCore = pytest.importorskip("qgis.PyQt.QtCore")
pytest_qgis_puppeteer = pytest.importorskip("pytest_qgis_puppeteer")

from qgis_puppeteer.qgis_tools import ui  # noqa: E402

E2EAutomationClient = pytest_qgis_puppeteer.E2EAutomationClient
SelectorAmbiguousError = pytest_qgis_puppeteer.SelectorAmbiguousError
expect = pytest_qgis_puppeteer.expect


class _DirectClient(E2EAutomationClient):
    """Hub を通さずに、Worker の関数をその場で呼ぶ。引数と結果は JSON を通す。"""

    def call(
        self,
        command: str,
        params: dict[str, Any] | None = None,
        *,
        instance: str | None = None,
        timeout_s: float | None = None,
    ) -> Any:
        del instance, timeout_s
        sent: dict[str, Any] = json.loads(json.dumps(params or {}))
        function = getattr(ui, command.removeprefix("qgis_"))
        if command == "qgis_read_rows":
            result = function(sent)
        elif "selector" in sent:
            result = function(sent.pop("selector"), **sent)
        else:
            result = function(**sent)
        QtWidgets.QApplication.processEvents()
        return json.loads(json.dumps(result))


@pytest.fixture(scope="module")
def app() -> Any:
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def qgis() -> Any:
    return _DirectClient()


@pytest.fixture
def window(app: Any) -> Iterator[Callable[..., Any]]:
    """``window(名前)`` で、縦に部品を並べる窓を開く。終わったら全部消す。"""
    opened: list[Any] = []

    def make(name: str, kind: Any = QtWidgets.QDialog, *, shown: bool = True) -> Any:
        top = kind()
        top.setObjectName(name)
        QtWidgets.QVBoxLayout(top)
        opened.append(top)
        if shown:
            top.show()
            top.activateWindow()
        app.processEvents()
        return top

    yield make
    for top in opened:
        top.close()
        top.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
    app.processEvents()


def _add(parent: Any, widget: Any, name: str) -> Any:
    widget.setObjectName(name)
    parent.layout().addWidget(widget)
    QtWidgets.QApplication.processEvents()
    return widget


def _panel(parent: Any, name: str, text: str) -> Any:
    """``name`` の枠と、その中のラベル ``inside``。"""
    panel = _add(parent, QtWidgets.QFrame(), name)
    QtWidgets.QVBoxLayout(panel)
    _add(panel, QtWidgets.QLabel(text), "inside")
    return panel


# ------------------------------------------------------------
# 読んだ部品と、操作する部品が同じ
# ------------------------------------------------------------


def test_h3_index_counts_the_same_way_for_reading_and_clicking(qgis: Any, window: Any) -> None:
    host = window("host")
    pressed: list[str] = []
    for text in ("hidden", "first", "second"):
        button = _add(host, QtWidgets.QPushButton(text), "b")
        button.clicked.connect(lambda _checked=False, t=text: pressed.append(t))
        button.setVisible(text != "hidden")

    target = qgis.locator({"root_object_name": "host", "object_name": "b", "index": 1})
    target.click()
    assert target.get_text() == "first"
    assert pressed == ["first"]
    expect(target, timeout_s=0).to_have_text("first")


def test_h7_a_deep_widget_is_read(qgis: Any, window: Any) -> None:
    parent = window("host")
    for _ in range(12):
        parent = _add(parent, QtWidgets.QFrame(), "")
        QtWidgets.QVBoxLayout(parent)
    _add(parent, QtWidgets.QLabel("found"), "deep")

    deep = qgis.locator({"root_object_name": "host", "object_name": "deep"})
    assert deep.get_text() == "found"
    with pytest.raises(TimeoutError):
        qgis.wait_for_widget({"object_name": "deep"}, visible=False, timeout_s=0)
    assert qgis.wait_for_widget({"object_name": "deep"}, timeout_s=0)["text"] == "found"


def test_m16_a_file_field_is_read(qgis: Any, window: Any) -> None:
    gui = pytest.importorskip("qgis.gui")
    _add(window("host"), gui.QgsFileWidget(), "file").setFilePath("C:/data/roads.gpkg")

    field = qgis.locator({"root_object_name": "host", "object_name": "file"})
    assert field.get_value() == "C:/data/roads.gpkg"


@pytest.mark.parametrize(
    ("make", "value", "text"),
    [
        (lambda: QtWidgets.QLineEdit("abc"), "abc", "abc"),
        (lambda: QtWidgets.QPlainTextEdit("a\nb"), "a\nb", "a\nb"),
        (lambda: QtWidgets.QLabel("abc"), "abc", "abc"),
        (lambda: QtWidgets.QPushButton("Go"), "Go", "Go"),
        (lambda: QtWidgets.QCheckBox("On"), False, "On"),
    ],
)
def test_values_keep_their_form(qgis: Any, window: Any, make: Any, value: Any, text: Any) -> None:
    _add(window("host"), make(), "w")
    target = qgis.locator({"root_object_name": "host", "object_name": "w"})
    assert (target.get_value(), target.get_text()) == (value, text)


def test_numbers_choices_and_rows_are_read(qgis: Any, window: Any) -> None:
    host = window("host")
    _add(host, QtWidgets.QSpinBox(), "spin").setValue(7)
    combo = _add(host, QtWidgets.QComboBox(), "combo")
    combo.addItems(["a", "b"])
    combo.setCurrentIndex(1)
    rows = _add(host, QtWidgets.QListWidget(), "rows")
    rows.addItems([str(i) for i in range(150)])

    def at(name: str) -> Any:
        return qgis.locator({"root_object_name": "host", "object_name": name})

    assert at("spin").get_value() == 7
    assert at("combo").get_value() == "b"
    expect(at("rows"), timeout_s=0).to_have_row_count(150)


def test_a2_the_window_named_in_the_selector_is_the_one_read(qgis: Any, window: Any) -> None:
    for name in ("one", "two"):
        _add(window(name), QtWidgets.QLabel(f"in {name}"), "status")

    status = qgis.locator({"root_object_name": "one", "object_name": "status"})
    assert status.get_text() == "in one"
    expect(status, timeout_s=0).to_have_text("in one")


def test_b26_a_window_that_is_not_a_dialog_is_read(qgis: Any, window: Any) -> None:
    _add(window("tool", QtWidgets.QWidget), QtWidgets.QLabel("ready"), "status")

    status = qgis.locator({"scope": "any", "object_name": "status"})
    assert status.get_text() == "ready"
    assert qgis.wait_for_widget({"object_name": "status"}, timeout_s=0)["text"] == "ready"
    others = qgis.snapshot_ui()["other_windows"]
    assert [w["object_name"] for w in others] == ["tool"]


# ------------------------------------------------------------
# 「決められない」を「無い」とみなさない
# ------------------------------------------------------------


def test_b22_a_child_of_an_ambiguous_parent_is_not_called_hidden(qgis: Any, window: Any) -> None:
    host = window("host")
    _panel(host, "panel", "a")
    _panel(host, "panel", "b")

    inside = qgis.locator({"root_object_name": "host", "object_name": "panel"}).locator(
        {"object_name": "inside"}
    )
    with pytest.raises(SelectorAmbiguousError):
        expect(inside, timeout_s=0).to_be_hidden()
    with pytest.raises(SelectorAmbiguousError):
        expect(inside, timeout_s=0).to_have_count(0)


def test_b23_an_ambiguous_window_is_not_counted(qgis: Any, window: Any) -> None:
    host = window("host")
    for _ in range(3):
        _panel(host, "panel", "x")

    inside = qgis.locator({"root_object_name": "panel", "object_name": "inside"})
    with pytest.raises(SelectorAmbiguousError) as error:
        inside.count()
    assert "3 widgets" in str(error.value)


def test_b24_b33_an_ambiguous_widget_is_not_called_absent(qgis: Any, window: Any) -> None:
    host = window("host")
    for _ in range(2):
        _add(host, QtWidgets.QLabel("x"), "twin")

    twin = qgis.locator({"root_object_name": "host", "object_name": "twin"})
    assert twin.exists() is True
    assert twin.count() == 2
    for ask in (twin.is_visible, twin.is_enabled, twin.get_text, twin.get_value, twin.snapshot):
        with pytest.raises(SelectorAmbiguousError):
            ask()
    for visible in (True, False):
        with pytest.raises(SelectorAmbiguousError):
            qgis.wait_for_widget({"object_name": "twin"}, visible=visible, timeout_s=0)


def test_an_ambiguity_that_passes_is_waited_out(qgis: Any, window: Any) -> None:
    """前の窓が閉じきる前に次の窓が開くと、一時的に 2 つ見える。"""
    host = window("host")
    old = _add(host, QtWidgets.QLabel("old"), "status")
    _add(host, QtWidgets.QLabel("new"), "status")
    QtCore.QTimer.singleShot(0, old.hide)

    status = qgis.locator({"root_object_name": "host", "object_name": "status"})
    expect(status, timeout_s=5, poll_interval_s=0.01).to_have_text("new")


def test_b25_a_widget_without_the_value_does_not_pass_a_negated_check(
    qgis: Any, window: Any
) -> None:
    _add(window("host"), QtWidgets.QPushButton("Go"), "go")
    go = qgis.locator({"root_object_name": "host", "object_name": "go"})
    for check in (
        lambda e: e.not_.to_have_row_count(3),
        lambda e: e.not_.to_be_checked(),
        lambda e: e.not_.to_be_enabled(),
    ):
        with pytest.raises(AssertionError):
            check(expect(go, timeout_s=0))

    _add(window("other"), QtWidgets.QFrame(), "frame")
    frame = qgis.locator({"root_object_name": "other", "object_name": "frame"})
    with pytest.raises(AssertionError, match="has no value"):
        expect(frame, timeout_s=0).not_.to_have_value("x")
    with pytest.raises(AssertionError, match="has no text"):
        expect(frame, timeout_s=0).not_.to_have_text("x")


def test_a_password_is_neither_read_nor_judged(qgis: Any, window: Any) -> None:
    edit = _add(window("host"), QtWidgets.QLineEdit("hunter2"), "secret")
    edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
    secret = qgis.locator({"root_object_name": "host", "object_name": "secret"})

    state = qgis.inspect_widget({"root_object_name": "host", "object_name": "secret"})
    assert state["masked"] is True
    assert "hunter2" not in json.dumps(state)
    assert secret.get_value() is None
    with pytest.raises(AssertionError, match="password"):
        expect(secret, timeout_s=0).not_.to_have_value("x")


# ------------------------------------------------------------
# 見えているものだけで決める
# ------------------------------------------------------------


def test_one_visible_match_is_chosen_over_hidden_ones(qgis: Any, window: Any) -> None:
    host = window("host")
    for text in ("old", "older"):
        _add(host, QtWidgets.QLabel(text), "status").hide()
    _add(host, QtWidgets.QLabel("now"), "status")

    status = qgis.locator({"root_object_name": "host", "object_name": "status"})
    assert status.get_text() == "now"
    assert status.count() == 1
    assert status.is_visible() is True


def test_several_hidden_matches_are_hidden_but_cannot_be_used(qgis: Any, window: Any) -> None:
    host = window("host")
    for _ in range(2):
        _add(host, QtWidgets.QPushButton("x"), "gone").hide()

    gone = qgis.locator({"root_object_name": "host", "object_name": "gone"})
    expect(gone, timeout_s=0).to_be_hidden()
    expect(gone, timeout_s=0).to_have_count(0)
    assert gone.is_visible() is False
    assert gone.exists() is True
    with pytest.raises(SelectorAmbiguousError):
        gone.click()


def test_b29_a_closed_window_with_the_same_name_is_not_used(qgis: Any, window: Any) -> None:
    pressed: list[str] = []
    for text, shown in (("old", False), ("new", True)):
        button = _add(window("form", shown=shown), QtWidgets.QPushButton(text), "ok")
        button.clicked.connect(lambda _checked=False, t=text: pressed.append(t))

    ok = qgis.locator({"root_object_name": "form", "object_name": "ok"})
    ok.click()
    assert pressed == ["new"]
    assert ok.get_text() == "new"


def test_a_closed_window_is_used_when_no_other_has_the_name(qgis: Any, window: Any) -> None:
    _add(window("form", shown=False), QtWidgets.QLabel("old"), "status")

    status = qgis.locator({"root_object_name": "form", "object_name": "status"})
    assert status.get_text() == "old"
    assert status.is_visible() is False


# ------------------------------------------------------------
# ほかの窓
# ------------------------------------------------------------


def test_a_widget_in_another_window_is_neither_here_nor_gone(qgis: Any, window: Any) -> None:
    _add(window("back"), QtWidgets.QLabel("busy"), "spinner")
    window("front").setModal(True)

    state = qgis.inspect_widget({"object_name": "spinner"})
    if QtWidgets.QApplication.activeWindow() is None:
        pytest.skip("this platform has no active window")
    assert (state["status"], state["count"]) == ("elsewhere", 1)
    assert [w["object_name"] for w in state["diagnostics"]["elsewhere"]] == ["back"]
    spinner = qgis.locator({"object_name": "spinner"})
    for check in (
        lambda e: e.to_be_hidden(),
        lambda e: e.to_have_text("busy"),
        lambda e: e.not_.to_have_text("done"),
    ):
        with pytest.raises(AssertionError, match="front window"):
            check(expect(spinner, timeout_s=0))
    # 探す窓を書いていない wait_for_widget は、見えている窓の全部から探す
    assert qgis.wait_for_widget({"object_name": "spinner"}, timeout_s=0)["text"] == "busy"


def test_reading_works_while_qgis_is_in_the_background(qgis: Any, window: Any) -> None:
    _add(window("host"), QtWidgets.QLabel("busy"), "spinner")
    QtWidgets.QApplication.setActiveWindow(None)
    QtWidgets.QApplication.processEvents()
    if QtWidgets.QApplication.activeWindow() is not None:
        pytest.skip("this platform keeps a window active")

    spinner = qgis.locator({"object_name": "spinner"})
    assert spinner.get_text() == "busy"
    expect(spinner, timeout_s=0).to_be_visible()
    child = qgis.locator({"object_name": "host"}).locator({"object_name": "spinner"})
    assert child.get_text() == "busy"


def test_the_snapshot_of_one_widget_has_its_children(qgis: Any, window: Any) -> None:
    _panel(window("host"), "panel", "in it")
    node = qgis.locator({"root_object_name": "host", "object_name": "panel"}).snapshot()
    assert node["object_name"] == "panel"
    assert [c["text"] for c in node["children"]] == ["in it"]
