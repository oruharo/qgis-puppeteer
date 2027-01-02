"""一覧・表・木の行と、そのチェック。"""

from __future__ import annotations

import logging
from typing import Any

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QAbstractItemView, QListView, QTableView, QTreeView

from qgis_puppeteer.errors import add_details, failure
from qgis_puppeteer.qgis_tools.ui.convert import display_header, is_index, jsonable
from qgis_puppeteer.qgis_tools.ui.failures import invalid_result, out_of_range
from qgis_puppeteer.qgis_tools.ui.widget import (
    column_header,
    column_shown,
    row_hidden,
    row_path,
    widget_summary,
)

logger = logging.getLogger(__name__)

_CHECK_STATES = {0: "unchecked", 1: "partial", 2: "checked"}


def check_state(data: Any) -> str | None:
    """CheckStateRole の値を名前にする（チェックの無いセルは None）。

    Qt6 の PyQt は ``Qt.CheckState`` の enum で返すので、番号は ``value`` から読む。
    """
    if data is None:
        return None
    number = getattr(data, "value", data)
    try:
        return _CHECK_STATES.get(int(number), str(data))
    except (TypeError, ValueError):
        return str(data)


def resolve_row(view: QAbstractItemView, spec: Any) -> tuple[Any, dict | None]:
    """表・ツリー・リストの行の指定を ``QModelIndex`` にする（#24）。

    ``spec`` は行の番号か、``{"row": N}`` / ``{"text": セルの文字, "column": 見出しの
    名前か番号}`` / ``{"path": [段, ...], "column": ...}``（#30）。``column`` を省くと
    全列から探す。文字は画面に出ている文字との完全一致（``_cell_matches``）。
    ``path`` はツリーの子の行を、上の段から順に文字か番号で指す（``_resolve_path``）。

    - ``row`` は今、画面に並んでいる順の番号（``QTableWidget`` は並べ替え後の行、
      ``QTableView`` に代理のモデルがあれば代理のモデルの行）
    - ``setRowHidden`` で隠した行は、文字の候補から外す。``row`` で指せば
      ``row_hidden`` で断る（人には見えない行を選ばないため）
    - 複数の行に当たれば ``row_ambiguous``（当たった行の番号付き）
    - 知らないキーは ``invalid_value``
    - ``row`` / ``text`` はツリーの一番上の段だけ。子の行は ``path`` で指す

    Returns:
        ``(index, None)`` か ``(None, error_dict)``。``index`` の列は、``column``
        指定ならその列、文字で当てたならその列、どちらでもなければ画面で最初に
        見えている列（``_first_column``）。
    """
    model = view.model()
    if model is None:
        return None, failure("no_model", widget=widget_summary(view))
    if is_index(spec):
        spec = {"row": spec}
    if not isinstance(spec, dict) or len({"row", "text", "path"} & set(spec)) != 1:
        return None, invalid_result(
            view, spec, '{"row": N}, {"text": ..., "column": ...} or {"path": [...]}'
        )
    unknown = [key for key in spec if key not in ("row", "text", "path", "column")]
    if unknown:
        # 黙って無視すると、列の指定を書き間違えたときに別の列に当たる
        return None, {
            **invalid_result(
                view, spec, '{"row": N}, {"text": ..., "column": ...} or {"path": [...]}'
            ),
            "message": f"unknown keys {unknown}; use row, text, path and column",
        }
    if "path" in spec:
        return _resolve_path(view, model, spec)
    return _resolve_in(view, model, view.rootIndex(), spec)


def _resolve_in(
    view: QAbstractItemView, model: Any, root: Any, spec: dict
) -> tuple[Any, dict | None]:
    """``root`` の直下の行を ``{"row"}`` か ``{"text", "column"}`` で探す。"""
    column = spec.get("column")
    col: int | None = None
    if column is not None:
        col, error = _resolve_column(view, model, root, column)
        if error is not None:
            return None, error
    if "row" in spec:
        row = spec["row"]
        if not is_index(row):
            return None, invalid_result(view, row, "row number")
        if row >= model.rowCount(root):
            fetch_children(model, root)
        count = model.rowCount(root)
        if not 0 <= row < count:
            return None, _may_load_more(model, root, out_of_range(view, row, count))
        if row_hidden(view, row, root):
            return None, failure("row_hidden", row=row, widget=widget_summary(view))
        return model.index(row, col if col is not None else _first_column(view), root), None

    text = str(spec["text"])
    columns = [col] if col is not None else _columns(view, model, root)
    hits: list[tuple[int, int]] = []
    fetch_children(model, root)  # 下まで送っていない表は、初めの行しか読んでいないことがある
    for row in range(model.rowCount(root)):
        if row_hidden(view, row, root):
            continue
        for c in columns:
            if _cell_matches(view, model.index(row, c, root), text):
                hits.append((row, c))
                break
        if len(hits) > _MAX_AMBIGUOUS_ROWS:
            break  # 曖昧なのはもう分かった。大きな表を最後まで読まない
    if not hits:
        missing = failure("row_not_found", text=text, column=column, widget=widget_summary(view))
        return None, _may_load_more(model, root, missing)
    if len(hits) > 1:
        return None, failure(
            "row_ambiguous",
            text=text,
            column=column,
            rows=[row for row, _ in hits],
            hint="narrow with column, or use row",
            widget=widget_summary(view),
        )
    row, c = hits[0]
    return model.index(row, c, root), None


# row_ambiguous で返す行の番号の上限（それ以上は探さない）
_MAX_AMBIGUOUS_ROWS = 10

# 遅れて読むモデルで、1 つの段に fetchMore を呼ぶ回数の上限
_MAX_FETCHES = 100


def _resolve_path(view: QAbstractItemView, model: Any, spec: dict) -> tuple[Any, dict | None]:
    """``{"path": [段, ...], "column": ...}`` を ``QModelIndex`` にする（#30）。

    各段は、その段の行の文字（``text`` と同じ一致の規則）か番号。上の段から順に
    たどり、子は 0 列目の項目の下を見る（Qt のツリーの決まり）。``column`` は
    どの段でも同じ列で探し、最後の行のどの列を返すかにも使う。

    - 子を遅れて読むモデル（``canFetchMore``）は、探す前に ``fetchMore`` する。
      非同期に読むもの（``QFileSystemModel`` など）はまだ無いことがあり、その
      ``row_not_found`` には待って試し直すよう ``hint`` を付ける
    - 見つからない・曖昧・隠れているときは、どの段か（``depth``、0 から）と、
      そこまでの ``path`` を付ける
    - 畳まれた段はここでは開かない（行が決まって押す・選ぶときに開く）
    """
    path = spec["path"]
    if not isinstance(path, list) or not path:
        return None, invalid_result(view, path, "a non-empty list of row texts or numbers")
    for step in path:
        if not (is_index(step) or isinstance(step, str)):
            return None, invalid_result(view, step, "row text (str) or row number (int)")
    parent = view.rootIndex()
    index = None
    for depth, step in enumerate(path):
        fetched = fetch_children(model, parent)
        sub = {"row": step} if is_index(step) else {"text": step}
        if "column" in spec:
            sub["column"] = spec["column"]
        index, error = _resolve_in(view, model, parent, sub)
        if error is not None:
            found_so_far: dict[str, Any] = {"depth": depth, "path": path[: depth + 1]}
            if fetched and error["error"] in ("row_not_found", "index_out_of_range"):
                found_so_far["hint"] = "the rows are loaded lazily; wait and try again"
            return None, add_details(error, **found_so_far)
        parent = model.index(index.row(), 0, index.parent())
    return index, None


def _may_load_more(model: Any, parent: Any, error: dict) -> dict:
    """読んでいない行が残っていれば、無い行の失敗にそう添える。"""
    if not can_fetch_more(model, parent):
        return error
    return add_details(error, more_rows=True, hint="the model has more rows that are not loaded")


def can_fetch_more(model: Any, parent: Any) -> bool:
    """モデルが、まだ読んでいない行があると言っているか。"""
    try:
        return bool(model.canFetchMore(parent))
    except Exception:  # noqa: BLE001 - 読めないモデルは、今ある行で探す
        return False


def fetch_children(model: Any, parent: Any) -> bool:
    """子を遅れて読むモデルなら、読ませる（ツリーが段を開いたときと同じ）。"""
    fetched = False
    try:
        for _ in range(_MAX_FETCHES):
            if not model.canFetchMore(parent):
                break
            model.fetchMore(parent)
            fetched = True
    except Exception:  # noqa: BLE001 - 読めないモデルは、今ある行で探す
        logger.debug("Could not fetch more rows from the model", exc_info=True)
    return fetched


def _ancestors(view: QAbstractItemView, index: Any) -> list[Any]:
    """``index`` の上の段の項目（上から順。``rootIndex`` は含めない）。"""
    root = view.rootIndex()
    found = []
    parent = index.parent()
    while parent.isValid() and parent != root:
        found.append(parent)
        parent = parent.parent()
    return found[::-1]


def collapsed_ancestors(view: QAbstractItemView, index: Any) -> tuple[list[list[int]], dict | None]:
    """畳まれている上の段（開く段の ``path`` の list）。開けないツリーなら失敗。

    人は段を開いてから子の行を押す・選ぶ。``itemsExpandable`` が False のツリーは
    人にも開けないので ``row_collapsed`` で断る。
    """
    if not isinstance(view, QTreeView):
        return [], None
    collapsed = [a for a in _ancestors(view, index) if not view.isExpanded(a)]
    if collapsed and not view.itemsExpandable():
        return [], failure(
            "row_collapsed",
            "the tree cannot be expanded (itemsExpandable is False)",
            path=row_path(view, collapsed[0]),
            widget=widget_summary(view),
        )
    return [row_path(view, a) for a in collapsed], None


def expand_ancestors(view: QAbstractItemView, index: Any) -> None:
    """畳まれている上の段を、上から開く。"""
    if isinstance(view, QTreeView):
        for ancestor in _ancestors(view, index):
            if not view.isExpanded(ancestor):
                view.expand(ancestor)


def scroll_to(view: Any, index: Any) -> None:
    """人と同じく、畳まれた段を開いて、``index`` が見えるところまで送る。"""
    expand_ancestors(view, index)
    view.scrollTo(index)
    if view.visualRect(index).intersected(view.viewport().rect()).isEmpty():
        # 行を読み足したばかりの表は、スクロールできる範囲がまだ前のまま
        view.doItemsLayout()
        view.scrollTo(index)


def _columns(view: QAbstractItemView, model: Any, root: Any) -> list[int]:
    """指せる列の番号（すべて。snapshot の出力の上限とは別）。

    リストは表示している 1 列（``QAbstractListModel.columnCount()`` は呼べない）。
    """
    if isinstance(view, QListView):
        return [view.modelColumn()]
    return list(range(model.columnCount(root)))


def _first_column(view: QAbstractItemView) -> int:
    """列を指さないときの列：リストは表示している列、表・ツリーは画面の並びで最初に
    見えている列（隠した列や並べ替えた列を押さないため）。"""
    if isinstance(view, QListView):
        return view.modelColumn()
    if isinstance(view, (QTableView, QTreeView)):
        header = column_header(view)
        for visual in range(header.count()):
            column = header.logicalIndex(visual)
            if column_shown(view, header, column):
                return column
    return 0


def _cell_matches(view: QAbstractItemView, index: Any, text: str) -> bool:
    """セルの文字が ``text`` と同じか。画面に出ている文字（delegate の表示）でも比べる。

    ``None`` は空の文字、真偽値は ``true`` / ``false``、数や日付は delegate が出す
    形（ロケール込み）でも当たる。
    """
    try:
        value = index.data(Qt.ItemDataRole.DisplayRole)
    except Exception:  # noqa: BLE001
        return False
    forms = {""} if value is None else {str(value), str(jsonable(value))}
    if isinstance(value, bool):
        forms.add("true" if value else "false")
    try:
        display_text = getattr(view.itemDelegate(index), "displayText", None)
        if display_text is not None:
            forms.add(display_text(value, view.locale()))
    except Exception:  # noqa: BLE001 - delegate が無い・合わない型は生の値で比べる
        logger.debug("Could not read the text the delegate shows", exc_info=True)
    return text in forms


def _resolve_column(
    view: QAbstractItemView, model: Any, root: Any, column: Any
) -> tuple[int | None, dict | None]:
    """``column``（見出しの名前か番号）を列の番号にする。"""
    columns = _columns(view, model, root)
    names: list[Any] = [display_header(model, c) for c in columns]
    if is_index(column):
        if column in columns:
            return column, None
    else:
        same = [c for i, c in enumerate(columns) if str(names[i]) == str(column)]
        if len(same) == 1:
            return same[0], None
        if len(same) > 1:
            return None, failure(
                "column_ambiguous",
                column=column,
                columns=same,
                hint="use the column number",
                widget=widget_summary(view),
            )
    return None, failure(
        "column_not_found", column=column, available=names, widget=widget_summary(view)
    )
