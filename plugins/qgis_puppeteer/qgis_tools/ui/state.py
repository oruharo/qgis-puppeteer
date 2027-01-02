"""部品が操作できる状態か（見える・覆われていない・無効でない）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QTableView,
    QTreeView,
    QWidget,
)

from qgis_puppeteer.errors import failure, is_failure
from qgis_puppeteer.qgis_tools.qt_objects import real
from qgis_puppeteer.qgis_tools.ui.find import (
    find_widget,
    front_window,
    is_not_covered_by_modal,
)
from qgis_puppeteer.qgis_tools.ui.widget import (
    cell_summary,
    column_header,
    column_shown,
    file_widget_read_only,
    is_file_widget,
    is_secret_widget,
    remember_secret_fields,
    widget_summary,
)

# 操作の直前に Worker が確かめる条件（ADR-0007 D2.3）。名前は ``actionability`` の鍵。
# ``qgis_inspect_widget`` の ``actionable`` も同じ条件で決めるので、Locator が
# 待ち終えたあとに Worker が別の理由で断るのは、その間に状態が変わったときだけになる。
REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "click": ("visible", "not_covered", "enabled"),
    "close": ("visible", "not_covered", "enabled"),
    "fill": ("visible", "not_covered", "enabled", "editable"),
    "select": ("visible", "not_covered", "enabled", "editable"),
    "check": ("visible", "not_covered", "enabled", "editable"),
    "uncheck": ("visible", "not_covered", "enabled", "editable"),
    # 状況作りは見えるか・覆われているかを確かめない（見えていないタブの欄に前提を入れる、D5）
    "set_value": ("enabled", "editable"),
    # 欄を離れるだけ。フォーカスがその中に無ければ何もしない（ADR-0007 D4）
    "blur": (),
    # キーを押す：人がその部品を押してから打つのと同じ（ADR-0007 D6）
    "press": ("visible", "not_covered", "enabled"),
    "read": (),
}

# 満たさない条件 → 断る理由。どれも待てば直る（qgis_puppeteer.errors.RETRYABLE_ERRORS）
# hint は人の操作で直す道だけ。set_value は勧めない（ADR-0007 D10）
_BLOCKED: dict[str, tuple[str, str, str | None]] = {
    "visible": (
        "widget_not_visible",
        "the widget is not shown (another tab, a hidden panel or window); a person cannot reach it",
        "open the tab or panel that holds it as a person would, "
        'or wait with qgis_wait_for(until="actionable")',
    ),
    "not_covered": (
        "widget_covered",
        "a modal dialog is open over the widget; a person would have to close it first",
        "answer or close the dialog in covered_by first (a dialog handler can answer it), "
        'or wait with qgis_wait_for(until="actionable")',
    ),
    "enabled": ("widget_disabled", "the widget is disabled", None),
    "editable": ("widget_readonly", "the widget is read-only", None),
}


def resolve_actionable_widget(selector: dict, *, operation: str) -> tuple[Any, dict | None]:
    """selector を解決し、``operation`` の条件（``REQUIREMENTS``）を確かめる。

    `find_widget` 失敗時のエラーコード変換（``selector_ambiguous`` /
    ``invalid_selector`` / ``widget_not_found``）と、:func:`blocked_result` の確かめをまとめる。

    Returns:
        成功時は ``(widget, None)``（``QWidget`` か ``QAction``）、失敗時は ``(None, error_dict)``。
        ``error_dict`` は :mod:`qgis_puppeteer.errors` の形で、
        そのまま RPC 応答として返せる。
    """
    widget, diagnostics = find_widget(selector)
    if widget is None:
        # Strict mode の ambiguous と書き間違いは別エラーコードで返す（caller / Locator が
        # 「selector を直せ」と即判断できるよう）
        reason = diagnostics.get("reason")
        known = reason in ("selector_ambiguous", "invalid_selector")
        return None, failure(
            reason if known else "widget_not_found",
            diagnostics["message"] if reason == "invalid_selector" else None,
            diagnostics=diagnostics,
        )
    blocked = blocked_result(widget, operation)
    if blocked is not None:
        return None, blocked
    return widget, None


def blocked_result(widget: Any, operation: str) -> dict | None:
    """``operation`` の条件のうち、``widget`` が満たさない最初のものを失敗にする。

    人にできない操作は Worker で断る（ADR-0007 D2.3）。Locator は自分の側で待つが、
    MCP からの呼び出しも同じに守るため。``wait=False`` で積んだ処理は、実行するときにも
    呼ぶ（前に積んだ処理が ``exec()`` のダイアログを開いていることがある）。
    満たしていれば None。
    """
    if operation != "read":
        window = widget.window() if isinstance(widget, QWidget) else front_window()
        if window is not None:
            remember_secret_fields(window)  # これから「表示する」を押すのかもしれない
    state = actionability(widget)
    for name in REQUIREMENTS[operation]:
        if state[name]:
            continue
        code, message, hint = _BLOCKED[name]
        details: dict[str, Any] = {"widget": widget_summary(widget)}
        if hint is not None:
            details["hint"] = hint
        if name == "not_covered":
            modal = real(QApplication.activeModalWidget())
            if modal is not None:
                details["covered_by"] = {**widget_summary(modal), "title": modal.windowTitle()}
        return failure(code, message, **details)
    return None


def recheck_then(widget: Any, operation: str, fn: Callable[[], Any]) -> Callable[[], Any]:
    """``wait=False`` で積む処理：実行するときに、できる状態かを確かめ直す。"""

    def run() -> Any:
        error = blocked_result(widget, operation)
        if error is not None:
            return error
        return fn()

    return run


def actionability(widget: Any) -> dict[str, bool]:
    """``widget`` が見えているか・覆われていないか・有効か・書き込めるか。

    ``qgis_inspect_widget`` と :func:`blocked_result` が同じ判断をするための 1 か所。
    QAction は QWidget でないので isVisible/isEnabled が無いことがある。
    """
    try:
        visible = bool(widget.isVisible()) if hasattr(widget, "isVisible") else True
    except Exception:  # noqa: BLE001 - Qt 側で例外は想定外だが防御的に
        visible = False
    try:
        enabled = bool(widget.isEnabled()) if hasattr(widget, "isEnabled") else True
    except Exception:  # noqa: BLE001
        enabled = False
    return {
        "visible": visible,
        "not_covered": is_not_covered_by_modal(widget),
        "enabled": enabled,
        "editable": _widget_is_writable(widget),
    }


def covered_point(target: QWidget, pos: Any) -> dict | None:
    """``target`` の ``pos`` を人が押したら、別の widget に当たるか（#33）。

    当たるなら ``point_covered`` の失敗（覆っている widget の要約付き）、当たらなければ
    None。その点で一番上にある widget は ``QApplication.widgetAt()`` で見る（別の窓が
    重なっていても分かる）。取れなければ、その窓の ``childAt()``。

    - ``target`` 自身と、その子（表のセルに開いた編集の部品など）は覆っていないとみなす
    - ``WA_TransparentForMouseEvents`` の widget は人のクリックも通すので、
      ``widgetAt`` / ``childAt`` が飛ばす（覆っているとみなさない）
    - 一番上の widget が分からないとき（画面の外など）は、断らない
    """
    point = pos.toPoint() if hasattr(pos, "toPoint") else pos
    global_pos = target.mapToGlobal(point)
    hit = real(QApplication.widgetAt(global_pos))
    if hit is None:
        window = target.window()
        local = window.mapFromGlobal(global_pos)
        if window.rect().contains(local):
            hit = real(window.childAt(local)) or window
    if hit is None or hit is target or target.isAncestorOf(hit):
        return None
    return failure(
        "point_covered",
        "another widget is on top of the point; a person would click that instead",
        pixel=[point.x(), point.y()],
        covered_by=widget_summary(hit),
        widget=widget_summary(target),
    )


def visible_cell(view: QAbstractItemView, index: Any) -> Any:
    """``index`` の列が隠れていれば、同じ行の見えている最初の列（画面の並び順）。

    隠れているかは ``column_shown`` で見る（幅 0 の列も隠れている）。見えている列が
    1 つも無ければ None。リストは列を隠せないのでそのまま。
    """
    if not isinstance(view, (QTableView, QTreeView)):
        return index
    header = column_header(view)
    if column_shown(view, header, index.column()):
        return index
    model = view.model()
    for visual in range(header.count()):
        column = header.logicalIndex(visual)
        if column_shown(view, header, column):
            return model.index(index.row(), column, index.parent())
    return None


def mask_result(widget: Any, result: dict) -> dict:
    """秘密の欄の結果から、値を外に出さないように伏せる。

    失敗の結果は、頼まれた値（``value`` / ``text``）や、ほかの行の中身（``available``）も
    持つので落とす。
    """
    if not is_secret_widget(widget):
        return result
    values = result["details"] if is_failure(result) else result
    for key in ("prior_value", "value_after", "expected", "value"):
        if key in values:
            values[key] = None
    for key in ("requested", "text", "available", "candidates"):
        values.pop(key, None)
    values["masked"] = True
    return result


def enabled_cell(view: QAbstractItemView, index: Any) -> Any:
    """行の中で選べるセル。``index`` のセルが有効ならそのまま、無効なら見えている有効なセル。

    番号の列だけを無効にした表でも、行は選べる。1 つも無ければ ``index``。
    """
    cell = visible_cell(view, index) or index
    if cell.flags() & Qt.ItemFlag.ItemIsEnabled:
        return index
    if not isinstance(view, (QTableView, QTreeView)):
        return index
    header = column_header(view)
    for visual in range(header.count()):
        column = header.logicalIndex(visual)
        if not column_shown(view, header, column):
            continue
        other: Any = view.model().index(index.row(), column, index.parent())
        if other.flags() & Qt.ItemFlag.ItemIsEnabled:
            return other
    return index


def disabled_row(view: QAbstractItemView, index: Any) -> dict | None:
    """行のセル（画面で押すセル）が無効なら ``cell_disabled``。選んでも Qt が選ばない。"""
    cell = visible_cell(view, index) or index
    if cell.flags() & Qt.ItemFlag.ItemIsEnabled:
        return None
    return failure("cell_disabled", cell=cell_summary(view, cell), widget=widget_summary(view))


def item_refused(widget: Any, error: str, message: str) -> dict:
    """人には選べない項目・タブ（無効・隠れている）。待てば直る（D2.5）。"""
    return failure(error, message, widget=widget_summary(widget))


def _widget_is_writable(widget: Any) -> bool:
    """`fill()` 系操作で値を書き込めるかを判定（ADR-0002 Roadmap "editable"）。

    ``isReadOnly()`` を持つ widget（QLineEdit / QTextEdit / QPlainTextEdit /
    QSpinBox / QDoubleSpinBox / QDateTimeEdit 等）は ``not isReadOnly()`` を
    返す。``isReadOnly`` を持たない widget（QComboBox / QCheckBox / QPushButton
    / QListWidget など）は「読み取り専用」の概念がない（または ``setCurrentXxx``
    系で操作する経路）ので ``True`` を返す。

    QAction も該当しないので True。

    False なら値の操作は ``widget_readonly`` で断る。Qt の setter（``setText`` /
    ``setValue``）は readOnly の欄にも値を入れる（no-op ではない）ので、人が打てない欄は
    こちらで断る。``set_value`` も同じ（ADR-0007 D5）。
    """
    if hasattr(widget, "isReadOnly"):
        try:
            return not bool(widget.isReadOnly())
        except Exception:  # noqa: BLE001
            return True
    if is_file_widget(widget):
        return not file_widget_read_only(widget)
    return True
