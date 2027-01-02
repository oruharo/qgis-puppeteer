"""1 つの部品の要約（``qgis_snapshot_ui`` の 1 つ分）と、画面の探索が見る記録。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from typing import Any

from qgis.PyQt.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDoubleSpinBox,
    QGroupBox,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListView,
    QMenu,
    QMenuBar,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QToolBar,
    QToolButton,
    QTreeView,
    QWidget,
)

from qgis_puppeteer.qgis_tools.qt_objects import children, real
from qgis_puppeteer.qgis_tools.ui.convert import display_header, display_value
from qgis_puppeteer.qgis_tools.ui.widget import (
    cell_summary,
    is_file_widget,
    is_secret_widget,
    read_value,
    row_counts,
    row_hidden,
    search_text,
    storage_mode,
    title_of,
)
from qgis_puppeteer.qgis_tools.widget_role import widget_role

logger = logging.getLogger(__name__)

# Cap recursion to keep the payload bounded.
DEFAULT_MAX_DEPTH = 8

_DEFAULT_MAX_CHILDREN = 200

# リスト・表の中身の上限（#12）。属性テーブルのように大きな表で応答が膨らまないように
MAX_ITEM_ROWS = 100

_MAX_ITEM_COLUMNS = 50


def action_widgets(action: Any) -> list[QWidget]:
    """``action`` を載せている部品の全部（見えないもの、ショートカットのためだけのものも）。"""
    # Qt 6 で associatedObjects に替わった
    getter = getattr(action, "associatedObjects", None) or action.associatedWidgets
    return [host for host in map(real, getter()) if isinstance(host, QWidget)]


def action_hosts(action: Any) -> list[QWidget]:
    """``action`` が画面に出ている部品（メニューバー・開いたメニュー・ツールバーとそのボタン）。

    メインウィンドウなど、ショートカットのためだけに載せた部品は入れない。
    """
    return [
        host
        for host in action_widgets(action)
        if isinstance(host, (QMenuBar, QMenu, QToolBar, QToolButton)) and host.isVisible()
    ]


def menu_items(menu: QMenu) -> list[dict]:
    """snapshot 用：メニューの見えている項目を、selector で選べる node にする。"""
    items: list[dict] = []
    for action in menu.actions():
        if not action.isVisible():
            continue
        if len(items) >= _DEFAULT_MAX_CHILDREN:
            items.append({"_truncated": True, "remaining": "?"})
            break
        if action.isSeparator():
            items.append({"class": "QAction", "separator": True})
            continue
        items.append(action_node(action))
    return items


def action_node(action: Any) -> dict[str, Any]:
    """メニューやツールバーの項目 1 つ。snapshot に出す形で、selector の照合もこれで行う。"""
    node: dict[str, Any] = {
        "class": "QAction",
        "object_name": action.objectName(),
        "text": action.text(),
        "enabled": action.isEnabled(),
        "visible": action.isVisible(),
        "menu_item": True,
    }
    if action.isCheckable():
        node["checkable"] = True
        node["checked"] = action.isChecked()
    if action.menu() is not None:
        node["submenu"] = True
    return node


def build_buddy_label_map(roots: list[QWidget]) -> dict[int, tuple[QWidget, str]]:
    """Walk roots and build ``{id(widget): (widget, label_text)}`` for ``QLabel.buddy()``.

    ``QLabel`` の ``buddy()`` は「このラベルがどの widget を指しているか」を返す
    Qt 標準の関連付け。`find_widget` の ``label`` selector で使う:
    「buddy が 'Username' のラベルに紐付いている widget を取得する」。

    `id(widget)` を key にするのは QWidget が hashable でも equality がオブジェクト
    identity 依存のため。widget 自身も一緒に持つ。C++ が作った部品の wrapper は、参照が
    無くなると捨てられて次に別の番地で作り直されるので、番号だけでは当たらなくなり、
    空いた番地を使った別の部品に当たることもある。findChildren で重複した buddy が出る
    ケースは後勝ちでよい（同じ widget に複数 label が付くのは稀）。
    """
    mapping: dict[int, tuple[QWidget, str]] = {}
    for root in roots:
        # QLabel 自体が root のケース、root 配下にあるケース両方を扱う
        candidates_iter: Iterator[QLabel]
        candidates_iter = iter([root]) if isinstance(root, QLabel) else iter(())
        for label in list(candidates_iter) + children(root, QLabel):
            try:
                buddy = label.buddy()
            except Exception:  # noqa: BLE001
                logger.debug("Skipping a label whose buddy cannot be read", exc_info=True)
                continue
            if buddy is not None:
                mapping[id(buddy)] = (buddy, label.text())
    return mapping


def buddy_label(buddy_map: dict[int, tuple[QWidget, str]], widget: Any) -> str | None:
    """``widget`` に対応するラベルの文字（無ければ None）。"""
    entry = buddy_map.get(id(widget))
    return entry[1] if entry is not None else None


# record で判定する selector のキー（snapshot の解決と同じ判定にする）
RECORD_KEYS = ("role", "text_contains", "text_re", "attr", "title_contains", "object_name_re")


def live_record(widget: QWidget) -> dict:
    """snapshot の 1 つの node と同じ形の record（子は含めない）。"""
    return describe_widget(widget, 0, True)


def qt_record(obj: Any) -> dict:
    """selector の ``window`` / ``class_inherits`` を判定する record（#38）。

    ``class_lineage`` は Qt のメタオブジェクトのクラス名を、自分から基底へたどった
    もの。``QObject.inherits()`` と同じ判定で、sip が基底の型で包んだ C++ の
    オブジェクト（``QDialog`` として見える ``QgsAttributeDialog`` など）でも、
    本来の型の名前が入る。
    """
    lineage: list[str] = []
    meta = obj.metaObject()
    while meta is not None:
        lineage.append(meta.className())
        meta = meta.superClass()
    return {
        "is_window": isinstance(obj, QWidget) and obj.isWindow(),
        "class_lineage": lineage,
    }


def describe_widget(
    widget: QWidget,
    max_depth: int,
    include_invisible: bool,
    child_cap: int = _DEFAULT_MAX_CHILDREN,
    buddy_map: dict[int, tuple[QWidget, str]] | None = None,
    exclude_ids: set[int] | frozenset[int] | None = None,
) -> dict:
    """Describe widget into dict for snapshot.

    Args:
        buddy_map: If provided, lookup ``id(widget)`` to populate the ``label``
            field (Playwright ``getByLabel`` selector parity). Built once at the
            top of ``snapshot_ui`` and passed down recursively to avoid
            re-scanning ``QLabel`` per node.
        exclude_ids: ``id(widget)`` set of widgets that are reported as their own
            snapshot root (``active_modal`` / ``visible_dialogs`` / ``main_window``).
            Any *descendant* whose id is in this set is skipped so the same widget
            never appears under two roots (avoids strict-mode false-ambiguity; see
            ``snapshot_ui``). The node passed as ``widget`` itself is always
            described — only its children are filtered — so a root can carry its
            own id in the set harmlessly.
    """
    info: dict[str, Any] = {
        "class": type(widget).__name__,
        "object_name": widget.objectName(),
        "enabled": widget.isEnabled(),
        "visible": widget.isVisible(),
    }
    title = title_of(widget)  # 人に見えている題名だけ（#37）
    if title:
        info["title"] = title

    _populate_widget_value(widget, info)
    # 文字で探せる部品には、探すときと同じ文字を出す（スピンボックスの「5 m」など）
    text = None if "text" in info or "masked" in info else search_text(widget)
    if text is not None:
        info["text"] = text

    # buddy 経由で対応するラベル文字列を持っていれば付ける（D: getByLabel）。
    # placeholder は _fill_line_edit が既に populate 済み。
    if buddy_map is not None:
        label_text = buddy_label(buddy_map, widget)
        if label_text:
            info["label"] = label_text

    # アクセシビリティの役割（ADR-0002 §8.4 getByRole。例: "Button" / "ComboBox"）
    role = widget_role(widget)
    if role is not None:
        info["role"] = role

    if max_depth <= 0:
        return info

    children: list[dict] = []
    emitted = 0
    for child in map(real, widget.children()):
        if not isinstance(child, QWidget):
            continue
        # 別 root（active_modal / visible_dialogs / main_window）として個別に
        # 報告される top-level dialog 等は subtree から除外して二重カウントを防ぐ。
        if exclude_ids is not None and id(child) in exclude_ids:
            continue
        if not include_invisible and not child.isVisible():
            continue
        if emitted >= child_cap:
            children.append({"_truncated": True, "remaining": "?"})
            break
        children.append(
            describe_widget(
                child, max_depth - 1, include_invisible, child_cap, buddy_map, exclude_ids
            )
        )
        emitted += 1
    if children:
        info["children"] = children
    return info


def _populate_widget_value(widget: Any, info: dict) -> None:
    """Attach value/state fields based on widget class."""
    if is_file_widget(widget):
        info["file_path"] = widget.filePath()
        info["storage_mode"] = storage_mode(widget)
        return
    handlers: list[tuple[type, Callable[[Any, dict], None]]] = [
        (QPushButton, _fill_button),
        (QToolButton, _fill_button),
        (QCheckBox, _fill_checkable),
        (QRadioButton, _fill_checkable),
        (QAbstractButton, _fill_checked),
        (QGroupBox, _fill_checked),
        (QLineEdit, _fill_line_edit),
        (QComboBox, _fill_combo),
        (QSpinBox, _fill_spin),
        (QDoubleSpinBox, _fill_spin),
        (QDateTimeEdit, _fill_date_time),
        (QLabel, _fill_label),
        (QPlainTextEdit, _fill_plain_text),
        (QTextEdit, _fill_text_edit),
        (QTabWidget, _fill_tab_widget),
        (QAbstractItemView, _fill_item_view),
    ]
    for cls, fn in handlers:
        if isinstance(widget, cls):
            fn(widget, info)
            return


def _fill_button(widget: QAbstractButton, info: dict) -> None:
    info["text"] = widget.text()
    _fill_checked(widget, info)


def _fill_checked(widget: QAbstractButton | QGroupBox, info: dict) -> None:
    """チェックできる部品だけ ``checked`` を出す（``to_be_checked`` が見る）。"""
    if widget.isCheckable():
        info["checked"] = widget.isChecked()


def _fill_checkable(widget: QAbstractButton, info: dict) -> None:
    info["text"] = widget.text()
    info["checked"] = widget.isChecked()


def _fill_line_edit(widget: QLineEdit, info: dict) -> None:
    # パスワード欄は文字も長さも出さない（#10）。読む必要があるテストは
    # execute_python で明示的に読む
    if is_secret_widget(widget):
        info["masked"] = True
    else:
        info["text"] = widget.text()
    placeholder = widget.placeholderText()
    if placeholder:
        info["placeholder"] = placeholder
    info["read_only"] = widget.isReadOnly()


def _fill_combo(widget: QComboBox, info: dict) -> None:
    info["current_text"] = widget.currentText()
    info["current_index"] = widget.currentIndex()
    info["items"] = [widget.itemText(i) for i in range(widget.count())]


def _fill_date_time(widget: QDateTimeEdit, info: dict) -> None:
    # set_value などに渡す形の文字。QGIS の部品の空の値（NULL）は None
    info["value"] = read_value(widget)


def _fill_spin(widget: QSpinBox | QDoubleSpinBox, info: dict) -> None:
    info["value"] = widget.value()
    info["min"] = widget.minimum()
    info["max"] = widget.maximum()


def _fill_label(widget: QLabel, info: dict) -> None:
    info["text"] = widget.text()


def _fill_plain_text(widget: QPlainTextEdit, info: dict) -> None:
    if is_secret_widget(widget):
        info["masked"] = True
    else:
        info["text"] = widget.toPlainText()


def _fill_text_edit(widget: QTextEdit, info: dict) -> None:
    if is_secret_widget(widget):
        info["masked"] = True
    else:
        info["text"] = widget.toPlainText()


def _fill_item_view(widget: QAbstractItemView, info: dict) -> None:
    """リスト・表・ツリーの中身を、モデルの DisplayRole から読む（#12）。

    - リスト（``QListView`` / ``QListWidget``）：``items``（文字列の list）と ``current_row``
    - 表・ツリー（``QTableView`` / ``QTableWidget`` / ``QTreeView`` / ``QTreeWidget``）：
      ``columns``（見出し。見出しを隠していれば無し）、``rows``（セルの 2 次元 list）、
      ``current``（``{"row", "column"}``。ツリーの子の行なら ``path`` も）。``rows`` は
      ツリーの一番上の段だけ
    - ツリーは、開いている段の子の行を ``child_rows``（``[{"path", "rows",
      "row_count"}]``、上から順）に、子があって畳まれている行を ``collapsed_rows``
      （``path`` の list）に出す（#30）。widget の子
      （``children``）と取り違えないよう別の名前にしている
    - 隠した行（``setRowHidden``）も中身に入る。その番号を ``hidden_rows`` に出す
      （``child_rows`` の中も同じ）
    - どちらも ``row_count`` など（:func:`row_counts`）。``MAX_ITEM_ROWS`` 行 /
      ``_MAX_ITEM_COLUMNS`` 列を超えた分は返さず、``truncated: true`` を付ける
      （表は ``column_count`` も）

    ``QHeaderView`` は表の子として同じモデルを持つので読まない（二重になる）。
    モデルの値に秘密かどうかの区別は無いので、値は伏せない。秘密を並べる表
    （:func:`is_secret_widget`）だけは、中身を出さずに ``masked: true`` と ``row_count``。
    """
    if isinstance(widget, QHeaderView):
        return
    if is_secret_widget(widget):
        info["masked"] = True
        if widget.model() is not None:
            info.update(row_counts(widget, widget.rootIndex()))
        return
    model = widget.model()
    if model is None:
        return
    root = widget.rootIndex()
    is_list = isinstance(widget, QListView)
    try:
        total_rows = model.rowCount(root)
        # QAbstractListModel では columnCount() が private で呼べない（リストは 1 列）
        total_cols = 1 if is_list else model.columnCount(root)
    except Exception:  # noqa: BLE001 - 壊れたモデルでも snapshot は止めない
        return
    n_rows = min(total_rows, MAX_ITEM_ROWS)
    current = widget.currentIndex()
    info.update(row_counts(widget, root))
    hidden = [r for r in range(n_rows) if row_hidden(widget, r, root)]
    if hidden:
        info["hidden_rows"] = hidden
    truncated = total_rows > n_rows
    if is_list:
        column = widget.modelColumn()
        info["items"] = [display_value(model.index(r, column, root)) for r in range(n_rows)]
        info["current_row"] = current.row() if current.isValid() else None
    else:
        n_cols = min(total_cols, _MAX_ITEM_COLUMNS)
        # 見出しを隠したツリー（レイヤパネルなど）では、モデルの見出しは Qt の既定の
        # 連番になるだけなので出さない
        if _header_shown(widget):
            info["columns"] = [display_header(model, c) for c in range(n_cols)]
        info["rows"] = [
            [display_value(model.index(r, c, root)) for c in range(n_cols)] for r in range(n_rows)
        ]
        info["current"] = cell_summary(widget, current) if current.isValid() else None
        if total_cols > n_cols:
            info["column_count"] = total_cols
            truncated = True
        if isinstance(widget, QTreeView):
            budget = MAX_ITEM_ROWS - n_rows
            if _fill_tree_rows(widget, model, root, n_rows, n_cols, budget, info):
                truncated = True
    if truncated:
        info["truncated"] = True


def _fill_tree_rows(
    widget: Any, model: Any, root: Any, n_rows: int, n_cols: int, budget: int, info: dict
) -> bool:
    """開いている段の子の行（``child_rows``）と畳まれた行（``collapsed_rows``）。

    行の数は ``rows`` と合わせて ``MAX_ITEM_ROWS`` まで。切ったら True。
    """
    child_rows: list[dict] = []
    collapsed: list[list[int]] = []
    cut = False

    def walk(parent: Any, prefix: list[int], count: int) -> None:
        nonlocal budget, cut
        for r in range(count):
            item = model.index(r, 0, parent)
            if not model.hasChildren(item):
                continue
            path = [*prefix, r]
            if not widget.isExpanded(item):
                if len(collapsed) < MAX_ITEM_ROWS:
                    collapsed.append(path)
                else:
                    cut = True
                continue
            total = model.rowCount(item)
            take = max(0, min(total, budget))
            budget -= take
            if take < total:
                cut = True
            entry: dict[str, Any] = {
                "path": path,
                "rows": [
                    [display_value(model.index(c_row, c, item)) for c in range(n_cols)]
                    for c_row in range(take)
                ],
                **row_counts(widget, item),
            }
            hidden = [c_row for c_row in range(take) if row_hidden(widget, c_row, item)]
            if hidden:
                entry["hidden_rows"] = hidden
            child_rows.append(entry)
            walk(item, path, take)

    try:
        walk(root, [], n_rows)
    except Exception:  # noqa: BLE001 - 壊れたモデルでも snapshot は止めない
        return cut
    if child_rows:
        info["child_rows"] = child_rows
    if collapsed:
        info["collapsed_rows"] = collapsed
    return cut


def _header_shown(widget: Any) -> bool:
    """表・ツリーの横の見出しが表示される設定か（隠されていなければ True）。"""
    if isinstance(widget, QTreeView):
        return not widget.isHeaderHidden()
    header = getattr(widget, "horizontalHeader", None)
    if header is None:
        return True
    try:
        return not header().isHidden()
    except Exception:  # noqa: BLE001
        return True


def _fill_tab_widget(widget: QTabWidget, info: dict) -> None:
    info["current_index"] = widget.currentIndex()
    info["tabs"] = [widget.tabText(i) for i in range(widget.count())]
