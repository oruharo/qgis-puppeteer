"""Qt の setter で値を入れる（``qgis_set_value``）。"""

from __future__ import annotations

import math
import os
from typing import Any

from qgis.PyQt.QtCore import QItemSelectionModel, QPersistentModelIndex, Qt
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDoubleSpinBox,
    QLineEdit,
    QListView,
    QListWidget,
    QPlainTextEdit,
    QRadioButton,
    QSpinBox,
    QTableView,
    QTabWidget,
    QTextEdit,
    QTreeView,
)

from qgis_puppeteer.errors import add_details, failure
from qgis_puppeteer.qgis_tools.ui.convert import (
    DATE_FORMAT,
    DATETIME_FORMAT,
    TIME_FORMAT,
    as_bool,
    as_number,
    is_index,
)
from qgis_puppeteer.qgis_tools.ui.describe import MAX_ITEM_ROWS
from qgis_puppeteer.qgis_tools.ui.failures import (
    invalid_result,
    not_found_result,
    only_item,
    out_of_range,
)
from qgis_puppeteer.qgis_tools.ui.rows import (
    check_state,
    collapsed_ancestors,
    expand_ancestors,
    resolve_row,
    scroll_to,
)
from qgis_puppeteer.qgis_tools.ui.state import disabled_row, enabled_cell, item_refused
from qgis_puppeteer.qgis_tools.ui.widget import (
    cell_summary,
    column_header,
    column_shown,
    date_time_api,
    date_time_kind,
    is_checkable_group,
    is_file_widget,
    row_path,
    widget_summary,
)


def prepare_widget_value(widget: Any, value: Any) -> dict:  # noqa: C901 - widget 種別の列挙
    """入れる前の確認。``{"apply", "expected"}`` か、失敗の dict を返す。

    ``expected`` は、入ったあとに :func:`read_value` が返すはずの値。その場で
    確かめられる失敗（読み取り専用・範囲外の番号・候補に無い文字・形の違う値）は
    ここで返すので、``wait=False`` でも戻り値で分かる。
    """
    # 読み取り専用は、呼ぶ前に blocked_result が widget_readonly で断っている
    if is_file_widget(widget):
        return prepare_file_path(widget, value)
    if isinstance(widget, QLineEdit):
        text = str(value)
        return {"apply": lambda: widget.setText(text), "expected": text}
    if isinstance(widget, (QPlainTextEdit, QTextEdit)):
        text = str(value)
        return {
            "apply": lambda: widget.setPlainText(text),
            "expected": text,
            "same": same_plain_text,
        }
    if isinstance(widget, QComboBox):
        texts = [widget.itemText(i) for i in range(widget.count())]
        if is_index(value):
            if not 0 <= value < len(texts):
                return out_of_range(widget, value, len(texts))
            idx = value
        else:
            idx, error = only_item(widget, value, texts, "combo_item_not_found")
            if error is not None:
                return error
        item = widget.model().index(idx, widget.modelColumn(), widget.rootModelIndex())
        # PyQt5-stubs では ItemFlags の真偽が int になっている
        if not item.flags() & Qt.ItemFlag.ItemIsEnabled:  # pyright: ignore[reportGeneralTypeIssues]
            message = f"item {idx} of the combo box is disabled"
            return item_refused(widget, "item_disabled", message)
        prepared = {
            "apply": lambda: widget.setCurrentIndex(idx),
            "expected": texts[idx],
            "index": idx,
        }
        if is_index(value):
            # 同じ文字の項目があると、文字では別の項目が選ばれていても分からない
            prepared["same"] = lambda _after, _expected: widget.currentIndex() == idx
        return prepared
    if isinstance(widget, (QCheckBox, QRadioButton)) or is_checkable_group(widget):
        checked = as_bool(value)
        if checked is None:
            return invalid_result(widget, value, "true / false")
        return {"apply": lambda: widget.setChecked(checked), "expected": checked}
    if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
        integer = isinstance(widget, QSpinBox)
        number = as_number(value, integer=integer)
        if number is None:
            return invalid_result(widget, value, "int" if integer else "float")
        return {
            "apply": lambda: widget.setValue(number),
            "expected": number,
            "same": same_number(widget),
        }
    if isinstance(widget, QDateTimeEdit):
        return _prepare_date_time(widget, value)
    if isinstance(widget, QTabWidget):
        texts = [widget.tabText(i) for i in range(widget.count())]
        if is_index(value):
            if not 0 <= value < len(texts):
                return out_of_range(widget, value, len(texts))
            idx = value
        else:
            idx, error = only_item(widget, value, texts, "tab_not_found")
            if error is not None:
                return error
        if not widget.isTabEnabled(idx):
            return item_refused(widget, "item_disabled", f"tab {idx} is disabled")
        return {"apply": lambda: widget.setCurrentIndex(idx), "expected": idx, "index": idx}
    if isinstance(widget, QListWidget) and isinstance(value, str):
        # 整数の 0 ではなく MatchFlag を渡す（PyQt は 0 を型で弾く、#23）
        items = [i for i in widget.findItems(value, Qt.MatchFlag.MatchExactly) if not i.isHidden()]
        if not items:
            count = widget.count()
            items = [widget.item(i) for i in range(min(count, MAX_ITEM_ROWS))]
            texts = [item.text() for item in items if item is not None]
            return not_found_result("list_item_not_found", widget, value, texts)
        if len(items) > 1:
            return failure(
                "row_ambiguous",
                text=value,
                rows=sorted(widget.row(i) for i in items),
                hint="use the row number",
                widget=widget_summary(widget),
            )
        row = widget.row(items[0])
        refused = disabled_row(widget, widget.model().index(row, 0))
        if refused is not None:
            return refused
        return {
            "apply": lambda: widget.setCurrentRow(row),
            "expected": row,
            "target": QPersistentModelIndex(widget.model().index(row, 0)),
        }
    if isinstance(widget, (QListView, QTreeView, QTableView)):
        index, error = resolve_row(widget, value)
        if error is None and not (isinstance(value, dict) and "column" in value):
            index = enabled_cell(widget, index)
        error = error or disabled_row(widget, index)
        if error is not None:
            return error
        collapsed, error = collapsed_ancestors(widget, index)
        if error is not None:
            return error
        path = row_path(widget, index)
        # 行全体を選ぶ（QTableView.selectRow 相当）。setCurrentIndex だけだと
        # selectionBehavior によってはセル 1 つの選択になり、行の選択で動くホストの
        # 処理が進まない（#24）
        flags = (
            QItemSelectionModel.SelectionFlag.ClearAndSelect
            | QItemSelectionModel.SelectionFlag.Rows
        )
        persistent = QPersistentModelIndex(index)

        def apply() -> None:
            if not persistent.isValid():
                raise RuntimeError("the row was removed before it was selected")
            current = widget.model().index(
                persistent.row(), persistent.column(), persistent.parent()
            )
            expand_ancestors(widget, current)  # 人と同じく、畳まれた段を開いてから選ぶ
            widget.selectionModel().setCurrentIndex(current, flags)

        # 一番上の段の行は今まで通り番号、子の行は上の段からの番号の list（read_value）
        prepared = {
            "apply": apply,
            "expected": path[0] if len(path) == 1 else path,
            "target": persistent,
        }
        if collapsed:
            prepared["expanded"] = collapsed
        return prepared
    return failure("unsupported_widget_type", widget=widget_summary(widget))


def same_plain_text(after: Any, expected: Any) -> bool:
    """文章の欄の読み直しが、入れた文字と同じか。

    ``toPlainText()`` は、改行をどれも ``\\n`` に、改行しない空白をふつうの空白にして返す。
    """
    return _as_plain_text(after) == _as_plain_text(expected)


def _as_plain_text(text: Any) -> str:
    for given, returned in (
        ("\r\n", "\n"),
        ("\r", "\n"),
        ("\u2028", "\n"),
        ("\u2029", "\n"),
        ("\u00a0", " "),
    ):
        text = str(text).replace(given, returned)
    return text


def same_number(widget: Any) -> Any:
    """スピンボックスの読み直しの比べ方。

    ``0.1 + 0.2`` のような計算の誤差は同じとみなす。欄の小数の桁で丸まった値
    （2 桁の欄に 1.234）は、頼んだ値と違うので、これまでどおり失敗にする。
    """
    digits = widget.decimals() if isinstance(widget, QDoubleSpinBox) else 0
    slack = 10.0 ** -(digits + 3)
    return lambda after, expected: math.isclose(after, expected, rel_tol=1e-12, abs_tol=slack)


def prepare_cell_check(widget: Any, cell: Any, value: Any) -> dict:
    """表・ツリー・リストの行のチェックを付け外す前の確認（``cell`` 付きの値の設定）。

    人がそのチェックを押せるときだけ入れる：項目が有効（``ItemIsEnabled``）で、人が
    チェックできる（``ItemIsUserCheckable`` で、チェックの欄が出ている）、列が見えて
    いる。行の指定・隠した行・開けないツリーの扱いは ``click`` の ``cell`` と同じ。
    ``apply`` はモデルの ``setData``（``set_value`` の道。delegate がクリックで呼ぶのと
    同じなので ``itemChanged`` / ``dataChanged`` は出るが、``clicked`` は出ない）。
    ``check`` / ``uncheck`` は :func:`row_check_by_hand` で印の位置へのマウスに替える。
    """
    if not isinstance(widget, QAbstractItemView) or widget.model() is None:
        return failure("cell_needs_a_view", widget=widget_summary(widget))
    checked = as_bool(value)
    if checked is None:
        return invalid_result(widget, value, "true / false")
    index, error = resolve_row(widget, cell)
    if error is not None:
        return error
    summary = cell_summary(widget, index)
    if isinstance(widget, (QTableView, QTreeView)) and not column_shown(
        widget, column_header(widget), index.column()
    ):
        return failure("column_hidden", cell=summary, widget=widget_summary(widget))
    flags = index.flags()
    if not flags & Qt.ItemFlag.ItemIsEnabled:
        return failure("cell_disabled", cell=summary, widget=widget_summary(widget))
    state_now = check_state(index.data(Qt.ItemDataRole.CheckStateRole))
    # チェックの欄は、CheckStateRole に値のあるセルにだけ描かれる（QTreeWidgetItem は
    # 既定で ItemIsUserCheckable を持つが、欄が無ければ人には押せない）
    if not flags & Qt.ItemFlag.ItemIsUserCheckable or state_now is None:
        error = failure(
            "cell_not_checkable", cell=summary, check_state=state_now, widget=widget_summary(widget)
        )
        if not isinstance(widget, QListView):
            hint = "point at the column that has the check box with column"
            return add_details(error, hint=hint)
        return error
    collapsed, error = collapsed_ancestors(widget, index)
    if error is not None:
        return error
    persistent = QPersistentModelIndex(index)
    # Qt5 / Qt6 のどちらのモデルも CheckStateRole は番号で受ける
    state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
    number = int(getattr(state, "value", state))

    def current() -> Any:
        return widget.model().index(persistent.row(), persistent.column(), persistent.parent())

    def apply() -> None:
        if not persistent.isValid():
            raise RuntimeError("the row was removed before it was checked")
        target = current()
        scroll_to(widget, target)
        if not widget.model().setData(target, number, Qt.ItemDataRole.CheckStateRole):
            raise RuntimeError("the model refused the check state (setData returned False)")

    def read() -> str | None:
        if not persistent.isValid():
            return None
        return check_state(current().data(Qt.ItemDataRole.CheckStateRole))

    prepared: dict[str, Any] = {
        "apply": apply,
        "expected": "checked" if checked else "unchecked",
        "read": read,
        "cell": summary,
        "target": persistent,
    }
    if collapsed:
        prepared["expanded"] = collapsed
    return prepared


def _prepare_date_time(widget: Any, value: Any) -> dict:
    """日付・時刻の欄。実際のクラスで形を決める（#23）。

    形の違う文字は、入れる前に ``invalid_value`` で断る（無効な値を入れると Qt は
    黙って無視する）。
    """
    moment, form = date_time_value(widget, value)
    if moment is None:
        return invalid_result(widget, value, form)
    setter = {"date": "setDate", "time": "setTime"}.get(date_time_kind(widget), "setDateTime")
    return {
        "apply": lambda: getattr(date_time_api(widget), setter)(moment),
        "expected": moment.toString(form),
    }


def date_time_value(widget: Any, value: Any) -> tuple[Any, str]:
    """``value`` を部品の種類の値（``QDate`` / ``QTime`` / ``QDateTime``）にする。

    ``(値, 形)`` を返す。形が違えば値は None。
    """
    from qgis.PyQt.QtCore import QDate, QDateTime, QTime

    kind, form = {
        "date": (QDate, DATE_FORMAT),
        "time": (QTime, TIME_FORMAT),
        "datetime": (QDateTime, DATETIME_FORMAT),
    }[date_time_kind(widget)]
    moment = kind.fromString(str(value), form)
    return (moment if moment.isValid() else None), form


def prepare_file_path(widget: Any, value: Any) -> dict:
    """``QgsFileWidget`` にパスを入れる（#25）。

    ``setFilePath()`` で入れ、読み直しは ``filePath()``。どちらも QGIS の公開 API
    なので、中の入力欄の作りには依存しない。まだ無いパスも入れる（保存先や出力先の
    フォルダはこれから作る場所を指す）。複数ファイル（``GetMultipleFiles``）の
    list は受けない：まずは 1 つのパスだけ。
    """
    if not isinstance(value, str):
        return invalid_result(widget, value, "a single path (str)")
    path = value

    def same(after: Any, expected: Any) -> bool:
        # 区切り（\ と /）や末尾の区切りなど、同じ場所を指す表記の違いは失敗にしない
        if after == expected:
            return True
        if not isinstance(after, str):
            return False
        return os.path.normcase(os.path.normpath(after)) == os.path.normcase(
            os.path.normpath(expected)
        )

    return {"apply": lambda: widget.setFilePath(path), "expected": path, "same": same}
