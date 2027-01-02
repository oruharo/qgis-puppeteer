"""一覧・表・木の行を読む（``qgis_read_rows``）。"""

from __future__ import annotations

from typing import Any

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QAbstractItemView, QListView

from qgis_puppeteer.errors import failure
from qgis_puppeteer.qgis_tools.ui.convert import display_header, is_index, jsonable
from qgis_puppeteer.qgis_tools.ui.failures import invalid_result
from qgis_puppeteer.qgis_tools.ui.rows import (
    can_fetch_more,
    check_state,
    fetch_children,
    resolve_row,
)
from qgis_puppeteer.qgis_tools.ui.state import mask_result, resolve_actionable_widget
from qgis_puppeteer.qgis_tools.ui.widget import cell_summary, is_secret_widget, widget_summary

# read_rows が 1 回に返す行の上限（pytest 側は分けて読む）
_MAX_READ_ROWS = 1000

# read_rows の role の名前（ほかに Qt のロールの番号も受ける）
_ROLES = {
    "display": Qt.ItemDataRole.DisplayRole,
    "edit": Qt.ItemDataRole.EditRole,
    "user": Qt.ItemDataRole.UserRole,
    "check": Qt.ItemDataRole.CheckStateRole,
    "tooltip": Qt.ItemDataRole.ToolTipRole,
}


def read_rows(params: dict, iface: Any = None) -> dict:
    """表・ツリー・リストの行を、snapshot の上限（100 行）なしに読む。

    params:
        - ``selector``: 対象の view
        - ``start``: 読み始める行（既定 0）
        - ``max_rows``: 読む行の数（既定・上限 ``_MAX_READ_ROWS``）。残りは ``start`` を
          進めて読む
        - ``path``: ツリーの段（``cell`` の ``path`` と同じ形）。その段の子の行を読む
        - ``role``: 読む値。``"display"``（既定。表示の値）/ ``"edit"`` / ``"user"``
          （行に持たせた ID など）/ ``"check"``（``checked`` / ``unchecked`` /
          ``partial``、チェックの無いセルは None）/ ``"tooltip"``、または Qt のロールの番号
        - ``cell``: 1 つのセルだけ読む（``click`` の ``cell`` と同じ形。:func:`resolve_row`）。
          ``start`` / ``max_rows`` / ``path`` とは一緒に使わない

    Returns:
        ``{"success": True, "columns": [...], "rows": [[...]], "row_count": n,
        "start": s}``。リストは 1 列（表示している列）で ``columns`` は無い。
        隠した行も読む（データとして読むため。``setRowHidden`` は、snapshot の
        ``hidden_rows`` で見る）。モデルがまだ読んでいない行があれば ``more_rows: True``
        （``row_count`` は読んだ分だけ。``start`` を進めて呼ぶと、続きを読む）。
        ``cell`` 付きなら ``{"success": True, "cell": {"row", "column", ...}, "value": 値}``
        （行を探す規則は ``click`` と同じなので、隠した行は ``row_hidden``）。
        秘密を並べる表（:func:`is_secret_widget`）の値は None にして ``masked: True``。
    """
    del iface
    # 読むだけなので、無効な（灰色の）表も読む
    widget, error = resolve_actionable_widget(params.get("selector") or {}, operation="read")
    if error is not None:
        return error
    if not isinstance(widget, QAbstractItemView) or widget.model() is None:
        return failure("not_an_item_view", widget=widget_summary(widget))
    start = params.get("start", 0)
    max_rows = params.get("max_rows", _MAX_READ_ROWS)
    if not is_index(start) or start < 0:
        return invalid_result(widget, start, "start: a non-negative integer")
    if max_rows is None:
        max_rows = _MAX_READ_ROWS
    if not is_index(max_rows) or max_rows < 0:
        return invalid_result(widget, max_rows, "max_rows: a non-negative integer")
    role_name = params.get("role", "display")
    if is_index(role_name):
        role = role_name
    elif role_name in _ROLES:
        role = _ROLES[role_name]
    else:
        return invalid_result(
            widget, role_name, f"role: one of {sorted(_ROLES)} or a Qt role number"
        )
    model = widget.model()
    if params.get("cell") is not None:
        return _read_cell(widget, params, role)
    parent = widget.rootIndex()
    if params.get("path") is not None:
        index, error = resolve_row(widget, {"path": params["path"]})
        if error is not None:
            return mask_result(widget, error)
        parent = model.index(index.row(), 0, index.parent())
    fetch_children(model, parent)
    total = model.rowCount(parent)
    is_list = isinstance(widget, QListView)
    columns = [widget.modelColumn()] if is_list else list(range(model.columnCount(parent)))
    end = min(total, start + min(max_rows, _MAX_READ_ROWS))

    def value(row: int, column: int) -> Any:
        try:
            data = model.index(row, column, parent).data(role)
        except Exception:  # noqa: BLE001 - 読めないセルは None
            return None
        return _role_value(data, role)

    result: dict[str, Any] = {
        "success": True,
        "rows": [[value(r, c) for c in columns] for r in range(start, end)],
        "row_count": total,
        "start": start,
    }
    if can_fetch_more(model, parent):
        result["more_rows"] = True
    if not is_list:
        result["columns"] = [display_header(model, c) for c in columns]
    if is_secret_widget(widget):
        result["rows"] = [[None] * len(columns) for _ in result["rows"]]
        result["masked"] = True
    return result


def _read_cell(widget: QAbstractItemView, params: dict, role: Any) -> dict:
    """``read_rows`` の ``cell`` 付き：1 つのセルの値を読む。"""
    mixed = [k for k in ("max_rows", "path") if params.get(k) is not None]
    if params.get("start") not in (None, 0):
        mixed.insert(0, "start")
    if mixed:
        return invalid_result(widget, params["cell"], f"cell without {', '.join(mixed)}")
    index, error = resolve_row(widget, params["cell"])
    if error is not None:
        return mask_result(widget, error)
    try:
        data = index.data(role)
    except Exception:  # noqa: BLE001 - 読めないセルは None
        data = None
    result: dict[str, Any] = {
        "success": True,
        "cell": cell_summary(widget, index),
        "value": _role_value(data, role),
    }
    return mask_result(widget, result)


def _role_value(data: Any, role: Any) -> Any:
    """セルの値を返す形にする。チェックは ``checked`` / ``unchecked`` / ``partial``。"""
    if role == Qt.ItemDataRole.CheckStateRole:
        return check_state(data)
    return jsonable(data)
