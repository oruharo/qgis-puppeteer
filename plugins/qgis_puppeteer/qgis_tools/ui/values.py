"""値を入れる命令の入口（fill / select / check / uncheck / set_value / blur）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDoubleSpinBox,
    QLineEdit,
    QPlainTextEdit,
    QRadioButton,
    QSpinBox,
    QTabWidget,
    QTextEdit,
)

from qgis_puppeteer.errors import add_details, failure, is_failure
from qgis_puppeteer.qgis_tools import queued
from qgis_puppeteer.qgis_tools.qt_objects import real, watching
from qgis_puppeteer.qgis_tools.ui.by_hand import (
    leave_field,
    prepare_fill,
    prepare_select,
    prepare_toggle,
    row_check_by_hand,
    typing_field,
    window_keys,
)
from qgis_puppeteer.qgis_tools.ui.set_api import prepare_cell_check, prepare_widget_value
from qgis_puppeteer.qgis_tools.ui.state import (
    blocked_result,
    mask_result,
    recheck_then,
    resolve_actionable_widget,
)
from qgis_puppeteer.qgis_tools.ui.widget import (
    is_checkable_group,
    is_file_widget,
    read_value,
    widget_summary,
)
from qgis_puppeteer.qgis_tools.ui.window import acting_as_a_person, is_within


def fill(
    selector: dict,
    value: Any,
    iface: Any = None,
    *,
    wait: bool = True,
    verify: bool = True,
    commit: bool = True,
) -> dict:
    """人と同じく入力欄に打つ（ADR-0007 D1 の人の操作の段、D3・D4）。

    入力欄（``QLineEdit`` / ``QTextEdit`` / ``QPlainTextEdit``）、スピンボックス、日付・時刻、
    QGIS の ``QgsFileWidget`` が相手。ほかの部品は ``wrong_method`` で断る。
    値の形と ``wait`` / ``verify`` は :func:`set_value` と同じ。

    人がその欄を押し、全体を選んで打ち、欄を離れたのと同じ道を通る（窓をアクティブにし、
    ``selectAll()`` → ``insert()``、補完の一覧を閉じて ``clearFocus()``）。``textEdited`` と、
    離れたときの ``editingFinished`` が出る。validator・``maxLength``・``inputMask`` も
    人と同じく効く（受け付けない文字は入らず、読み直しで ``value_not_applied``）。
    スピンボックスは ``textFromValue``、日付・時刻は部品の locale と表示の書式で打つ。
    表示の書式で表せない日付・時刻（2 桁の年など）とリンク表示の ``QgsFileWidget`` は、
    人の道が無いので ``no_user_path``（前提を入れるなら :func:`set_value`）。
    欄を離れるときに途中の入力（validator が「途中」と見る、``inputMask`` が埋まって
    いない）なら、確定の合図が出ないので ``input_not_acceptable``。
    操作のあと、元のアクティブな窓とフォーカスへ戻す（D8。結果の ``window_restored``）。

    Args:
        commit: False なら欄を離れずに残る（補完の候補を見る、``Enter`` で確定する
            など）。読み直すのは欄の文字。窓とフォーカスは戻さない。離れるには :func:`blur`。
    """
    del iface
    return _value_operation("fill", selector, value, wait=wait, verify=verify, commit=commit)


def blur(selector: dict, iface: Any = None) -> dict:
    """欄を離れる（``fill(commit=False)`` のあと。ADR-0007 D4）。

    :func:`fill` の確定と同じく、補完の一覧を閉じてから ``clearFocus()`` する。途中の
    入力なら ``input_not_acceptable``。フォーカスがその部品の中に無ければ何もしない
    （``left: False``）。離れたあと、元のアクティブな窓とフォーカスへ戻す（離れた欄へは
    戻さない）。
    """
    del iface
    widget, error = resolve_actionable_widget(selector, operation="blur")
    if error is not None:
        return add_details(error, operation="blur")
    result: dict[str, Any] = {
        "success": True,
        "operation": "blur",
        "widget": widget_summary(widget),
        "left": False,
    }
    focus = real(QApplication.focusWidget())
    if focus is None or not is_within(focus, widget):
        return result
    with acting_as_a_person(widget, restore=True) as info:
        refused = leave_field(widget, typing_field(widget))
    result.update(left=True, value_after=read_value(widget), **window_keys(info))
    if refused is not None:
        del result["success"]
        result = add_details(refused, **result)
    return mask_result(widget, result)


def select(
    selector: dict, value: Any, iface: Any = None, *, wait: bool = True, verify: bool = True
) -> dict:
    """コンボの項目・タブ・表やツリーやリストの行を、人と同じ道で選ぶ（人の操作の段、D3）。

    ほかの部品は ``wrong_method`` で断る。値の形は :func:`set_value` と同じ
    （項目の文字か番号、タブの名前か番号、行の番号か ``{"text", "column"}`` か
    ``{"path": [...]}``）。

    コンボは一覧を開いて項目に Return（``activated`` が出る。同じ項目でも選び直す）、
    タブはタブバーのその位置、行はセルの位置にマウス（``clicked`` が出る。複数選択で
    もう選ばれている行は押さない）。無効な項目・タブは ``item_disabled``、隠れた項目・
    タブ（スクロールで見えていないタブも）は ``item_hidden``。``QgsCheckableComboBox`` は
    ``no_user_path``。道のあとの状態が合わない下位クラスは ``user_path_failed``
    （setter には切り替えない）。操作のあと、元のアクティブな窓とフォーカスへ戻す。
    """
    del iface
    return _value_operation("select", selector, value, wait=wait, verify=verify)


def check(
    selector: dict, iface: Any = None, *, wait: bool = True, verify: bool = True, cell: Any = None
) -> dict:
    """チェックボックス・ラジオボタン・チェックの付く ``QGroupBox``、または ``cell`` の行の
    チェックを付ける（人の操作の段）。

    人と同じく押す（``clicked`` が出る）：部品は ``click()``（三状態なら付くまで最大 2 回）、
    枠と行はチェックの印の位置にマウス。すでに付いていれば何もしない。操作のあと、元の
    アクティブな窓とフォーカスへ戻す。
    """
    del iface
    return _value_operation("check", selector, True, wait=wait, verify=verify, cell=cell)


def uncheck(
    selector: dict, iface: Any = None, *, wait: bool = True, verify: bool = True, cell: Any = None
) -> dict:
    """チェックボックス・チェックの付く ``QGroupBox``、または ``cell`` の行のチェックを外す
    （人の操作の段）。

    押し方は :func:`check` と同じ。グループの中で排他のラジオボタンは、押しても外れない
    ので ``value_not_applied``。
    """
    del iface
    return _value_operation("uncheck", selector, False, wait=wait, verify=verify, cell=cell)


def set_value(
    selector: dict,
    value: Any,
    iface: Any = None,
    *,
    wait: bool = True,
    verify: bool = True,
    cell: Any = None,
) -> dict:
    """プログラムから値を入れる（ADR-0007 D1 の状況作りの段。テストの前提を作るとき専用）。

    部品の setter を呼ぶ。人の操作の合図（``activated`` / ``textEdited`` /
    ``editingFinished`` / ``clicked`` など）は出ず、アプリは人が操作したときのようには
    反応しない。見えるか・モーダルに覆われているかは確かめない（見えていないタブの欄に
    前提を入れられる）。無効・読み取り専用は断る。入力欄の ``isModified()`` は False に
    なり、元に戻す履歴は消える（setter と同じ）。

    Handles common input widgets: QLineEdit, QTextEdit/QPlainTextEdit,
    QComboBox, QCheckBox/QRadioButton, a checkable QGroupBox,
    QSpinBox/QDoubleSpinBox, date/time editors, QTabWidget (selects tab),
    list/tree/table views (selects a row: by number, or
    ``{"text": セルの文字, "column": 見出し}``, or a tree's child row by
    ``{"path": [...]}`` (#30), opening collapsed parents; the whole row is
    selected and ``currentChanged`` / ``selectionChanged`` fire, #24), and QGIS's
    QgsFileWidget (a path, through ``setFilePath()``; #25).

    入れる前に確かめられることは確かめて断る（範囲外の番号は
    ``index_out_of_range``、形の違う値は ``invalid_value``、候補に無い文字は
    ``*_not_found``、無効な項目・タブは ``item_disabled``、無効な行は ``cell_disabled``。
    隠れた項目・タブは選べるが、隠れた行は ``row_hidden``）。入れたあとは値を読み直して
    ``value_after`` に返し、頼んだ値と違えば ``value_not_applied`` で失敗にする（Qt が
    黙って丸めた・切り詰めた・無視した場合、#23）。

    Args:
        selector: See ``find_widget``.
        value: Value to set. Type interpretation depends on widget class.
        iface: Unused.
        wait: False なら、値を入れる処理を Qt のイベントループに積んですぐ返す
            （#21）。値の変更に結ばれた処理が ``exec()`` の確認を出す場合用。
            ``prior_value`` は積む前に読み、入れる前の確認の失敗はその場で返す。
            入れたあとの失敗（``value_not_applied`` など）は、戻り値ではなく
            recent_exceptions に残る。
        verify: False なら、入れたあとに頼んだ値と比べない（``value_after`` は返す）。
            値を自分で直す欄（表示用に日付を整形する ``QLineEdit`` の派生など）に
            使う。比べるかどうかをクラスでは分けない：部品ごとの一覧を持つと、
            部品の増減や版ごとの違いに追われるので、ホストの部品の知識は利用側に置く。
        cell: 表・ツリー・リストの行のチェックを付け外す（``value`` は true / false）。
            行の指定は ``click`` の ``cell`` と同じ（:func:`resolve_row`）。人がそのセルの
            チェックを押せるとき（項目が有効で ``ItemIsUserCheckable``、列が見えている）
            だけ、モデルの ``setData(..., CheckStateRole)`` で入れる。``itemChanged`` /
            ``dataChanged`` は出るが、人のクリックの ``clicked`` は出ない。畳まれた段は開く
            （``expanded``）。
            値は ``"checked"`` / ``"unchecked"`` / ``"partial"`` の文字で返る。

    Returns:
        Dictionary with success flag, prior value, value after, and widget metadata.
        For a secret field (`is_secret_widget`) ``prior_value`` and
        ``value_after`` are None and ``masked`` is True, so that callers that log
        calls can drop ``value``. ``wait=False`` では ``queued: True`` が付き、
        ``value_after`` は無い。
    """
    del iface
    return _value_operation("set_value", selector, value, wait=wait, verify=verify, cell=cell)


# 人の操作の段の値の操作が相手にする部品の種類（ADR-0007 D2.3）。合わなければ wrong_method
_FITS = {"fill": "input", "select": "choice", "check": "toggle", "uncheck": "toggle"}

_METHOD_FOR = {"input": "fill", "choice": "select", "toggle": "check / uncheck"}


def _value_operation(
    operation: str,
    selector: dict,
    value: Any,
    *,
    wait: bool,
    verify: bool,
    cell: Any = None,
    commit: bool = True,
) -> dict:
    """値の操作の本体。部品と操作が合うか・人にできるかを確かめてから入れる。

    結果には、呼ばれた操作の名前を ``operation`` に入れる（記録から何をしたかが分かる）。
    """
    widget, error = resolve_actionable_widget(selector, operation="read")
    if error is None and operation in _FITS:
        error = _wrong_method(widget, operation, cell)
    if error is None:
        error = blocked_result(widget, operation)
    if error is not None:
        result = error
    else:
        prepared = _prepare(widget, value, cell, operation=operation, commit=commit)
        if is_failure(prepared):
            result = mask_result(widget, prepared)
        elif wait:
            result = _set_and_verify(widget, value, prepared, verify=verify)
        else:
            result = _queue_widget_value(
                widget, value, prepared, verify=verify, operation=operation
            )
    if is_failure(result):
        return add_details(result, operation=operation)
    return {**result, "operation": operation}


def _value_kind(widget: Any, cell: Any) -> str | None:
    """値の操作から見た部品の種類：``input`` / ``choice`` / ``toggle``。扱えなければ None。"""
    if cell is not None:
        return "toggle"  # 行のチェック（表・ツリー・リストでなければ prepare_cell_check が断る）
    if is_file_widget(widget) or isinstance(
        widget, (QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QDateTimeEdit)
    ):
        return "input"
    if isinstance(widget, (QComboBox, QTabWidget, QAbstractItemView)):
        return "choice"
    if isinstance(widget, (QCheckBox, QRadioButton)) or is_checkable_group(widget):
        return "toggle"
    return None


def _wrong_method(widget: Any, operation: str, cell: Any) -> dict | None:
    """操作と部品が合わなければ ``wrong_method``（待っても直らない）。

    Playwright と同じく、合わない要素への ``fill`` / ``select`` / ``check`` は失敗にする。
    これまでは値と部品の種類から道を決めたので、``check()`` を入力欄に呼ぶと "True" が
    入って成功していた。扱えない部品は、ここでは断らず入れる前の確認
    （``unsupported_widget_type``）に任せる。
    """
    kind = _value_kind(widget, cell)
    if kind is None or kind == _FITS[operation]:
        return None
    hint = f"use {_METHOD_FOR[kind]}"
    if isinstance(widget, QAbstractItemView):
        hint += " for a row, or pass cell= to check / uncheck a row's check box"
    return failure(
        "wrong_method",
        f"{operation} does not fit a {type(widget).__name__}",
        hint=hint,
        widget=widget_summary(widget),
    )


def _queue_widget_value(
    widget: Any, value: Any, prepared: dict, *, verify: bool, operation: str
) -> dict:
    """``wait=False`` の値の操作：入れる前の確認は済んでいる。残りを積む。"""
    prior = _reader(widget, prepared)()

    def run() -> dict:
        return _set_and_verify(widget, value, prepared, verify=verify)

    queued.run_later(recheck_then(widget, operation, run), what=f"qgis_{operation}", target=widget)
    result: dict[str, Any] = {
        "success": True,
        "queued": True,
        "widget": widget_summary(widget),
        "prior_value": prior,
    }
    if "cell" in prepared:
        result["cell"] = prepared["cell"]
    if prepared.get("expanded"):
        result["expanded"] = prepared["expanded"]
    return mask_result(widget, result)


def _prepare(widget: Any, value: Any, cell: Any, *, operation: str, commit: bool) -> dict:
    """入れる前の確認。``cell`` 付きは行のチェック（:func:`prepare_cell_check`）。

    人の操作の段（``fill`` / ``select`` / ``check`` / ``uncheck``）は人の道、``set_value`` は
    setter の道。人の道も、値の形・候補・範囲の確かめと読み直しは setter の道と同じ。
    """
    if cell is not None:
        prepared = prepare_cell_check(widget, cell, value)
        if operation == "set_value" or is_failure(prepared):
            return prepared
        return {**prepared, "apply": row_check_by_hand(widget, prepared)}
    if operation == "fill":
        return prepare_fill(widget, value, commit=commit)
    if operation == "select":
        return prepare_select(widget, value)
    if operation in ("check", "uncheck"):
        return prepare_toggle(widget, value)
    return prepare_widget_value(widget, value)


def _reader(widget: Any, prepared: dict) -> Callable[[], Any]:
    """値を読む処理。行のチェックは ``prepared["read"]``、ほかは :func:`read_value`。"""
    return prepared.get("read") or (lambda: read_value(widget))


def _set_and_verify(widget: Any, value: Any, prepared: dict, *, verify: bool) -> dict:
    """``prepared["apply"]`` で値を入れ、読み直して ``prepared["expected"]`` と比べる。"""
    result = _applied(widget, value, prepared, verify=verify)
    if is_failure(result) and result["error"] == "widget_gone":
        return result  # 消えた部品には触れない。値は結果に入れていない
    return mask_result(widget, result)


def _applied(widget: Any, value: Any, prepared: dict, *, verify: bool) -> dict:
    read = _reader(widget, prepared)
    prior = read()
    summary = widget_summary(widget)
    with watching(widget) as gone:
        try:
            outcome = prepared["apply"]()
        except Exception as exc:  # noqa: BLE001 - Qt / 利用側の slot の失敗を返す
            outcome = failure("set_value_failed", str(exc))
    if gone[0]:
        # もう触れない。入ったかどうかも確かめられない
        return failure(
            "widget_gone", "the widget was deleted while its value was being set", widget=summary
        )
    if is_failure(outcome) and outcome["error"] == "set_value_failed":
        return add_details(outcome, widget=summary)
    after = read()
    # 人の道は、アクティブにした窓などを足す。途中の入力などは失敗の dict で返す
    extra = outcome if isinstance(outcome, dict) else {}
    if is_failure(extra):
        return add_details(
            extra, prior_value=prior, value_after=after, widget=widget_summary(widget)
        )
    result: dict[str, Any] = {
        "success": True,
        "widget": widget_summary(widget),
        "prior_value": prior,
        "value_after": after,
        **extra,
    }
    if "cell" in prepared:
        result["cell"] = prepared["cell"]
    if isinstance(widget, QLineEdit) and widget.validator() is not None:
        # setText は validator を通さない。入った文字が受け付けられる形かを添える
        result["acceptable_input"] = widget.hasAcceptableInput()
    if prepared.get("expanded"):
        result["expanded"] = prepared["expanded"]  # 選ぶために開いたツリーの段（#30）
    expected = prepared["expected"]
    same = prepared.get("same", lambda a, b: a == b)
    if verify and not same(after, expected):
        return failure(
            "value_not_applied",
            requested=value,
            expected=expected,
            value_after=after,
            prior_value=prior,
            **({"cell": prepared["cell"]} if "cell" in prepared else {}),
            **({"index_after": widget.currentIndex()} if isinstance(widget, QComboBox) else {}),
            widget=widget_summary(widget),
        )
    return result
