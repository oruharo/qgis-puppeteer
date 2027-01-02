"""人と同じ道で値を入れる（打つ・一覧から選ぶ・印を押す）。"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from qgis.PyQt.QtCore import QEvent, Qt
from qgis.PyQt.QtGui import QKeyEvent
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDoubleSpinBox,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QStyle,
    QStyleOptionViewItem,
    QTabWidget,
    QTextEdit,
)

from qgis_puppeteer.errors import add_details, failure, is_failure
from qgis_puppeteer.qgis_tools.qt_objects import real
from qgis_puppeteer.qgis_tools.ui.convert import as_number
from qgis_puppeteer.qgis_tools.ui.failures import failed_on, invalid_result
from qgis_puppeteer.qgis_tools.ui.press import mouse_press, press_group_check, reveal, send_mouse
from qgis_puppeteer.qgis_tools.ui.rows import scroll_to
from qgis_puppeteer.qgis_tools.ui.set_api import (
    date_time_value,
    prepare_file_path,
    prepare_widget_value,
    same_number,
    same_plain_text,
)
from qgis_puppeteer.qgis_tools.ui.state import covered_point, item_refused, visible_cell
from qgis_puppeteer.qgis_tools.ui.widget import (
    date_time_kind,
    is_checkable_group,
    is_file_widget,
    is_qgis_widget,
    list_row_hidden,
    read_value,
    row_path,
    widget_summary,
)
from qgis_puppeteer.qgis_tools.ui.window import acting_as_a_person, focus_like_a_click, is_within


def prepare_fill(widget: Any, value: Any, *, commit: bool) -> dict:
    """``fill`` の人の道（ADR-0007 D3・D4）。``{"apply", "expected"}`` か失敗の dict。

    打つ文字と、読み直して比べる値を部品ごとに決める（:func:`_typing_plan`）。``apply`` は
    :func:`acting_as_a_person` の中で、人と同じく欄を押し、全体を選んで打ち、``commit`` なら
    欄を離れる。``commit=False`` では欄の文字を読み直す（``keyboardTracking`` が off の
    スピンボックスは、確定まで ``value()`` が変わらない）。
    """
    plan = _typing_plan(widget, value)
    if is_failure(plan):
        return plan
    field, text = plan["field"], plan["text"]

    def apply() -> dict:
        with acting_as_a_person(widget, restore=commit) as info:
            reveal(widget)
            focus_like_a_click(plan["focus"])
            if "detour" in plan and field.text() == text and read_value(widget) is None:
                # 空の値の欄は、押すと今の日時が出るだけで空のまま。同じ文字を打っても何も
                # 変わらず空に戻るので、人が 1 文字ずつ打つときと同じく、別の値を一度通す
                _type_over(field, plan["detour"])
            _type_over(field, text)
            refused = leave_field(widget, field) if commit else None
        keys = window_keys(info)
        return add_details(refused, **keys) if refused is not None else keys

    prepared: dict[str, Any] = {"apply": apply, "expected": plan["expected"]}
    if "same" in plan:
        prepared["same"] = plan["same"]
    if not commit:
        prepared["read"] = lambda: _field_text(field)
        prepared["expected"] = text
        if prepared.get("same") is not same_plain_text:
            prepared.pop("same", None)
    return prepared


def _typing_plan(widget: Any, value: Any) -> dict:
    """``fill`` で打つ先（``field``）・押す先（``focus``）・打つ文字・読み直しで比べる値。

    合わない値は ``invalid_value``、人の道が無ければ ``no_user_path``。
    """
    if is_file_widget(widget):
        if not isinstance(value, str):
            return invalid_result(widget, value, "a single path (str)")
        if _uses_link(widget):
            return _no_user_path(
                widget, "the QgsFileWidget shows a link (setUseLink); its text field is hidden"
            )
        prepared = prepare_file_path(widget, value)
        field = widget.lineEdit()
        return {"field": field, "focus": field, "text": value, **_kept(prepared)}
    if isinstance(widget, (QLineEdit, QPlainTextEdit, QTextEdit)):
        text = str(value)
        plan: dict[str, Any] = {"field": widget, "focus": widget, "text": text, "expected": text}
        if not isinstance(widget, QLineEdit):
            plan["same"] = same_plain_text
        return plan
    if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
        integer = isinstance(widget, QSpinBox)
        number = as_number(value, integer=integer)
        if number is None:
            return invalid_result(widget, value, "int" if integer else "float")
        # 前置き・後置き・specialValueText・locale の桁区切りも、部品自身が書く文字で打つ
        text = widget.textFromValue(number)
        return {
            "field": _inner_line_edit(widget),
            "focus": widget,
            "text": text,
            "expected": number,
            "same": same_number(widget),
        }
    if isinstance(widget, QDateTimeEdit):
        return _date_time_plan(widget, value)
    return failure("unsupported_widget_type", widget=widget_summary(widget))


def _date_time_plan(widget: Any, value: Any) -> dict:
    """日付・時刻は、部品の locale と表示の書式で打つ。

    打つ文字を同じ locale・書式で読み戻して、頼んだ値に戻らなければ（2 桁の年、日の欄の
    無い書式、秒の欄の無い時刻など）人には打てないので ``no_user_path``。
    """
    moment, form = date_time_value(widget, value)
    if moment is None:
        return invalid_result(widget, value, form)
    locale, display = widget.locale(), widget.displayFormat()
    text = locale.toString(moment, display)
    kind = date_time_kind(widget)
    if kind == "date":
        back = locale.toDate(text, display)
    elif kind == "time":
        back = locale.toTime(text, display)
    else:
        back = locale.toDateTime(text, display)
    expected = moment.toString(form)
    if not back.isValid() or back.toString(form) != expected:
        return _no_user_path(
            widget,
            f"{expected} cannot be typed in the display format {display!r} "
            f"(it reads back as {back.toString(form) or 'nothing'})",
        )
    plan = {
        "field": _inner_line_edit(widget),
        "focus": widget,
        "text": text,
        "expected": expected,
    }
    if kind != "date":
        # 秒の欄の無い時刻では、見えない秒が前の値のまま残る。人に変えられるのは見える所だけ
        plan["same"] = lambda after, _expected: _shown_time(after, display) == expected
    if widget.inherits("QgsDateTimeEdit"):
        # 空の値（NULL）を持てる部品で、一度通す別の値（prepare_fill）
        if kind == "time":
            other = moment.addSecs(3600)
        else:
            day = moment if kind == "date" else moment.date()
            other = moment.addDays(1 if day < widget.maximumDate() else -1)
        plan["detour"] = locale.toString(other, display)
    return plan


def _shown_time(value: str | None, display: str) -> str | None:
    """``...HH:mm:ss`` のうち、書式 ``display`` に出ない時・分・秒を 0 にする。"""
    if value is None:
        return None
    # ' ' の中は書式ではなく、そのままの文字。M は月、m は分
    shown = re.sub(r"'[^']*'", "", display).replace("H", "h")
    parts = [
        part if letter in shown else "00"
        for letter, part in zip("hms", value[-8:].split(":"))  # noqa: B905 - Python 3.9
    ]
    return value[:-8] + ":".join(parts)


def _kept(prepared: dict) -> dict:
    """setter の道の確認から、読み直しで比べる値と比べ方だけ取り出す。"""
    return {key: prepared[key] for key in ("expected", "same") if key in prepared}


def _uses_link(widget: Any) -> bool:
    """``QgsFileWidget`` がリンク表示か（中の入力欄が見えない）。"""
    try:
        return bool(widget.useLink())
    except Exception:  # noqa: BLE001 - 無い版ではリンク表示も無い
        return False


def _inner_line_edit(widget: Any) -> QLineEdit:
    """スピンボックス・日付の中の入力欄。

    ``lineEdit()`` は ``QAbstractSpinBox`` では protected で、C++ が作った部品（QGIS の
    ダイアログ）からは Python で呼べないので、子から探す（PyQt5 では名前に "" を渡すと
    見つからないので、options だけ渡す）。
    """
    line = widget.findChild(QLineEdit, options=Qt.FindChildOption.FindDirectChildrenOnly)
    if line is None:
        raise RuntimeError(f"no line edit inside {type(widget).__name__}")
    return line


def _type_over(field: Any, text: str) -> None:
    """人が全体を選んで打ったのと同じく、欄の文字を ``text`` に置き換える。

    ``insert`` / ``insertPlainText`` は validator・``maxLength``・``inputMask`` を通り、
    ``textEdited`` が出て、元に戻す履歴に残る（``setText`` では出ない・消える）。
    """
    field.selectAll()
    if isinstance(field, QLineEdit):
        field.insert(text)
    else:
        field.insertPlainText(text)


def _field_text(field: Any) -> str:
    """欄の文字（``fill(commit=False)`` の読み直し）。"""
    if isinstance(field, QLineEdit):
        return field.text()
    return field.toPlainText()


def typing_field(widget: Any) -> Any:
    """:func:`blur` で補完の一覧と途中の入力を見る欄。"""
    if is_file_widget(widget):
        return widget.lineEdit()
    if isinstance(widget, QAbstractSpinBox):
        return _inner_line_edit(widget)
    return widget


def leave_field(widget: Any, field: Any) -> dict | None:
    """人が欄を離れたのと同じく、補完の一覧を閉じてから ``clearFocus()`` する。

    補完の一覧が開いたままだと、離れても確定しない（一覧も残る）。途中の入力
    （validator の「途中」、``inputMask`` が埋まっていない）は離れても確定の合図が
    出ないので、離れたうえで ``input_not_acceptable`` を返す。確定したら None。
    """
    if isinstance(field, QLineEdit):
        completer = field.completer()
        popup = completer.popup() if completer is not None else None
        if popup is not None and popup.isVisible():
            popup.hide()
    acceptable = _acceptable(widget, field)
    focus = real(QApplication.focusWidget())
    if focus is not None and is_within(focus, widget):
        focus.clearFocus()
    if acceptable:
        return None
    return failure(
        "input_not_acceptable",
        "the field holds input its validator or input mask does not accept yet; "
        "leaving it does not commit it",
        widget=widget_summary(widget),
    )


def _acceptable(widget: Any, field: Any) -> bool:
    if isinstance(widget, QAbstractSpinBox):
        return bool(widget.hasAcceptableInput())
    if isinstance(field, QLineEdit):
        return bool(field.hasAcceptableInput())
    return True


def window_keys(info: dict) -> dict:
    """:func:`acting_as_a_person` の結果を、操作の結果に載せる形にする。"""
    keys: dict[str, Any] = {"activated_window": info["window"]}
    if "restored" in info:
        keys["window_restored"] = info["restored"]
    return keys


def _no_user_path(widget: Any, message: str) -> dict:
    """人の道が無い（ADR-0007 D3）。待っても直らない。前提を入れるなら set_value。"""
    return failure(
        "no_user_path",
        message,
        hint="a person cannot enter this value here; use set_value to set it as a precondition",
        widget=widget_summary(widget),
    )


def prepare_select(widget: Any, value: Any) -> dict:
    """``select`` の人の道（ADR-0007 D3）。``{"apply", "expected"}`` か失敗の dict。

    選ぶ項目・タブ・行と読み直しは setter の道（:func:`prepare_widget_value`）と同じに決め、
    ``apply`` だけ人の道にする。人が選べない項目（無効・隠れている）は入れる前に断る。
    """
    if is_qgis_widget(widget, "QgsCheckableComboBox"):
        return _no_user_path(
            widget,
            "a QgsCheckableComboBox's items are checked in its list; "
            "there is no person's path for it yet",
        )
    prepared = prepare_widget_value(widget, value)
    if is_failure(prepared):
        return prepared
    if isinstance(widget, QComboBox):
        apply = _combo_by_hand(widget, prepared["index"])
    elif isinstance(widget, QTabWidget):
        apply = _tab_by_hand(widget, prepared["index"])
    else:
        apply = _row_by_hand(widget, prepared["target"])
        if widget.selectionMode() == QAbstractItemView.SelectionMode.MultiSelection:
            # 選ばれている行は押さないので、今の行でなく「その行が選ばれているか」で比べる（D2.7）
            prepared["same"] = lambda _after, _expected: _row_selected(widget, prepared["target"])
    if isinstance(apply, dict):
        return apply
    return {**prepared, "apply": apply}


def _row_selected(view: QAbstractItemView, target: Any) -> bool:
    """``target`` の行（画面で押すセル）が選ばれているか。"""
    selection = view.selectionModel()
    if selection is None or not target.isValid():
        return False
    row = view.model().index(target.row(), target.column(), target.parent())
    return bool(selection.isSelected(visible_cell(view, row) or row))


def _by_hand(widget: Any, steps: Callable[[], dict | None]) -> Callable[[], dict]:
    """人の道の ``apply``：窓をアクティブにして ``steps`` を走らせ、あとで戻す（D8）。

    ``steps`` は道の途中で合わなかったとき失敗の dict を返す。
    """

    def apply() -> dict:
        with acting_as_a_person(widget, restore=True) as info:
            reveal(widget)
            failed = steps()
        keys = window_keys(info)
        return add_details(failed, **keys) if failed is not None else keys

    return apply


def _combo_by_hand(widget: QComboBox, idx: int) -> Callable[[], dict] | dict:
    """コンボ：一覧を開き、今の項目を狙いの項目にして、一覧に Return（D3）。

    開くアニメーション（``UI_AnimateCombo``）があると、Windows 系のスタイルでは約 150ms
    後に一覧が現れて開いたまま残るので、``showPopup()`` の間だけ止めて、すぐ戻す。
    無効な項目は一覧の今の項目にならず、Return で前の項目が選ばれてしまうので、入れる前の
    確かめ（:func:`prepare_widget_value`）で断っている。
    """
    model, root = widget.model(), widget.rootModelIndex()
    if list_row_hidden(widget.view(), idx, root):
        return item_refused(widget, "item_hidden", f"item {idx} of the combo box is hidden")

    def steps() -> dict | None:
        focus_like_a_click(widget)
        animate = QApplication.isEffectEnabled(Qt.UIEffect.UI_AnimateCombo)
        QApplication.setEffectEnabled(Qt.UIEffect.UI_AnimateCombo, False)
        try:
            widget.showPopup()
        finally:
            QApplication.setEffectEnabled(Qt.UIEffect.UI_AnimateCombo, animate)
        view = widget.view()
        if not view.isVisible():
            return _user_path_failed(widget, "the list of the combo box did not open")
        target = model.index(idx, widget.modelColumn(), root)
        view.setCurrentIndex(target)
        if view.currentIndex() != target:
            widget.hidePopup()
            return _user_path_failed(widget, f"item {idx} did not become the list's current item")
        for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            QApplication.sendEvent(
                view, QKeyEvent(kind, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
            )
        if view.isVisible():
            widget.hidePopup()
            return _user_path_failed(widget, "the list of the combo box stayed open after Return")
        return None

    return _by_hand(widget, steps)


def _tab_by_hand(widget: QTabWidget, idx: int) -> Callable[[], dict] | dict:
    """タブ：タブバーのそのタブの位置にマウス（D3）。"""
    refused = _tab_unreachable(widget, idx)
    if refused is not None:
        return refused

    def steps() -> dict | None:
        refused = _tab_unreachable(widget, idx)
        if refused is not None:
            return refused
        bar = widget.tabBar()
        pos = bar.tabRect(idx).intersected(bar.rect()).center()
        reveal(bar, pos)
        covered = covered_point(bar, pos)
        if covered is not None:
            return covered
        focus_like_a_click(bar)
        send_mouse(bar, pos, "left")
        return None

    return _by_hand(widget, steps)


def _tab_unreachable(widget: QTabWidget, idx: int) -> dict | None:
    """タブバーが隠れている・タブが隠れている・スクロールで見えていない、は人には押せない。"""
    bar = widget.tabBar()
    if not bar.isVisible():
        return item_refused(widget, "item_hidden", "the tab bar is hidden")
    is_visible = getattr(widget, "isTabVisible", None)  # Qt 5.15 から
    if is_visible is not None and not is_visible(idx):
        return item_refused(widget, "item_hidden", f"tab {idx} is hidden")
    if bar.tabRect(idx).intersected(bar.rect()).isEmpty():
        return item_refused(widget, "item_hidden", f"tab {idx} is scrolled out of the tab bar")
    return None


def _row_by_hand(widget: QAbstractItemView, target: Any) -> Callable[[], dict] | dict:
    """行：行のセルにマウス（``click(cell=)`` と同じ道、D3）。押したあと選ばれたかも確かめる。

    押すのは、文字で当てた列のセル。既定の設定の表（``SelectItems``）では押したセルだけが
    選ばれるので、確かめる :func:`_row_selected` と同じセルを押す。

    複数選択（``MultiSelection``）では選ばれている行を押すと外れるので、もう選ばれて
    いれば押さない（D2.8）。
    """
    current = widget.model().index(target.row(), target.column(), target.parent())
    path = row_path(widget, current)
    where = {"path": path} if len(path) > 1 else {"row": path[0]}
    press = mouse_press(widget, "left", {**where, "column": current.column()}, {}, through=False)
    if isinstance(press, dict):
        return press

    def steps() -> dict | None:
        if not target.isValid():
            return failed_on(widget, "row_gone", "the row was removed before it was selected")
        multi = widget.selectionMode() == QAbstractItemView.SelectionMode.MultiSelection
        if multi and _row_selected(widget, target):
            return None
        pressed = press()
        if is_failure(pressed):
            return pressed
        if widget.selectionModel() is not None and not _row_selected(widget, target):
            return failure(
                "value_not_applied",
                "the row became current but is not selected",
                hint="the app may have changed the selection when the row was clicked",
                widget=widget_summary(widget),
            )
        return None

    return _by_hand(widget, steps)


def prepare_toggle(widget: Any, value: Any) -> dict:
    """チェックボックス・ラジオ：``checkState()`` が望む状態になるまで ``click()``（D3）。

    チェックの付く枠（``QGroupBox``）は ``click()`` を持たないので、印の位置を押す。
    三状態なら最大 2 回。すでに望む状態なら何もしない（D2.8）。ならなければ読み直しで
    ``value_not_applied``（グループの中で排他のラジオは外せない）。三状態のチェックは
    「一部チェック」を ``"partial"`` と読む（``isChecked()`` は一部でも True）。
    """
    prepared = prepare_widget_value(widget, value)
    if is_failure(prepared):
        return prepared
    wanted = prepared["expected"]
    tristate = isinstance(widget, QCheckBox) and widget.isTristate()

    def state() -> Any:
        if tristate and widget.checkState() == Qt.CheckState.PartiallyChecked:
            return "partial"
        return widget.isChecked()

    def steps() -> dict | None:
        if is_checkable_group(widget):
            pressed = press_group_check(widget)
            return pressed if is_failure(pressed) else None
        focus_like_a_click(widget)
        for _ in range(2 if tristate else 1):
            widget.click()
            if state() == wanted:
                break
        return None

    by_hand = _by_hand(widget, steps)

    def apply() -> dict:
        return {} if state() == wanted else by_hand()

    return {**prepared, "apply": apply, "read": state}


def row_check_by_hand(widget: QAbstractItemView, prepared: dict) -> Callable[[], dict]:
    """行のチェック：チェックの印の位置にマウス（D3）。

    delegate が人のクリックと同じ道でモデルの ``setData`` を呼び、``clicked`` も出る。
    すでに望む状態なら何もしない（D2.8）。状態が変わらなければ読み直しで
    ``value_not_applied``。
    """
    target, read, wanted = prepared["target"], prepared["read"], prepared["expected"]
    viewport = widget.viewport()

    def steps() -> dict | None:
        if not target.isValid():
            return failed_on(widget, "row_gone", "the row was removed before it was checked")
        index = widget.model().index(target.row(), target.column(), target.parent())
        scroll_to(widget, index)
        tristate = bool(index.flags() & Qt.ItemFlag.ItemIsUserTristate)
        for sent in range(2 if tristate else 1):
            index = widget.model().index(target.row(), target.column(), target.parent())
            pos = _check_indicator_center(widget, index)
            if not viewport.rect().contains(pos):
                return failed_on(widget, "click_missed", "the check box is not on the screen")
            reveal(viewport, pos)
            covered = covered_point(viewport, pos)
            if covered is not None:
                # 1 度押したあとで覆われた。Locator が試し直して押し重ねないように数を付ける
                return add_details(covered, clicks_sent=sent) if sent else covered
            focus_like_a_click(viewport)
            send_mouse(viewport, pos, "left")
            if read() == wanted:
                break
        return None

    by_hand = _by_hand(widget, steps)

    def apply() -> dict:
        return {} if read() == wanted else by_hand()

    return apply


def _check_indicator_center(view: QAbstractItemView, index: Any) -> Any:
    """行のチェックの印の中心（viewport の座標）。

    delegate の描き方は C++ が作った view では Python から呼べないので、Qt の
    ``QStyledItemDelegate`` と同じ形の ``QStyleOptionViewItem`` を組み、style に印の位置を
    聞く（Windows 既定と fusion のスタイルで、リスト・ツリーの子の行・表の 2 列目とも
    当たることを確かめた）。
    """
    option = QStyleOptionViewItem()
    option.initFrom(view.viewport())
    option.rect = view.visualRect(index)
    option.features |= QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
    text = index.data(Qt.ItemDataRole.DisplayRole)
    if text is not None:
        option.features |= QStyleOptionViewItem.ViewItemFeature.HasDisplay
        option.text = str(text)
    if index.data(Qt.ItemDataRole.DecorationRole) is not None:
        option.features |= QStyleOptionViewItem.ViewItemFeature.HasDecoration
    option.checkState = Qt.CheckState(index.data(Qt.ItemDataRole.CheckStateRole) or 0)
    option.font = view.font()
    style = view.style()
    return style.subElementRect(
        QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, view
    ).center()


def _user_path_failed(widget: Any, message: str) -> dict:
    """人の道のあとの状態が合わない（下位クラスの作りの違いなど、D3）。setter には切り替えない。"""
    return failure(
        "user_path_failed",
        message,
        hint="the widget does not behave like its Qt base class on a person's path",
        widget=widget_summary(widget),
    )
