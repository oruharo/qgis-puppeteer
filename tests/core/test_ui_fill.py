"""``fill`` は人と同じく欄に打ち、欄を離れる（ADR-0007 D3・D4）。

setter と違い、人の操作の合図（``textEdited``、離れたときの ``editingFinished``）が出て、
``keyboardTracking`` が off のスピンボックスにも値が入る。``commit=False`` は欄に残り、
``blur`` で離れる。窓がアクティブでない状態から始める（D9）。
``qgis.PyQt`` が import できる環境（QGIS の Python、``scripts/qt_tests.py``）でだけ走る。
無ければ全件 skip。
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

from qgis_puppeteer.errors import RETRYABLE_ERRORS  # noqa: E402
from qgis_puppeteer.qgis_tools import exception_recorder  # noqa: E402
from qgis_puppeteer.qgis_tools.ui import blur, click_widget, fill, set_value  # noqa: E402

QApplication = QtWidgets.QApplication
Qt = QtCore.Qt


@pytest.fixture(scope="module")
def app() -> Any:
    return QApplication.instance() or QApplication([])


@pytest.fixture
def host(app: Any) -> Iterator[Any]:
    window = QtWidgets.QWidget()
    window.setObjectName("host")
    window.setLayout(QtWidgets.QVBoxLayout())
    window.show()
    for _ in range(3):  # offscreen の Qt は表示した窓を少し遅れてアクティブにする
        QApplication.processEvents()
    QApplication.setActiveWindow(None)
    QApplication.processEvents()
    exception_recorder.clear()
    try:
        yield window
    finally:
        window.close()
        window.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        app.processEvents()
        QApplication.setActiveWindow(None)
        exception_recorder.clear()


def _add(host: Any, widget: Any, name: str = "field") -> Any:
    widget.setObjectName(name)
    host.layout().addWidget(widget)
    QApplication.processEvents()
    return widget


def _sel(name: str = "field") -> dict:
    return {"object_name": name, "root_object_name": "host"}


def _record(signal: Any) -> list[Any]:
    seen: list[Any] = []
    signal.connect(lambda *args: seen.append(args[0] if args else True))
    return seen


def test_fill_types_like_a_person_and_leaves_the_field(host: Any) -> None:
    edit = _add(host, QtWidgets.QLineEdit("old"))
    edited, finished = _record(edit.textEdited), _record(edit.editingFinished)

    result = fill(_sel(), "new")

    assert result["success"] is True
    assert result["prior_value"] == "old"
    assert result["value_after"] == "new"
    assert edited == ["new"]
    assert finished == [True]
    assert edit.isModified() is True  # setText なら False に戻る
    assert edit.isUndoAvailable() is True
    assert QApplication.focusWidget() is None  # 欄を離れた
    # 窓は戻す（前は何もアクティブでなかった、D8）
    assert result["activated_window"]["object_name"] == "host"
    assert result["window_restored"] is True
    assert QApplication.activeWindow() is None


def test_commit_false_stays_in_the_field_and_blur_leaves_it(host: Any) -> None:
    edit = _add(host, QtWidgets.QLineEdit())
    finished = _record(edit.editingFinished)

    stayed = fill(_sel(), "draft", commit=False)

    assert stayed["success"] is True
    assert stayed["value_after"] == "draft"
    assert "window_restored" not in stayed  # 欄に残るので戻さない
    assert QApplication.focusWidget() is edit
    assert finished == []

    left = blur(_sel())

    assert left["success"] is True
    assert left["left"] is True
    assert left["operation"] == "blur"
    assert finished == [True]
    assert QApplication.focusWidget() is None  # 離れた欄へはフォーカスを戻さない
    assert blur(_sel())["left"] is False  # フォーカスが無ければ何もしない
    assert finished == [True]


def test_input_the_validator_calls_intermediate_is_not_acceptable(host: Any) -> None:
    edit = _add(host, QtWidgets.QLineEdit())
    edit.setValidator(QtGui.QIntValidator(10, 99, edit))
    finished = _record(edit.editingFinished)

    result = fill(_sel(), "5")

    assert result["error"] == "input_not_acceptable"
    assert result["details"]["value_after"] == "5"
    assert finished == []  # 人が離れても確定しない
    assert QApplication.focusWidget() is None
    assert "input_not_acceptable" not in RETRYABLE_ERRORS


def test_text_the_validator_rejects_does_not_go_in(host: Any) -> None:
    edit = _add(host, QtWidgets.QLineEdit("42"))
    edit.setValidator(QtGui.QIntValidator(10, 99, edit))

    result = fill(_sel(), "abc")

    assert result["error"] == "value_not_applied"
    assert edit.text() == "42"


def test_a_spin_box_without_keyboard_tracking_gets_the_value(host: Any) -> None:
    """setter では入るが人の合図が出ず、insert だけでは確定まで value() が変わらない。"""
    spin = _add(host, QtWidgets.QSpinBox())
    spin.setRange(0, 100)
    spin.setKeyboardTracking(False)
    changes = _record(spin.valueChanged)

    result = fill(_sel(), 42)

    assert result["success"] is True
    assert spin.value() == 42
    assert changes == [42]

    stayed = fill(_sel(), 7, commit=False)

    assert stayed["success"] is True
    assert stayed["value_after"] == "7"  # 欄の文字を読み直す
    assert spin.value() == 42  # 確定はまだ
    blur(_sel())
    assert spin.value() == 7


def test_a_spin_box_is_typed_in_its_own_locale_and_suffix(host: Any) -> None:
    spin = _add(host, QtWidgets.QDoubleSpinBox())
    spin.setLocale(QtCore.QLocale(QtCore.QLocale.Language.German, QtCore.QLocale.Country.Germany))
    spin.setRange(0, 100000)
    spin.setDecimals(2)
    spin.setGroupSeparatorShown(True)
    spin.setSuffix(" m")

    result = fill(_sel(), 1234.5)

    assert result["success"] is True
    assert spin.value() == 1234.5


def test_a_date_is_typed_in_the_display_format(host: Any) -> None:
    date = _add(host, QtWidgets.QDateEdit())
    date.setDisplayFormat("dd.MM.yyyy")
    finished = _record(date.editingFinished)

    result = fill(_sel(), "2024-05-06")

    assert result["success"] is True
    assert date.date() == QtCore.QDate(2024, 5, 6)
    assert finished == [True]


@pytest.mark.parametrize(
    ("kind", "display", "before", "value"),
    [
        ("QTimeEdit", "H:mm", "13:46:24", "12:34:00"),
        ("QTimeEdit", "HH 'hours'", "13:46:24", "12:00:00"),
        ("QDateTimeEdit", "yyyy/MM/dd H 'hours'", "2027-01-02T13:46:24", "2026-03-04T05:00:00"),
        ("QDateTimeEdit", "yyyy/MM/dd H:mm", "2027-01-02T13:46:24", "2026-03-04T05:06:00"),
    ],
)
def test_hidden_seconds_do_not_make_a_typed_time_wrong(
    host: Any, kind: str, display: str, before: str, value: str
) -> None:
    """見えない秒は前の値のまま残る（人が打っても同じ）。見える所が合えば入ったとみなす。"""
    edit = _add(host, getattr(QtWidgets, kind)())
    edit.setDisplayFormat(display)
    set_value(_sel(), before)

    result = fill(_sel(), value)

    assert result["success"] is True, result
    hidden = ":46:24" if "hours" in display else ":24"
    assert result["value_after"] == value[: -len(hidden)] + hidden


def test_a_date_the_display_format_cannot_hold_has_no_user_path(host: Any) -> None:
    """2 桁の年の書式では 2024 年を打てない（打つと 1924 年になる）。"""
    date = _add(host, QtWidgets.QDateEdit(QtCore.QDate(2000, 1, 1)))
    date.setDisplayFormat("dd.MM.yy")

    result = fill(_sel(), "2024-05-06")

    assert result["error"] == "no_user_path"
    assert "set_value" in result["details"]["hint"]
    assert date.date() == QtCore.QDate(2000, 1, 1)
    assert "no_user_path" not in RETRYABLE_ERRORS


def test_the_completer_list_is_closed_so_the_field_commits(host: Any) -> None:
    edit = _add(host, QtWidgets.QLineEdit())
    completer = QtWidgets.QCompleter(["alpha", "alpine", "beta"], edit)
    edit.setCompleter(completer)
    finished = _record(edit.editingFinished)

    result = fill(_sel(), "al")

    assert result["success"] is True
    assert finished == [True]
    assert completer.popup().isVisible() is False
    assert QApplication.activePopupWidget() is None


def test_a_plain_text_field_is_typed_into(host: Any) -> None:
    text = _add(host, QtWidgets.QPlainTextEdit("one"))

    result = fill(_sel(), "two")

    assert result["success"] is True
    assert text.toPlainText() == "two"
    assert text.document().isModified() is True
    assert text.document().isUndoAvailable() is True
    assert QApplication.focusWidget() is None


def test_fill_gives_the_focus_back_to_a_person_typing_in_another_window(host: Any) -> None:
    human = QtWidgets.QWidget()
    human.setObjectName("human")
    human.setLayout(QtWidgets.QVBoxLayout())
    typing = QtWidgets.QLineEdit("abc")
    human.layout().addWidget(typing)
    human.show()
    try:
        QApplication.processEvents()
        QApplication.setActiveWindow(human)
        typing.setFocus(Qt.FocusReason.MouseFocusReason)
        QApplication.processEvents()
        _add(host, QtWidgets.QLineEdit())

        result = fill(_sel(), "x")
        QApplication.processEvents()

        assert result["window_restored"] is True
        assert QApplication.activeWindow() is human
        assert QApplication.focusWidget() is typing
        assert typing.selectedText() == ""
    finally:
        human.close()
        human.deleteLater()


def test_a_queued_fill_types_when_it_runs(host: Any) -> None:
    edit = _add(host, QtWidgets.QLineEdit())
    finished = _record(edit.editingFinished)

    result = fill(_sel(), "later", wait=False)

    assert result["queued"] is True
    assert edit.text() == ""
    QApplication.processEvents()
    assert edit.text() == "later"
    assert finished == [True]
    assert exception_recorder.get_recent() == []


def test_a_password_field_is_typed_but_the_value_is_masked(host: Any) -> None:
    edit = _add(host, QtWidgets.QLineEdit())
    edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)

    result = fill(_sel(), "s3cret")

    assert result["success"] is True
    assert result["masked"] is True
    assert result["value_after"] is None
    assert edit.text() == "s3cret"


def test_a_table_cell_is_edited_by_double_click_and_fill(host: Any) -> None:
    """表のセルは dblclick(cell=) でエディタを開き、エディタに fill する（ADR-0007 D3）。

    fill が欄を離れると、delegate がエディタの値をモデルへ確定する。
    """
    table = _add(host, QtWidgets.QTableWidget(1, 1), "table")
    table.setItem(0, 0, QtWidgets.QTableWidgetItem("大通り"))
    changed = _record(table.itemChanged)
    QApplication.setActiveWindow(None)
    QApplication.processEvents()

    opened = click_widget(_sel("table"), kind="double", cell={"row": 0})
    assert opened["success"] is True, opened
    editor = {"class": "QLineEdit", "root_object_name": "host"}
    result = fill(editor, "大通り東")

    assert result["success"] is True, result
    assert table.item(0, 0).text() == "大通り東"
    assert len(changed) == 1


@pytest.mark.parametrize("put", [fill, set_value])
@pytest.mark.parametrize("make", [QtWidgets.QPlainTextEdit, QtWidgets.QTextEdit])
@pytest.mark.parametrize("text", ["a\r\nb", "a\rb", "a\u00a0b", "a\u2028b"])
def test_a_long_text_that_qt_reads_back_in_its_own_form(
    host: Any, put: Any, make: Any, text: str
) -> None:
    _add(host, make())
    result = put({"object_name": "field", "root_object_name": "host"}, text)
    assert result["success"] is True, result


@pytest.mark.parametrize("put", [fill, set_value])
def test_a_rounding_error_is_the_same_number(host: Any, put: Any) -> None:
    _add(host, QtWidgets.QDoubleSpinBox())
    selector = {"object_name": "field", "root_object_name": "host"}
    assert put(selector, 0.1 + 0.2)["success"] is True
    # 欄の桁で丸まったのは、頼んだ値と違う
    assert put(selector, 1.234)["error"] == "value_not_applied"
