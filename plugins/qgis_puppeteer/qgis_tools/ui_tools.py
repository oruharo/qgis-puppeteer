"""QGIS UI 検査 / 操作ツール群。

Qt ウィジェットツリー（active modal / 可視ダイアログ / メインウィンドウ）の
構造化スナップショットと、セレクタ指定でのターゲット操作（click / set value）
を提供する。生の ``execute_python`` を使わずにエージェントが QGIS UI を
観察・操作できるようにすることが目的。
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from qgis.PyQt.QtCore import (
    QEvent,
    QEventLoop,
    QItemSelectionModel,
    QObject,
    QPersistentModelIndex,
    QPointF,
    Qt,
)
from qgis.PyQt.QtGui import QContextMenuEvent, QGuiApplication, QKeyEvent, QMouseEvent
from qgis.PyQt.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractScrollArea,
    QAbstractSpinBox,
    QAction,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDialog,
    QDockWidget,
    QDoubleSpinBox,
    QGroupBox,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QMdiSubWindow,
    QMenu,
    QMenuBar,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QStyle,
    QStyleOptionFrame,
    QStyleOptionGroupBox,
    QStyleOptionViewItem,
    QTabBar,
    QTableView,
    QTabWidget,
    QTextEdit,
    QTimeEdit,
    QToolBar,
    QToolButton,
    QTreeView,
    QWidget,
)

from qgis_puppeteer.qgis_tools import queued
from qgis_puppeteer.qgis_tools.qt_objects import children, real
from qgis_puppeteer.qgis_tools.widget_role import widget_role
from qgis_puppeteer.selector_match import (
    LIVE_ONLY_KEYS,
    MODAL_STACK_RE,
    label_forms,
    record_matches_selector,
    resolve_with_index,
    selector_problem,
)
from qgis_puppeteer.waiting import count_selector

logger = logging.getLogger("qgis_puppeteer.qgis_tools.ui_tools")

# Cap recursion to keep the payload bounded.
_DEFAULT_MAX_DEPTH = 8
_DEFAULT_MAX_CHILDREN = 200
# リスト・表の中身の上限（#12）。属性テーブルのように大きな表で応答が膨らまないように
_MAX_ITEM_ROWS = 100
_MAX_ITEM_COLUMNS = 50


def snapshot_ui(
    max_depth: int = _DEFAULT_MAX_DEPTH,
    include_invisible: bool = False,
    include_main_window: bool = False,
) -> dict:
    """Return a structured snapshot of the current UI state.

    Args:
        max_depth: Maximum recursion depth when describing widget trees.
        include_invisible: If True, include widgets where ``isVisible()`` is False.
        include_main_window: If True, include the QGIS main window tree
            (can be very large; off by default).

    Returns:
        Dictionary with:
            - active_modal: Description of ``QApplication.activeModalWidget()``.
            - active_popup: Description of ``QApplication.activePopupWidget()``
              (a ``QMenu`` shown with ``exec()`` / ``popup()``, a combo box's
              drop-down, ...). A ``QMenu`` also carries ``menu_items``: one node
              per visible action (``text`` / ``enabled`` / ``checkable`` /
              ``checked`` / ``separator`` / ``submenu``), selectable with
              ``scope="popup"`` (#22).
            - visible_dialogs: Other visible top-level QDialog instances.
            - active_window: The currently focused top-level widget class/title.
            - main_window: QGIS main window tree (only if include_main_window).

    The returned roots form a **disjoint forest**: a widget reported as its own
    root (``active_modal`` / a ``visible_dialogs`` entry / ``main_window``) is
    excluded from every other root's subtree. A modeless ``QDialog`` shown with
    ``parent=mainWindow`` is a top-level window *and* a ``QObject`` child of the
    main window, so without this it would appear in both ``visible_dialogs`` and
    the ``main_window`` subtree — the duplicate then trips the selector resolver's
    strict mode (``selector_ambiguous``) and ``wait_for_widget`` times out
    (ADR-0002 §8.1). Consequence: such a dialog is reported under
    ``visible_dialogs`` only, *not* under ``main_window`` (the live-tree
    ``_find_widget`` with ``root_object_name="QgisApp"`` still reaches it via
    ``findChildren``, which crosses window boundaries — see that selector's note).
    """
    app = QApplication.instance()
    result: dict[str, Any] = {
        "active_modal": None,
        "active_popup": None,
        "visible_dialogs": [],
        "active_window": None,
    }

    if app is None:
        return result

    active_modal = real(QApplication.activeModalWidget())
    active_popup = real(QApplication.activePopupWidget())

    # snapshot を「互いに素な root の森」にするため、個別 root として報告する
    # live widget を先に確定する。各 root の subtree からは「他の root」を除外し、
    # 同一 widget が 2 か所に出る二重カウントを防ぐ。
    #
    # 典型例: parent=mainWindow で show() した modeless dialog は
    #   - visible_dialogs（top-level QDialog なので topLevelWidgets に出る）
    #   - main_window subtree（QObject 親子で main の children に出る）
    # の両方に現れる。selector resolver の strict mode は「同じ widget の二重
    # カウント」を ambiguous と誤判定するため、wait_for_widget / Locator.snapshot()
    # が「見つからない」と判断して timeout する（ADR-0002 §8.1 の回帰）。
    # dialog-on-dialog（dialog を別 dialog に parent 付け）でも同じ重複が起きる
    # ので、active_modal / visible_dialogs / main_window すべてを互いに除外する。
    dialog_widgets = [
        top
        for top in map(real, QApplication.topLevelWidgets())
        if top is not active_modal
        and isinstance(top, QDialog)
        and (include_invisible or top.isVisible())
    ]
    main_widget: QWidget | None = None
    if include_main_window:
        for top in map(real, QApplication.topLevelWidgets()):
            if top.objectName() == "QgisApp":
                main_widget = top
                break

    exclude_ids: set[int] = {id(w) for w in dialog_widgets}
    if active_modal is not None:
        exclude_ids.add(id(active_modal))
    if active_popup is not None:
        exclude_ids.add(id(active_popup))
    if main_widget is not None:
        exclude_ids.add(id(main_widget))

    if active_modal is not None:
        buddy_map = _build_buddy_label_map([active_modal])
        result["active_modal"] = _describe_widget(
            active_modal,
            max_depth,
            include_invisible,
            buddy_map=buddy_map,
            exclude_ids=exclude_ids,
        )

    if active_popup is not None:
        popup_node = _describe_widget(
            active_popup, max_depth, include_invisible, exclude_ids=exclude_ids
        )
        if isinstance(active_popup, QMenu):
            popup_node["menu_items"] = _menu_items(active_popup)
            # メニューの windowTitle はふつう空。題名（dialog handler の predicate の
            # title と同じもの）を出す（#27）
            if not popup_node.get("title") and active_popup.title():
                popup_node["title"] = active_popup.title()
        result["active_popup"] = popup_node

    active_window = real(QApplication.activeWindow())
    if active_window is not None:
        result["active_window"] = {
            "class": type(active_window).__name__,
            "object_name": active_window.objectName(),
            "title": active_window.windowTitle(),
        }

    for top in dialog_widgets:
        buddy_map = _build_buddy_label_map([top])
        result["visible_dialogs"].append(
            _describe_widget(
                top,
                max_depth,
                include_invisible,
                buddy_map=buddy_map,
                exclude_ids=exclude_ids,
            )
        )

    if main_widget is not None:
        buddy_map = _build_buddy_label_map([main_widget])
        result["main_window"] = _describe_widget(
            main_widget,
            max_depth,
            include_invisible,
            buddy_map=buddy_map,
            exclude_ids=exclude_ids,
        )

    return result


# 操作の直前に Worker が確かめる条件（ADR-0007 D2.3）。名前は ``_actionability`` の鍵。
# ``check_actionability`` の ``actionable`` も ``"click"`` の条件で決めるので、Locator が
# 待ち終えたあとに Worker が別の理由で断るのは、その間に状態が変わったときだけになる。
_REQUIREMENTS: dict[str, tuple[str, ...]] = {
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

# 満たさない条件 → 断る理由。どれも待てば直る（qgis_puppeteer.waiting.RETRYABLE_ERRORS）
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


def _resolve_actionable_widget(selector: dict, *, operation: str) -> tuple[Any, dict | None]:
    """selector を解決し、``operation`` の条件（``_REQUIREMENTS``）を確かめる。

    `_find_widget` 失敗時のエラーコード変換（``selector_ambiguous`` /
    ``invalid_selector`` / ``widget_not_found``）と、:func:`_blocked` の確かめをまとめる。

    Returns:
        成功時は ``(widget, None)``（``QWidget`` か ``QAction``）、失敗時は ``(None, error_dict)``。
        ``error_dict`` は ``{"success": False, "error": ..., ...}`` 形式で
        そのまま RPC 応答として返せる。
    """
    widget, diagnostics = _find_widget(selector)
    if widget is None:
        # Strict mode の ambiguous と書き間違いは別エラーコードで返す（caller / Locator が
        # 「selector を直せ」と即判断できるよう）
        reason = diagnostics.get("reason")
        known = reason in ("selector_ambiguous", "invalid_selector")
        error: dict[str, Any] = {
            "success": False,
            "error": reason if known else "widget_not_found",
            "diagnostics": diagnostics,
        }
        if reason == "invalid_selector":
            error["message"] = diagnostics["message"]
        return None, error
    blocked = _blocked(widget, operation)
    if blocked is not None:
        return None, blocked
    return widget, None


def _blocked(widget: Any, operation: str) -> dict | None:
    """``operation`` の条件のうち、``widget`` が満たさない最初のものを失敗にする。

    人にできない操作は Worker で断る（ADR-0007 D2.3）。Locator は自分の側で待つが、
    MCP からの呼び出しも同じに守るため。``wait=False`` で積んだ処理は、実行するときにも
    呼ぶ（前に積んだ処理が ``exec()`` のダイアログを開いていることがある）。
    満たしていれば None。
    """
    state = _actionability(widget)
    for name in _REQUIREMENTS[operation]:
        if state[name]:
            continue
        code, message, hint = _BLOCKED[name]
        error: dict[str, Any] = {
            "success": False,
            "error": code,
            "message": message,
            "widget": _widget_summary(widget),
        }
        if hint is not None:
            error["hint"] = hint
        if name == "not_covered":
            modal = real(QApplication.activeModalWidget())
            if modal is not None:
                error["covered_by"] = {**_widget_summary(modal), "title": modal.windowTitle()}
        return error
    return None


def _checked(widget: Any, operation: str, fn: Callable[[], Any]) -> Callable[[], Any]:
    """``wait=False`` で積む処理：実行するときに :func:`_blocked` で確かめ直してから ``fn``。"""

    def run() -> Any:
        error = _blocked(widget, operation)
        if error is not None:
            return error
        return fn()

    return run


def _actionability(widget: Any) -> dict[str, bool]:
    """``widget`` が見えているか・覆われていないか・有効か・書き込めるか。

    ``check_actionability`` と :func:`_blocked` が同じ判断をするための 1 か所。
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
        "not_covered": _is_not_covered_by_modal(widget),
        "enabled": enabled,
        "editable": _widget_is_writable(widget),
    }


_CLICK_KINDS = ("left", "double", "right")


def click_widget(
    selector: dict,
    iface: Any = None,
    *,
    wait: bool = True,
    kind: str = "left",
    cell: Any = None,
) -> dict:
    """Click a widget located by selector.

    Args:
        selector: See ``_find_widget`` for selector syntax.
        iface: Unused; kept for handler signature consistency.
        wait: False なら、click を Qt のイベントループに積んですぐ返す（#21）。
            押すと ``exec()`` の確認を出すボタン用。widget の解決と「押せるか」は
            その場で確かめ、click の中で出た失敗は recent_exceptions に残る。
        kind: ``"left"``（既定）/ ``"double"`` / ``"right"``（#24）。既定の左クリックは
            ``click()`` / ``trigger()`` で押す。コンボは一覧を開く（``showPopup()``。項目を
            選ぶのは ``select``、ADR-0007 D7）。メニューを持つ ``QAction`` は、載っている
            メニューバーなどのその位置を押して開く（:func:`_open_action_menu`）。
            ``click()`` を持たない部品は、人と同じく中心へのマウスで押す（押す点の重なりも
            確かめる、D6）。それ以外（と ``cell`` 付き）も Qt のマウスのイベントで押す。
            送る先は :func:`_mouse_press`。
            ``"right"`` は ``QContextMenuEvent`` も送るので、``customContextMenuRequested``
            が出る。
            右クリックで開くメニューは ``exec()`` で止まるので、``wait=False`` で積み、
            ``scope="popup"`` で項目を選ぶ。
        cell: 表・ツリー・リストの行の指定（``{"row": N}`` か
            ``{"text": セルの文字, "column": 見出しの名前か番号}``、ツリーの子の行は
            ``{"path": [...]}``。:func:`_resolve_row`）。そのセルの位置にクリックを
            送る。畳まれた段は開いてから押す。

    Returns:
        Dictionary with success flag and widget metadata. ``cell`` 付きなら
        ``cell: {"row", "column"}`` も。``wait=False`` では ``queued: True`` が付く。
        マウスで押したとき、点の下にあった中の部品に届けたなら ``pressed_widget``（その
        要約）、どの部品もイベントを受け取らなかったなら ``accepted: False`` と ``hint``。
        メニューを持つ ``QAction`` では ``menu_opened``。
    """
    del iface  # unused
    if kind not in _CLICK_KINDS:
        return {
            "success": False,
            "error": "invalid_argument",
            "message": f"kind must be one of {_CLICK_KINDS}, not {kind!r}",
        }
    widget, error = _resolve_actionable_widget(selector, operation="click")
    if error is not None:
        return error

    result: dict[str, Any] = {"success": True, "widget": _widget_summary(widget)}
    click = getattr(widget, "click", None)
    if kind != "left" or cell is not None:
        press = _mouse_press(widget, kind, cell, result)
        if isinstance(press, dict):
            return _masked(widget, press)
    elif isinstance(widget, QWidget) and callable(click):
        button = widget

        def click_button() -> None:
            reveal(button)
            focus_like_a_click(button)
            click()

        press = click_button
    elif isinstance(widget, QComboBox):
        combo = widget

        def open_list() -> None:
            # 部品自身の呼び出しに揃えて一覧を開く（D7）。開くのは待たない（メニューと同じく
            # scope="popup" の auto-wait が待つ）。開くのが目的なのでアニメーションも止めない
            reveal(combo)
            focus_like_a_click(combo)
            combo.showPopup()

        press = open_list
    elif isinstance(widget, QAction):
        menu = _menu_showing(widget)
        if menu is not None:
            # 開いているポップアップの項目は、メニューから選ぶ（#22）。trigger() では
            # `QMenu.exec()` がその項目を返さないので、選んだ項目で分岐する処理が進まない
            def choose_item() -> None:
                activate_menu_action(menu, widget)

            press = choose_item
        elif widget.menu() is not None:
            # trigger() は triggered を出すだけで、メニューは開かない
            action = widget

            def open_menu() -> dict:
                return _open_action_menu(action)

            press = open_menu
        else:
            press = widget.trigger
    elif callable(click):
        press = click
    elif isinstance(widget, QWidget):
        # click() を持たない独自の部品も、人は押せる。中心へのマウスで押す（D6）
        press = _mouse_press(widget, "left", None, result)
        if isinstance(press, dict):
            return press
    else:
        return {
            "success": False,
            "error": "widget_not_clickable",
            "widget": _widget_summary(widget),
        }

    if not wait:
        queued.run_later(_checked(widget, "click", press), what="qgis_click_widget", target=widget)
        result["queued"] = True
        return result
    outcome = press()
    if isinstance(outcome, dict):
        if outcome.get("success") is False:
            return outcome  # 押す点に当たらなかった、メニューが開かなかった など
        result.update(outcome)
    active = real(QApplication.activeWindow())
    if isinstance(widget, QWidget) and active is not None:
        # 人の道は Qt の中のアクティブな窓を替え、click は戻さない（ADR-0007 D8）。
        # scope="active_window" の指す先が記録から分かるように残す
        result["active_window"] = {**_widget_summary(active), "title": active.windowTitle()}
    return result


def _mouse_press(
    widget: Any, kind: str, cell: Any, result: dict, *, through: bool = True
) -> Callable[[], dict] | dict:
    """Qt のマウスのイベントで押す処理を作る（#24）。押せないときは失敗の dict を返す。

    人が画面のその点を押したときと同じ部品に送る：

    - 点は、``cell`` があればその行のセルの中心（表示する位置まで scroll してから）、
      無ければ widget の中心。チェックの付く ``QGroupBox`` の左とダブルは、チェックの印
      （中心を押しても切り替わらない）
    - スクロールする部品（``QAbstractScrollArea`` の全部。文章の欄・図の画面・表など）は
      ``viewport()`` の点で見る。本体に送ったマウスのイベントは、Qt が受け取らない
    - 送る先は、その点にある一番内側の部品（``_hit_at``）。入れ物や複合部品に送っても、
      中の部品には届かない。受け取らない部品（``QLabel`` など）からは、Qt が親へ流す
    - 項目の並ぶ部品（メニューバーなど）の、項目の無い点は ``no_item_at_point``
    - どの部品も受け取らなければ ``accepted: False`` を添える。失敗にはしない：処理した
      うえで ``ignore()`` する自作の部品や、イベントフィルタで受ける部品と区別できない

    ``QAction`` は位置が無いので押せない。``through=False`` は、セルの中の部品でなく view
    そのものに送る（行を選ぶ ``select`` 用）。

    修飾キー（Ctrl / Shift の複数行の選択）は、ここに ``modifiers`` を足せば通る形。
    """
    if not isinstance(widget, QWidget):
        return {
            "success": False,
            "error": "widget_not_clickable",
            "widget": _widget_summary(widget),
        }
    index = None
    if cell is not None:
        if not isinstance(widget, QAbstractItemView):
            return {
                "success": False,
                "error": "cell_needs_a_view",
                "widget": _widget_summary(widget),
            }
        index, error = _resolve_row(widget, cell)
        if error is not None:
            return error
        # 隠した列（ID の列など、行の目印にだけ使う）のセルは人には押せないので、
        # 同じ行の見えている最初の列に送る
        index = _visible_cell(widget, index)
        if index is None:
            return {
                "success": False,
                "error": "no_visible_column",
                "widget": _widget_summary(widget),
            }
        if not index.flags() & Qt.ItemFlag.ItemIsEnabled:
            # 無効な項目は、押しても Qt が黙って無視する
            return {
                "success": False,
                "error": "cell_disabled",
                "cell": _cell_summary(widget, index),
                "widget": _widget_summary(widget),
            }
        result["cell"] = _cell_summary(widget, index)
        collapsed, error = _collapsed_ancestors(widget, index)
        if error is not None:
            return error
        if collapsed:
            result["expanded"] = collapsed
    target = widget.viewport() if isinstance(widget, QAbstractScrollArea) else widget
    # 積んでから押すまでにモデルが変わっても、同じ項目を追えるように
    persistent = QPersistentModelIndex(index) if index is not None else None
    view: Any = widget  # persistent があるのは、表・ツリー・リストのときだけ

    def press() -> dict:
        if persistent is None and kind != "right" and _is_checkable_group(widget):
            return _press_group_check(widget, kind)
        reveal(widget)
        pos = target.rect().center()
        if persistent is not None:
            if not persistent.isValid():
                return _missed(widget, "row_gone", "the row was removed before the click")
            current = view.model().index(persistent.row(), persistent.column(), persistent.parent())
            _expand_ancestors(view, current)  # 人と同じく、畳まれた段を開いてから押す
            view.scrollTo(current)
            # セルが viewport より広いと、中心が画面の外になる。見えている部分の中心へ
            rect = view.visualRect(current).intersected(target.rect())
            if rect.isEmpty():
                return _missed(widget, "click_missed", "the cell is not on the screen")
            pos = rect.center()
            hit = view.indexAt(pos)
            if hit.row() != current.row() or hit.parent() != current.parent():
                return _missed(widget, "click_missed", f"the point hits row {hit.row()}")
        return _press_at(target, pos, kind, through=through)

    return press


def _press_at(target: QWidget, pos: Any, kind: str, *, through: bool = True) -> dict:
    """``target`` の ``pos`` を押す。失敗の dict か、結果に添えるもの（:func:`_mouse_press`）。"""
    reveal(target, pos)
    hit, local = _hit_at(target, pos) if through else (target, pos)
    refused = covered_point(hit, local)
    if refused is None and kind != "right":
        refused = _no_item_at(hit, local)
    if refused is not None:
        return refused
    extra: dict[str, Any] = {}
    if hit is not target:
        extra["pressed_widget"] = _widget_summary(hit)
    focus_like_a_click(hit)
    if not _send_mouse(hit, local, kind):
        extra["accepted"] = False
        extra["hint"] = (
            "no widget took the event; if nothing happened, "
            "point the selector at the widget that reacts"
        )
    return extra


def _hit_at(target: QWidget, pos: Any) -> tuple[QWidget, Any]:
    """``target`` の ``pos`` にある一番内側の部品と、その部品の座標での点。"""
    child = real(target.childAt(pos))
    if child is None:
        return target, pos
    return child, child.mapFrom(target, pos)


def _no_item_at(hit: QWidget, pos: Any) -> dict | None:
    """項目の並ぶ部品で、点に項目が無ければ失敗の dict（押しても何も起きない）。"""
    if isinstance(hit, (QMenuBar, QMenu)):
        action = hit.actionAt(pos)
        if action is not None and not action.isSeparator():
            return None
        hint = 'click the item itself ({"class": "QAction", "text": ...})'
    elif isinstance(hit, QTabBar):
        if hit.tabAt(pos) >= 0:
            return None
        hint = "use select on the QTabWidget with the tab's name"
    else:
        return None
    return {
        **_missed(hit, "no_item_at_point", "there is no item at the centre of the widget"),
        "hint": hint,
    }


def _is_checkable_group(widget: Any) -> bool:
    """チェックの付く枠か（role は ``CheckBox``、snapshot に ``checked`` が出る）。"""
    return isinstance(widget, QGroupBox) and widget.isCheckable()


def _press_group_check(box: Any, kind: str = "left") -> dict:
    """チェックの付く枠の、チェックの印を押す（``clicked`` が出る）。

    ``initStyleOption`` は protected で、C++ が作った枠では呼べないので、Qt の
    ``QGroupBox::initStyleOption`` と同じ形を組んで style に位置を聞く。
    """
    option = QStyleOptionGroupBox()
    option.initFrom(box)
    option.text = box.title()
    option.lineWidth = 1
    option.midLineWidth = 0
    option.textAlignment = box.alignment()
    controls = QStyle.SubControl
    option.subControls = controls.SC_GroupBoxFrame | controls.SC_GroupBoxCheckBox
    if box.title():
        option.subControls |= controls.SC_GroupBoxLabel
    if box.isFlat():
        option.features |= QStyleOptionFrame.FrameFeature.Flat
    option.state |= QStyle.StateFlag.State_On if box.isChecked() else QStyle.StateFlag.State_Off
    style, group = box.style(), QStyle.ComplexControl.CC_GroupBox
    pos = style.subControlRect(group, option, controls.SC_GroupBoxCheckBox, box).center()
    # Qt が押されたときに見るのと同じ判定
    if style.hitTestComplexControl(group, option, pos, box) not in (
        controls.SC_GroupBoxCheckBox,
        controls.SC_GroupBoxLabel,
    ):
        return _missed(box, "click_missed", "the check box of the group box was not found")
    if box.childAt(pos) is not None:
        return _missed(box, "click_missed", "a widget inside the group box covers its check box")
    return _press_at(box, pos, kind, through=False)


def _action_hosts(action: Any) -> list[QWidget]:
    """``action`` が画面に出ている部品（メニューバー・開いたメニュー・ツールバーとそのボタン）。

    メインウィンドウなど、ショートカットのためだけに載せた部品は入れない。
    """
    # Qt 6 で associatedObjects に替わった
    getter = getattr(action, "associatedObjects", None) or action.associatedWidgets
    return [
        host
        for host in map(real, getter())
        if isinstance(host, (QMenuBar, QMenu, QToolBar, QToolButton)) and host.isVisible()
    ]


def _open_action_menu(action: Any) -> dict:
    """メニューを持つ ``QAction`` を、人と同じく載っている部品の上で押して開く。

    - メニューバー：その項目の位置を押す。もう開いていれば押さない（押すと閉じる）
    - 開いているメニューの項目：下位メニューを開く（:func:`activate_menu_action`）
    - ツールバーなどのボタン：``InstantPopup`` はメニューを開く（閉じるまで返らない）。
      ほかは、人が押しても出るのはボタン自身の動きなので、``menu_opened: False`` で返す

    どこにも出ていなければ、人には押せないので ``menu_not_opened``。
    """
    menu = action.menu()
    if menu.isVisible():
        return {"menu_opened": True}
    hosts = [host for host in _action_hosts(action) if _is_not_covered_by_modal(host)]
    for host in hosts:
        if isinstance(host, QMenuBar):
            return _press_menu_bar(host, action, menu)
    for host in hosts:
        if isinstance(host, QMenu):
            activate_menu_action(host, action)
            return {}
    for host in hosts:
        button = host.widgetForAction(action) if isinstance(host, QToolBar) else host
        if not isinstance(button, QToolButton) or not button.isVisible():
            continue
        reveal(button)
        focus_like_a_click(button)
        if button.popupMode() == QToolButton.ToolButtonPopupMode.InstantPopup:
            button.showMenu()
            return {"menu_opened": True}
        button.click()
        return {
            "menu_opened": False,
            "hint": "the button's own action ran; its menu opens only from the button's arrow",
        }
    return _menu_not_opened(
        action,
        "the menu item is not on the screen",
        'open its parent menu first, then click the item with scope="popup"',
    )


def _press_menu_bar(bar: QMenuBar, action: Any, menu: QMenu) -> dict:
    rect = bar.actionGeometry(action).intersected(bar.rect())
    if rect.isEmpty():
        return _menu_not_opened(
            action, "the item does not fit in the menu bar", "widen the window, then try again"
        )
    # アニメーションがあると、メニューは後から現れて、開いたかをここで確かめられない
    with _without_effect(Qt.UIEffect.UI_AnimateMenu):
        pressed = _press_at(bar, rect.center(), "left")
    if pressed.get("success") is False:
        return pressed
    if not menu.isVisible():
        return _menu_not_opened(action, "the menu did not open", "it may be empty or disabled")
    return {"menu_opened": True}


def _menu_not_opened(action: Any, message: str, hint: str) -> dict:
    return {**_missed(action, "menu_not_opened", message), "hint": hint}


@contextmanager
def _without_effect(effect: Any) -> Iterator[None]:
    """アプリ全体の画面の効果を、この間だけ止める（元の設定に戻す）。"""
    before = QApplication.isEffectEnabled(effect)
    QApplication.setEffectEnabled(effect, False)
    try:
        yield
    finally:
        QApplication.setEffectEnabled(effect, before)


def reveal(widget: QWidget, pos: Any = None) -> None:
    """``QScrollArea`` の中で画面の外なら、見える所まで出す（ADR-0007 D2.3）。

    ``pos`` は、大きな部品のどこを押すか（``widget`` の座標）。入れ子の ``QScrollArea`` は
    内側から順に動かす。スクロールで出せないものはそのままで、押す前の確かめが断る。
    """
    area = widget.parentWidget()
    while area is not None:
        if isinstance(area, QScrollArea) and area.viewport().isAncestorOf(widget):
            if pos is None:
                area.ensureWidgetVisible(widget)
            elif not area.viewport().rect().contains(widget.mapTo(area.viewport(), pos)):
                point = widget.mapTo(area.widget(), pos)
                area.ensureVisible(point.x(), point.y())
        if area.isWindow():
            return
        area = area.parentWidget()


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
_CHECK_STATES = {0: "unchecked", 1: "partial", 2: "checked"}


def read_rows(params: dict, iface: Any = None) -> dict:
    """表・ツリー・リストの行を、snapshot の上限（100 行）なしに読む（#36）。

    params:
        - ``selector``: 対象の view
        - ``start``: 読み始める行（既定 0）
        - ``max_rows``: 読む行の数（既定・上限 ``_MAX_READ_ROWS``）。残りは ``start`` を
          進めて読む
        - ``path``: ツリーの段（#30 と同じ形）。その段の子の行を読む
        - ``role``: 読む値。``"display"``（既定。表示の値）/ ``"edit"`` / ``"user"``
          （行に持たせた ID など）/ ``"check"``（``checked`` / ``unchecked`` /
          ``partial``、チェックの無いセルは None）/ ``"tooltip"``、または Qt のロールの番号
        - ``cell``: 1 つのセルだけ読む（``click`` の ``cell`` と同じ形。:func:`_resolve_row`）。
          ``start`` / ``max_rows`` / ``path`` とは一緒に使わない

    Returns:
        ``{"success": True, "columns": [...], "rows": [[...]], "row_count": n,
        "start": s}``。リストは 1 列（表示している列）で ``columns`` は無い。
        隠した行も読む（データとして読むため。``setRowHidden`` を見るなら snapshot）。
        ``cell`` 付きなら ``{"success": True, "cell": {"row", "column", ...}, "value": 値}``
        （行を探す規則は ``click`` と同じなので、隠した行は ``row_hidden``）。
        秘密を並べる表（:func:`_is_secret_widget`）の値は None にして ``masked: True``。
    """
    del iface
    # 読むだけなので、無効な（灰色の）表も読む
    widget, error = _resolve_actionable_widget(params.get("selector") or {}, operation="read")
    if error is not None:
        return error
    if not isinstance(widget, QAbstractItemView) or widget.model() is None:
        return {"success": False, "error": "not_an_item_view", "widget": _widget_summary(widget)}
    start = params.get("start", 0)
    max_rows = params.get("max_rows", _MAX_READ_ROWS)
    if not _is_index(start) or start < 0:
        return _invalid(widget, start, "start: a non-negative integer")
    if max_rows is None:
        max_rows = _MAX_READ_ROWS
    if not _is_index(max_rows) or max_rows < 0:
        return _invalid(widget, max_rows, "max_rows: a non-negative integer")
    role_name = params.get("role", "display")
    if _is_index(role_name):
        role = role_name
    elif role_name in _ROLES:
        role = _ROLES[role_name]
    else:
        return _invalid(widget, role_name, f"role: one of {sorted(_ROLES)} or a Qt role number")
    model = widget.model()
    if params.get("cell") is not None:
        return _read_cell(widget, params, role)
    parent = widget.rootIndex()
    if params.get("path") is not None:
        index, error = _resolve_row(widget, {"path": params["path"]})
        if error is not None:
            return _masked(widget, error)
        parent = model.index(index.row(), 0, index.parent())
    _fetch_children(model, parent)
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
    if not is_list:
        result["columns"] = [_display_header(model, c) for c in columns]
    if _is_secret_widget(widget):
        result["rows"] = [[None] * len(columns) for _ in result["rows"]]
        result["masked"] = True
    return result


def _read_cell(widget: QAbstractItemView, params: dict, role: Any) -> dict:
    """``read_rows`` の ``cell`` 付き：1 つのセルの値を読む。"""
    mixed = [k for k in ("max_rows", "path") if params.get(k) is not None]
    if params.get("start") not in (None, 0):
        mixed.insert(0, "start")
    if mixed:
        return _invalid(widget, params["cell"], f"cell without {', '.join(mixed)}")
    index, error = _resolve_row(widget, params["cell"])
    if error is not None:
        return _masked(widget, error)
    try:
        data = index.data(role)
    except Exception:  # noqa: BLE001 - 読めないセルは None
        data = None
    result: dict[str, Any] = {
        "success": True,
        "cell": _cell_summary(widget, index),
        "value": _role_value(data, role),
    }
    return _masked(widget, result)


def _role_value(data: Any, role: Any) -> Any:
    """セルの値を返す形にする。チェックは ``checked`` / ``unchecked`` / ``partial``。"""
    if role == Qt.ItemDataRole.CheckStateRole:
        return _check_state(data)
    return _jsonable(data)


def _check_state(data: Any) -> str | None:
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


def close_widget(selector: dict, iface: Any = None, *, wait: bool = True) -> dict:
    """selector の widget の窓を、人が × を押したときと同じく閉じる（#34）。

    窓（``widget.window()``）に ``close()`` を呼ぶので ``closeEvent`` が走る
    （``QDialog`` なら ``reject()`` 相当）。``closeEvent`` が「保存しますか」などを
    ``exec()`` で出す窓は、ほかの操作と同じく ``wait=False`` で積み、dialog handler か
    Locator で答える。

    QGIS のメインウィンドウは閉じない（アプリケーションが終わるため）。

    Returns:
        ``{"success": True, "window": 要約, "closed": bool}``。``closeEvent`` で閉じるのを
        断った窓は ``closed: false``（人が × を押して「キャンセル」したときと同じで、
        失敗ではない）。``wait=False`` では ``closed`` の代わりに ``queued: True``。
    """
    widget, error = _resolve_actionable_widget(selector, operation="close")
    if error is not None:
        return error
    window = widget.window() if isinstance(widget, QWidget) else None
    if window is None:
        return {
            "success": False,
            "error": "widget_not_closable",
            "message": "the selector does not point to a widget in a window",
            "widget": _widget_summary(widget),
        }
    main = iface.mainWindow() if iface is not None and hasattr(iface, "mainWindow") else None
    if main is not None and window is main:
        return {
            "success": False,
            "error": "widget_not_closable",
            "message": "closing the main window would quit QGIS",
            "widget": _widget_summary(window),
        }
    summary = {**_widget_summary(window), "title": window.windowTitle()}
    result: dict[str, Any] = {"success": True, "window": summary}
    if not wait:
        queued.run_later(
            _checked(widget, "close", window.close), what="qgis_close_widget", target=window
        )
        result["queued"] = True
        return result
    result["closed"] = bool(window.close())
    return result


def focus_like_a_click(widget: Any) -> None:
    """人が ``widget`` を押したときと同じく、窓をアクティブにしてフォーカスを移す。

    人は窓を押してから操作するので、まず :func:`activate_window` で窓を Qt の中で
    アクティブにする（アクティブでない窓では、フォーカスを移しても FocusIn / FocusOut が
    送られず、表のセルのエディタが確定しない）。そのうえで Qt と同じく、押された widget
    から親へたどり、``ClickFocus`` を受ける最初の widget にフォーカスを渡す（窓の境で
    止まる）。``click()`` / ``sendEvent`` ではこれが起きないので、ここで同じことをする。
    """
    if isinstance(widget, QWidget):
        activate_window(widget)
    current = widget if isinstance(widget, QWidget) else None
    while current is not None:
        if current.isEnabled() and current.focusPolicy() & Qt.FocusPolicy.ClickFocus:
            current.setFocus(Qt.FocusReason.MouseFocusReason)
            return
        if current.isWindow():
            return
        current = current.parentWidget()


class WindowActivationUnavailable(RuntimeError):
    """この Qt では、窓を Qt の中でアクティブにする道が無い（ADR-0007 D8）。"""


def activate_window(widget: QWidget) -> QWidget:
    """``widget`` の窓を Qt の中でアクティブにする（人が窓を押したのと同じ）。

    ``QApplication.setActiveWindow`` 自体は OS の前面の窓を変えない（Qt 自身の autotest が
    窓マネージャ無しでフォーカスを試す手）。ただし QGIS が前に出ているときは、このあと
    部品へフォーカスを移すと Qt が OS にも頼む（:func:`acting_as_a_person`）。テスト中の
    QGIS は前に出ていないことが多く、アクティブでない窓では、フォーカスを移しても
    FocusIn / FocusOut が送られない。窓をアクティブにする処理はここだけに置く
    （``setActiveWindow`` は Qt 6.5 で非推奨。使える道が無い版では、黙って何もしないのでは
    なく :class:`WindowActivationUnavailable` を上げる）。
    """
    window = widget.window()
    if real(QApplication.activeWindow()) is not window:
        _set_active_window(window)
    return window


def _set_active_window(window: QWidget | None) -> None:
    setter = getattr(QApplication, "setActiveWindow", None)
    if setter is None:
        raise WindowActivationUnavailable(
            "QApplication.setActiveWindow is not available in this Qt"
        )
    setter(window)


@contextmanager
def acting_as_a_person(widget: QWidget, *, restore: bool) -> Iterator[dict]:
    """人の道で操作する間、``widget`` の窓を Qt の中でアクティブにする（ADR-0007 D8）。

    ``restore=True`` は、フォーカスを残さない操作（``fill`` / ``select`` / ``check`` など）
    のため。操作の前の Qt の中のアクティブな窓と、そのフォーカスのある部品を覚えておき、
    操作のあとでそこへ戻す。人が QGIS で打っている最中でも、人の打鍵は人の欄へ入り、
    人が別の欄へ移ったときの確定（``editingFinished``）も出る。戻すフォーカスの理由は
    ``OtherFocusReason``（全体を選ばない）。合図は操作の中で出終わっているので、戻しても
    操作の結果は変わらない。

    戻さないとき：操作の間にモーダルかポップアップが開いた（モーダルの裏の窓をアクティブに
    すると、モーダルで打ちかけの欄が確定してしまう）、前の窓が消えたか隠れた。前の
    フォーカスの部品が消えた・隠れた・無効になったときは、窓だけ戻す。前がどこでも
    なかった（QGIS が前に出ていないテスト）なら、アクティブな窓も「無し」に戻す。

    QGIS が前に出ている（アプリがアクティブな）とき、アクティブな窓の部品へフォーカスを
    移すと、Qt は OS にもその窓のアクティブ化を頼む（人が窓を押したのと同じく、OS の
    前面もその窓へ移る）。その知らせは後から届くので、戻す前に届けておく（:func:`_settle`）。
    届く前に戻すと、あとから届いた知らせが操作した窓をまたアクティブにし、人の打鍵が
    そちらへ入る。戻すときのフォーカスの移動が、OS へ元の窓のアクティブ化を頼む。

    ``restore=False`` は ``click`` / ``press`` など、人がクリックしたあとと同じく
    操作した窓と部品にフォーカスを残すのが目的の操作のため。

    yield する dict に ``window``（アクティブにした窓の要約）、``restore=True`` なら
    ``restored``（戻したか）を入れる。結果に載せると、記録から ``scope="active_window"``
    の指す先が分かる。
    """
    before = real(QApplication.activeWindow())
    before_focus = real(before.focusWidget()) if before is not None else None
    modal = real(QApplication.activeModalWidget())
    popup = real(QApplication.activePopupWidget())
    window = activate_window(widget)
    info: dict[str, Any] = {"window": {**_widget_summary(window), "title": window.windowTitle()}}
    try:
        yield info
    finally:
        if restore:
            _settle(window)
            info["restored"] = _give_back(before, before_focus, modal, popup, widget)


def _settle(window: QWidget) -> None:
    """OS へ頼んだ ``window`` のアクティブ化の知らせを、ここで届ける。

    アプリがアクティブでない（QGIS が前に出ていない）なら Qt は OS に頼まないので、
    届くものは無い。人の入力とソケット（次の呼び出し）は処理せず、積んだ処理
    （:mod:`queued`）は動かさない。
    """
    if QGuiApplication.applicationState() != Qt.ApplicationState.ApplicationActive:
        return
    if QGuiApplication.focusWindow() is window.windowHandle():
        return
    with queued.held():
        QApplication.processEvents(
            QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents
            | QEventLoop.ProcessEventsFlag.ExcludeSocketNotifiers
        )


def _give_back(before: Any, before_focus: Any, modal: Any, popup: Any, widget: Any) -> bool:
    """:func:`acting_as_a_person` の戻し方。戻したら True。

    操作した部品（とその中）へはフォーカスを戻さない（``fill(commit=False)`` のあとの
    ``fill`` / ``blur`` は、その欄を離れるのが目的）。
    """
    if (
        real(QApplication.activeModalWidget()) is not modal
        or real(QApplication.activePopupWidget()) is not popup
    ):
        return False
    if before is None:
        _set_active_window(None)
        return True
    if not _alive_and_shown(before):
        return False
    _set_active_window(before)
    if (
        before_focus is not None
        and _alive_and_shown(before_focus)
        and before_focus.isEnabled()
        and before_focus.window() is before
        and not _within(before_focus, widget)
    ):
        before_focus.setFocus(Qt.FocusReason.OtherFocusReason)
    return True


def _within(focus: Any, widget: Any) -> bool:
    """``focus`` が ``widget`` そのものか、その中の部品か。"""
    try:
        return focus is widget or bool(widget.isAncestorOf(focus))
    except RuntimeError:  # C++ の側が消えた
        return False


def _alive_and_shown(widget: Any) -> bool:
    try:
        return bool(widget.isVisible())
    except RuntimeError:  # C++ の側が消えた
        return False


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
    return {
        "success": False,
        "error": "point_covered",
        "message": "another widget is on top of the point; a person would click that instead",
        "pixel": [point.x(), point.y()],
        "covered_by": _widget_summary(hit),
        "widget": _widget_summary(target),
    }


def _missed(widget: Any, error: str, message: str) -> dict:
    return {
        "success": False,
        "error": error,
        "message": message,
        "widget": _widget_summary(widget),
    }


def _visible_cell(view: QAbstractItemView, index: Any) -> Any:
    """``index`` の列が隠れていれば、同じ行の見えている最初の列（画面の並び順）。

    隠れているかは ``_column_shown`` で見る（幅 0 の列も隠れている）。見えている列が
    1 つも無ければ None。リストは列を隠せないのでそのまま。
    """
    if not isinstance(view, (QTableView, QTreeView)):
        return index
    header = _column_header(view)
    if _column_shown(view, header, index.column()):
        return index
    model = view.model()
    for visual in range(header.count()):
        column = header.logicalIndex(visual)
        if _column_shown(view, header, column):
            return model.index(index.row(), column, index.parent())
    return None


def _column_header(view: Any) -> Any:
    """表・ツリーの横の見出し（列の幅と画面の並びを持つ）。"""
    return view.horizontalHeader() if isinstance(view, QTableView) else view.header()


def _column_shown(view: Any, header: Any, column: int) -> bool:
    """列が画面に出ているか。``setColumnHidden`` の列も、幅を 0 にした列
    （``setColumnWidth(c, 0)``。ID の列をこうして隠す表がある）も、人には押せない。"""
    return not view.isColumnHidden(column) and header.sectionSize(column) > 0


def _send_mouse(
    target: QWidget, pos: Any, kind: str, modifiers: Any = Qt.KeyboardModifier.NoModifier
) -> bool:
    """``target`` の ``pos`` にクリックを送る。どれかを部品（か、その親）が受け取れば True。

    ``"double"`` は press → release → doubleClick → release（``QTest.mouseDClick`` と
    同じ並び。最初の press で行が選ばれ、doubleClick で ``doubleClicked`` が出る）。
    ``"right"`` は右ボタンの press / release のあと ``QContextMenuEvent``（``sendEvent``
    では Qt が contextMenu を合成しないため）。

    途中で ``target`` が消えたら、残りは送らない（中の部品は、押された処理で作り直される
    ことがある。C++ が作った部品は、消えても wrapper からは分からない）。
    """
    button = Qt.MouseButton.RightButton if kind == "right" else Qt.MouseButton.LeftButton
    local = QPointF(pos)
    global_ = QPointF(target.mapToGlobal(pos))

    def event(kind_: Any, buttons: Any) -> QMouseEvent:
        return QMouseEvent(kind_, local, global_, button, buttons, modifiers)

    none = Qt.MouseButton.NoButton
    events: list[Any] = [
        event(QEvent.Type.MouseButtonPress, button),
        event(QEvent.Type.MouseButtonRelease, none),
    ]
    if kind == "double":
        events.append(event(QEvent.Type.MouseButtonDblClick, button))
        events.append(event(QEvent.Type.MouseButtonRelease, none))
    elif kind == "right":
        events.append(
            QContextMenuEvent(
                QContextMenuEvent.Reason.Mouse, pos, target.mapToGlobal(pos), modifiers
            )
        )
    gone = [False]
    connection = target.destroyed.connect(lambda *_: gone.__setitem__(0, True))
    accepted = False
    for each in events:
        QApplication.sendEvent(target, each)
        # 親へ流れた先で受け取られても、Qt が元のイベントに書き戻す
        accepted = accepted or each.isAccepted()
        if gone[0]:
            return True
    QObject.disconnect(connection)
    return accepted


def _resolve_row(view: QAbstractItemView, spec: Any) -> tuple[Any, dict | None]:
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
        return None, {"success": False, "error": "no_model", "widget": _widget_summary(view)}
    if _is_index(spec):
        spec = {"row": spec}
    if not isinstance(spec, dict) or len({"row", "text", "path"} & set(spec)) != 1:
        return None, _invalid(
            view, spec, '{"row": N}, {"text": ..., "column": ...} or {"path": [...]}'
        )
    unknown = [key for key in spec if key not in ("row", "text", "path", "column")]
    if unknown:
        # 黙って無視すると、列の指定を書き間違えたときに別の列に当たる
        return None, {
            **_invalid(view, spec, '{"row": N}, {"text": ..., "column": ...} or {"path": [...]}'),
            "message": f"unknown keys {unknown}; use row, text, path and column",
        }
    if "path" in spec:
        return _resolve_path(view, model, spec)
    return _resolve_in(view, model, view.rootIndex(), spec)


def _resolve_in(
    view: QAbstractItemView, model: Any, root: Any, spec: dict
) -> tuple[Any, dict | None]:
    """``root`` の直下の行を ``{"row"}`` か ``{"text", "column"}`` で探す。"""
    count = model.rowCount(root)
    column = spec.get("column")
    col: int | None = None
    if column is not None:
        col, error = _resolve_column(view, model, root, column)
        if error is not None:
            return None, error
    if "row" in spec:
        row = spec["row"]
        if not _is_index(row):
            return None, _invalid(view, row, "row number")
        if not 0 <= row < count:
            return None, _out_of_range(view, row, count)
        if _row_hidden(view, row, root):
            return None, {
                "success": False,
                "error": "row_hidden",
                "row": row,
                "widget": _widget_summary(view),
            }
        return model.index(row, col if col is not None else _first_column(view), root), None

    text = str(spec["text"])
    columns = [col] if col is not None else _columns(view, model, root)
    hits: list[tuple[int, int]] = []
    for row in range(count):
        if _row_hidden(view, row, root):
            continue
        for c in columns:
            if _cell_matches(view, model.index(row, c, root), text):
                hits.append((row, c))
                break
        if len(hits) > _MAX_AMBIGUOUS_ROWS:
            break  # 曖昧なのはもう分かった。大きな表を最後まで読まない
    if not hits:
        return None, {
            "success": False,
            "error": "row_not_found",
            "text": text,
            "column": column,
            "widget": _widget_summary(view),
        }
    if len(hits) > 1:
        return None, {
            "success": False,
            "error": "row_ambiguous",
            "text": text,
            "column": column,
            "rows": [row for row, _ in hits],
            "hint": "narrow with column, or use row",
            "widget": _widget_summary(view),
        }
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
        return None, _invalid(view, path, "a non-empty list of row texts or numbers")
    for step in path:
        if not (_is_index(step) or isinstance(step, str)):
            return None, _invalid(view, step, "row text (str) or row number (int)")
    parent = view.rootIndex()
    index = None
    for depth, step in enumerate(path):
        fetched = _fetch_children(model, parent)
        sub = {"row": step} if _is_index(step) else {"text": step}
        if "column" in spec:
            sub["column"] = spec["column"]
        index, error = _resolve_in(view, model, parent, sub)
        if error is not None:
            error["depth"] = depth
            error["path"] = path[: depth + 1]
            if fetched and error.get("error") in ("row_not_found", "index_out_of_range"):
                error["hint"] = "the rows are loaded lazily; wait and try again"
            return None, error
        parent = model.index(index.row(), 0, index.parent())
    return index, None


def _fetch_children(model: Any, parent: Any) -> bool:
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


def _row_path(view: QAbstractItemView, index: Any) -> list[int]:
    """``index`` の行の番号を、ツリーの上の段から並べる（一番上の段だけなら 1 つ）。"""
    root = view.rootIndex()
    rows: list[int] = []
    current = index
    while current.isValid() and current != root:
        rows.append(current.row())
        current = current.parent()
    return rows[::-1]


def _cell_summary(view: QAbstractItemView, index: Any) -> dict:
    """結果に出すセル。子の行なら、上の段からの行の番号 ``path`` も付ける。"""
    cell = {"row": index.row(), "column": index.column()}
    path = _row_path(view, index)
    if len(path) > 1:
        cell["path"] = path
    return cell


def _ancestors(view: QAbstractItemView, index: Any) -> list[Any]:
    """``index`` の上の段の項目（上から順。``rootIndex`` は含めない）。"""
    root = view.rootIndex()
    found = []
    parent = index.parent()
    while parent.isValid() and parent != root:
        found.append(parent)
        parent = parent.parent()
    return found[::-1]


def _collapsed_ancestors(
    view: QAbstractItemView, index: Any
) -> tuple[list[list[int]], dict | None]:
    """畳まれている上の段（開く段の ``path`` の list）。開けないツリーなら失敗。

    人は段を開いてから子の行を押す・選ぶ。``itemsExpandable`` が False のツリーは
    人にも開けないので ``row_collapsed`` で断る。
    """
    if not isinstance(view, QTreeView):
        return [], None
    collapsed = [a for a in _ancestors(view, index) if not view.isExpanded(a)]
    if collapsed and not view.itemsExpandable():
        return [], {
            "success": False,
            "error": "row_collapsed",
            "path": _row_path(view, collapsed[0]),
            "message": "the tree cannot be expanded (itemsExpandable is False)",
            "widget": _widget_summary(view),
        }
    return [_row_path(view, a) for a in collapsed], None


def _expand_ancestors(view: QAbstractItemView, index: Any) -> None:
    """畳まれている上の段を、上から開く。"""
    if isinstance(view, QTreeView):
        for ancestor in _ancestors(view, index):
            if not view.isExpanded(ancestor):
                view.expand(ancestor)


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
        header = _column_header(view)
        for visual in range(header.count()):
            column = header.logicalIndex(visual)
            if _column_shown(view, header, column):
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
    forms = {""} if value is None else {str(value), str(_jsonable(value))}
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
    names: list[Any] = [_display_header(model, c) for c in columns]
    if _is_index(column):
        if column in columns:
            return column, None
    else:
        same = [c for i, c in enumerate(columns) if str(names[i]) == str(column)]
        if len(same) == 1:
            return same[0], None
        if len(same) > 1:
            return None, {
                "success": False,
                "error": "column_ambiguous",
                "column": column,
                "columns": same,
                "hint": "use the column number",
                "widget": _widget_summary(view),
            }
    return None, {
        "success": False,
        "error": "column_not_found",
        "column": column,
        "available": names,
        "widget": _widget_summary(view),
    }


def _row_hidden(view: QAbstractItemView, row: int, root: Any) -> bool:
    try:
        if isinstance(view, QTreeView):
            return bool(view.isRowHidden(row, root))
        if isinstance(view, (QTableView, QListView)):
            return bool(view.isRowHidden(row))
    except Exception:  # noqa: BLE001 - 隠しの判定に失敗しても選べる方に倒す
        return False
    return False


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
    widget, error = _resolve_actionable_widget(selector, operation="blur")
    if error is not None:
        return {**error, "operation": "blur"}
    result: dict[str, Any] = {
        "success": True,
        "operation": "blur",
        "widget": _widget_summary(widget),
        "left": False,
    }
    focus = real(QApplication.focusWidget())
    if focus is None or not _within(focus, widget):
        return result
    with acting_as_a_person(widget, restore=True) as info:
        refused = _leave(widget, _typing_field(widget))
    result.update(left=True, value_after=_read_value(widget), **_window_keys(info))
    if refused is not None:
        result = {**result, **refused}
    return _masked(widget, result)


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
        selector: See ``_find_widget``.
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
            行の指定は ``click`` の ``cell`` と同じ（:func:`_resolve_row`）。人がそのセルの
            チェックを押せるとき（項目が有効で ``ItemIsUserCheckable``、列が見えている）
            だけ、モデルの ``setData(..., CheckStateRole)`` で入れる。``itemChanged`` /
            ``dataChanged`` は出るが、人のクリックの ``clicked`` は出ない。畳まれた段は開く
            （``expanded``）。
            値は ``"checked"`` / ``"unchecked"`` / ``"partial"`` の文字で返る。

    Returns:
        Dictionary with success flag, prior value, value after, and widget metadata.
        For a secret field (`_is_secret_widget`) ``prior_value`` and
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
    widget, error = _resolve_actionable_widget(selector, operation="read")
    if error is None and operation in _FITS:
        error = _wrong_method(widget, operation, cell)
    if error is None:
        error = _blocked(widget, operation)
    if error is not None:
        result = error
    else:
        prepared = _prepare(widget, value, cell, operation=operation, commit=commit)
        if "error" in prepared:
            result = _masked(widget, prepared)
        elif wait:
            result = _masked(widget, _set_and_verify(widget, value, prepared, verify=verify))
        else:
            result = _queue_widget_value(
                widget, value, prepared, verify=verify, operation=operation
            )
    return {**result, "operation": operation}


def _value_kind(widget: Any, cell: Any) -> str | None:
    """値の操作から見た部品の種類：``input`` / ``choice`` / ``toggle``。扱えなければ None。"""
    if cell is not None:
        return "toggle"  # 行のチェック（表・ツリー・リストでなければ _prepare_cell_check が断る）
    if _is_file_widget(widget) or isinstance(
        widget, (QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QDateTimeEdit)
    ):
        return "input"
    if isinstance(widget, (QComboBox, QTabWidget, QAbstractItemView)):
        return "choice"
    if isinstance(widget, (QCheckBox, QRadioButton)) or _is_checkable_group(widget):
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
    return {
        "success": False,
        "error": "wrong_method",
        "message": f"{operation} does not fit a {type(widget).__name__}",
        "hint": hint,
        "widget": _widget_summary(widget),
    }


_DATE_FORMAT = "yyyy-MM-dd"
_TIME_FORMAT = "HH:mm:ss"
_DATETIME_FORMAT = "yyyy-MM-ddTHH:mm:ss"

# チェックボックスに渡せる文字（#23。bool("false") は True なので、文字は決めた
# ものだけ受ける）
_BOOL_STRINGS = {"true": True, "false": False}


def _queue_widget_value(
    widget: Any, value: Any, prepared: dict, *, verify: bool, operation: str
) -> dict:
    """``wait=False`` の値の操作：入れる前の確認は済んでいる。残りを積む。"""
    prior = _reader(widget, prepared)()

    def run() -> dict:
        return _masked(widget, _set_and_verify(widget, value, prepared, verify=verify))

    queued.run_later(_checked(widget, operation, run), what=f"qgis_{operation}", target=widget)
    result: dict[str, Any] = {
        "success": True,
        "queued": True,
        "widget": _widget_summary(widget),
        "prior_value": prior,
    }
    if "cell" in prepared:
        result["cell"] = prepared["cell"]
    if prepared.get("expanded"):
        result["expanded"] = prepared["expanded"]
    return _masked(widget, result)


def _prepare(widget: Any, value: Any, cell: Any, *, operation: str, commit: bool) -> dict:
    """入れる前の確認。``cell`` 付きは行のチェック（:func:`_prepare_cell_check`）。

    人の操作の段（``fill`` / ``select`` / ``check`` / ``uncheck``）は人の道、``set_value`` は
    setter の道。人の道も、値の形・候補・範囲の確かめと読み直しは setter の道と同じ。
    """
    if cell is not None:
        prepared = _prepare_cell_check(widget, cell, value)
        if operation == "set_value" or "error" in prepared:
            return prepared
        return {**prepared, "apply": _row_check_by_hand(widget, prepared)}
    if operation == "fill":
        return _prepare_fill(widget, value, commit=commit)
    if operation == "select":
        return _prepare_select(widget, value)
    if operation in ("check", "uncheck"):
        return _prepare_toggle(widget, value)
    return _prepare_widget_value(widget, value)


def _reader(widget: Any, prepared: dict) -> Callable[[], Any]:
    """値を読む処理。行のチェックは ``prepared["read"]``、ほかは :func:`_read_value`。"""
    return prepared.get("read") or (lambda: _read_value(widget))


def _set_and_verify(widget: Any, value: Any, prepared: dict, *, verify: bool) -> dict:
    """``prepared["apply"]`` で値を入れ、読み直して ``prepared["expected"]`` と比べる。"""
    read = _reader(widget, prepared)
    prior = read()
    try:
        outcome = prepared["apply"]()
    except Exception as exc:  # noqa: BLE001 - Qt / 利用側の slot の失敗を返す
        return {
            "success": False,
            "error": "set_value_failed",
            "message": str(exc),
            "widget": _widget_summary(widget),
        }
    after = read()
    # 人の道は、アクティブにした窓などを足す。途中の入力などは失敗の dict で返す
    extra = outcome if isinstance(outcome, dict) else {}
    if extra.get("success") is False:
        return {
            **extra,
            "prior_value": prior,
            "value_after": after,
            "widget": _widget_summary(widget),
        }
    result: dict[str, Any] = {
        "success": True,
        "widget": _widget_summary(widget),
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
        return {
            "success": False,
            "error": "value_not_applied",
            "requested": value,
            "expected": expected,
            "value_after": after,
            "prior_value": prior,
            **({"cell": prepared["cell"]} if "cell" in prepared else {}),
            # 番号で選んだコンボは、文字が同じでも違う項目のことがある
            **({"index_after": widget.currentIndex()} if isinstance(widget, QComboBox) else {}),
            "widget": _widget_summary(widget),
        }
    return result


def _masked(widget: Any, result: dict) -> dict:
    """秘密の欄の結果から、値を外に出さないように伏せる。

    失敗の結果は、頼まれた値（``value`` / ``text``）や、ほかの行の中身（``available``）も
    持つので落とす。
    """
    if not _is_secret_widget(widget):
        return result
    for key in ("prior_value", "value_after", "expected", "value"):
        if key in result:
            result[key] = None
    for key in ("requested", "text", "available", "candidates"):
        result.pop(key, None)
    result["masked"] = True
    return result


def _prepare_widget_value(widget: Any, value: Any) -> dict:  # noqa: C901 - widget 種別の列挙
    """入れる前の確認。``{"apply", "expected"}`` か、失敗の dict を返す。

    ``expected`` は、入ったあとに :func:`_read_value` が返すはずの値。その場で
    確かめられる失敗（読み取り専用・範囲外の番号・候補に無い文字・形の違う値）は
    ここで返すので、``wait=False`` でも戻り値で分かる。
    """
    # 読み取り専用は、呼ぶ前に _blocked が widget_readonly で断っている
    if _is_file_widget(widget):
        return _prepare_file_path(widget, value)
    if isinstance(widget, QLineEdit):
        text = str(value)
        return {"apply": lambda: widget.setText(text), "expected": text}
    if isinstance(widget, (QPlainTextEdit, QTextEdit)):
        text = str(value)
        return {"apply": lambda: widget.setPlainText(text), "expected": text}
    if isinstance(widget, QComboBox):
        texts = [widget.itemText(i) for i in range(widget.count())]
        if _is_index(value):
            if not 0 <= value < len(texts):
                return _out_of_range(widget, value, len(texts))
            idx = value
        else:
            idx, error = _only_item(widget, value, texts, "combo_item_not_found")
            if error is not None:
                return error
        item = widget.model().index(idx, widget.modelColumn(), widget.rootModelIndex())
        # PyQt5-stubs では ItemFlags の真偽が int になっている
        if not item.flags() & Qt.ItemFlag.ItemIsEnabled:  # pyright: ignore[reportGeneralTypeIssues]
            message = f"item {idx} of the combo box is disabled"
            return _item_refused(widget, "item_disabled", message)
        prepared = {
            "apply": lambda: widget.setCurrentIndex(idx),
            "expected": texts[idx],
            "index": idx,
        }
        if _is_index(value):
            # 同じ文字の項目があると、文字では別の項目が選ばれていても分からない
            prepared["same"] = lambda _after, _expected: widget.currentIndex() == idx
        return prepared
    if isinstance(widget, (QCheckBox, QRadioButton)) or _is_checkable_group(widget):
        checked = _as_bool(value)
        if checked is None:
            return _invalid(widget, value, "true / false")
        return {"apply": lambda: widget.setChecked(checked), "expected": checked}
    if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
        integer = isinstance(widget, QSpinBox)
        number = _as_number(value, integer=integer)
        if number is None:
            return _invalid(widget, value, "int" if integer else "float")
        return {"apply": lambda: widget.setValue(number), "expected": number}
    if isinstance(widget, QDateTimeEdit):
        return _prepare_date_time(widget, value)
    if isinstance(widget, QTabWidget):
        texts = [widget.tabText(i) for i in range(widget.count())]
        if _is_index(value):
            if not 0 <= value < len(texts):
                return _out_of_range(widget, value, len(texts))
            idx = value
        else:
            idx, error = _only_item(widget, value, texts, "tab_not_found")
            if error is not None:
                return error
        if not widget.isTabEnabled(idx):
            return _item_refused(widget, "item_disabled", f"tab {idx} is disabled")
        return {"apply": lambda: widget.setCurrentIndex(idx), "expected": idx, "index": idx}
    if isinstance(widget, QListWidget) and isinstance(value, str):
        # 整数の 0 ではなく MatchFlag を渡す（PyQt は 0 を型で弾く、#23）
        items = [i for i in widget.findItems(value, Qt.MatchFlag.MatchExactly) if not i.isHidden()]
        if not items:
            count = widget.count()
            items = [widget.item(i) for i in range(min(count, _MAX_ITEM_ROWS))]
            texts = [item.text() for item in items if item is not None]
            return _not_found("list_item_not_found", widget, value, texts)
        if len(items) > 1:
            return {
                "success": False,
                "error": "row_ambiguous",
                "text": value,
                "rows": sorted(widget.row(i) for i in items),
                "hint": "use the row number",
                "widget": _widget_summary(widget),
            }
        row = widget.row(items[0])
        refused = _disabled_row(widget, widget.model().index(row, 0))
        if refused is not None:
            return refused
        return {
            "apply": lambda: widget.setCurrentRow(row),
            "expected": row,
            "target": QPersistentModelIndex(widget.model().index(row, 0)),
        }
    if isinstance(widget, (QListView, QTreeView, QTableView)):
        index, error = _resolve_row(widget, value)
        if error is None and not (isinstance(value, dict) and "column" in value):
            index = _enabled_cell(widget, index)
        error = error or _disabled_row(widget, index)
        if error is not None:
            return error
        collapsed, error = _collapsed_ancestors(widget, index)
        if error is not None:
            return error
        path = _row_path(widget, index)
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
            _expand_ancestors(widget, current)  # 人と同じく、畳まれた段を開いてから選ぶ
            widget.selectionModel().setCurrentIndex(current, flags)

        # 一番上の段の行は今まで通り番号、子の行は上の段からの番号の list（_read_value）
        prepared = {
            "apply": apply,
            "expected": path[0] if len(path) == 1 else path,
            "target": persistent,
        }
        if collapsed:
            prepared["expanded"] = collapsed
        return prepared
    return {
        "success": False,
        "error": "unsupported_widget_type",
        "widget": _widget_summary(widget),
    }


def _enabled_cell(view: QAbstractItemView, index: Any) -> Any:
    """行の中で選べるセル。``index`` のセルが有効ならそのまま、無効なら見えている有効なセル。

    番号の列だけを無効にした表でも、行は選べる。1 つも無ければ ``index``。
    """
    cell = _visible_cell(view, index) or index
    if cell.flags() & Qt.ItemFlag.ItemIsEnabled:
        return index
    if not isinstance(view, (QTableView, QTreeView)):
        return index
    header = _column_header(view)
    for visual in range(header.count()):
        column = header.logicalIndex(visual)
        if not _column_shown(view, header, column):
            continue
        other: Any = view.model().index(index.row(), column, index.parent())
        if other.flags() & Qt.ItemFlag.ItemIsEnabled:
            return other
    return index


def _disabled_row(view: QAbstractItemView, index: Any) -> dict | None:
    """行のセル（画面で押すセル）が無効なら ``cell_disabled``。選んでも Qt が選ばない。"""
    cell = _visible_cell(view, index) or index
    if cell.flags() & Qt.ItemFlag.ItemIsEnabled:
        return None
    return {
        "success": False,
        "error": "cell_disabled",
        "cell": _cell_summary(view, cell),
        "widget": _widget_summary(view),
    }


def _prepare_fill(widget: Any, value: Any, *, commit: bool) -> dict:
    """``fill`` の人の道（ADR-0007 D3・D4）。``{"apply", "expected"}`` か失敗の dict。

    打つ文字と、読み直して比べる値を部品ごとに決める（:func:`_typing_plan`）。``apply`` は
    :func:`acting_as_a_person` の中で、人と同じく欄を押し、全体を選んで打ち、``commit`` なら
    欄を離れる。``commit=False`` では欄の文字を読み直す（``keyboardTracking`` が off の
    スピンボックスは、確定まで ``value()`` が変わらない）。
    """
    plan = _typing_plan(widget, value)
    if "error" in plan:
        return plan
    field, text = plan["field"], plan["text"]

    def apply() -> dict:
        with acting_as_a_person(widget, restore=commit) as info:
            reveal(widget)
            focus_like_a_click(plan["focus"])
            if "detour" in plan and field.text() == text and _read_value(widget) is None:
                # 空の値の欄は、押すと今の日時が出るだけで空のまま。同じ文字を打っても何も
                # 変わらず空に戻るので、人が 1 文字ずつ打つときと同じく、別の値を一度通す
                _type_over(field, plan["detour"])
            _type_over(field, text)
            refused = _leave(widget, field) if commit else None
        keys = _window_keys(info)
        return {**refused, **keys} if refused is not None else keys

    prepared: dict[str, Any] = {"apply": apply, "expected": plan["expected"]}
    if "same" in plan:
        prepared["same"] = plan["same"]
    if not commit:
        prepared["read"] = lambda: _field_text(field)
        prepared["expected"] = text
        prepared.pop("same", None)
    return prepared


def _typing_plan(widget: Any, value: Any) -> dict:
    """``fill`` で打つ先（``field``）・押す先（``focus``）・打つ文字・読み直しで比べる値。

    合わない値は ``invalid_value``、人の道が無ければ ``no_user_path``。
    """
    if _is_file_widget(widget):
        if not isinstance(value, str):
            return _invalid(widget, value, "a single path (str)")
        if _uses_link(widget):
            return _no_user_path(
                widget, "the QgsFileWidget shows a link (setUseLink); its text field is hidden"
            )
        prepared = _prepare_file_path(widget, value)
        field = widget.lineEdit()
        return {"field": field, "focus": field, "text": value, **_kept(prepared)}
    if isinstance(widget, (QLineEdit, QPlainTextEdit, QTextEdit)):
        text = str(value)
        return {"field": widget, "focus": widget, "text": text, "expected": text}
    if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
        integer = isinstance(widget, QSpinBox)
        number = _as_number(value, integer=integer)
        if number is None:
            return _invalid(widget, value, "int" if integer else "float")
        # 前置き・後置き・specialValueText・locale の桁区切りも、部品自身が書く文字で打つ
        text = widget.textFromValue(number)
        return {
            "field": _inner_line_edit(widget),
            "focus": widget,
            "text": text,
            "expected": number,
        }
    if isinstance(widget, QDateTimeEdit):
        return _date_time_plan(widget, value)
    return {"success": False, "error": "unsupported_widget_type", "widget": _widget_summary(widget)}


def _date_time_plan(widget: Any, value: Any) -> dict:
    """日付・時刻は、部品の locale と表示の書式で打つ。

    打つ文字を同じ locale・書式で読み戻して、頼んだ値に戻らなければ（2 桁の年、日の欄の
    無い書式、秒の欄の無い時刻など）人には打てないので ``no_user_path``。
    """
    moment, form = _date_time_value(widget, value)
    if moment is None:
        return _invalid(widget, value, form)
    locale, display = widget.locale(), widget.displayFormat()
    text = locale.toString(moment, display)
    kind = _date_time_kind(widget)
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
        # 空の値（NULL）を持てる部品で、一度通す別の値（_prepare_fill）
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


def _typing_field(widget: Any) -> Any:
    """:func:`blur` で補完の一覧と途中の入力を見る欄。"""
    if _is_file_widget(widget):
        return widget.lineEdit()
    if isinstance(widget, QAbstractSpinBox):
        return _inner_line_edit(widget)
    return widget


def _leave(widget: Any, field: Any) -> dict | None:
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
    if focus is not None and _within(focus, widget):
        focus.clearFocus()
    if acceptable:
        return None
    return {
        "success": False,
        "error": "input_not_acceptable",
        "message": (
            "the field holds input its validator or input mask does not accept yet; "
            "leaving it does not commit it"
        ),
        "widget": _widget_summary(widget),
    }


def _acceptable(widget: Any, field: Any) -> bool:
    if isinstance(widget, QAbstractSpinBox):
        return bool(widget.hasAcceptableInput())
    if isinstance(field, QLineEdit):
        return bool(field.hasAcceptableInput())
    return True


def _window_keys(info: dict) -> dict:
    """:func:`acting_as_a_person` の結果を、操作の結果に載せる形にする。"""
    keys: dict[str, Any] = {"activated_window": info["window"]}
    if "restored" in info:
        keys["window_restored"] = info["restored"]
    return keys


def _no_user_path(widget: Any, message: str) -> dict:
    """人の道が無い（ADR-0007 D3）。待っても直らない。前提を入れるなら set_value。"""
    return {
        "success": False,
        "error": "no_user_path",
        "message": message,
        "hint": "a person cannot enter this value here; use set_value to set it as a precondition",
        "widget": _widget_summary(widget),
    }


def _prepare_select(widget: Any, value: Any) -> dict:
    """``select`` の人の道（ADR-0007 D3）。``{"apply", "expected"}`` か失敗の dict。

    選ぶ項目・タブ・行と読み直しは setter の道（:func:`_prepare_widget_value`）と同じに決め、
    ``apply`` だけ人の道にする。人が選べない項目（無効・隠れている）は入れる前に断る。
    """
    if _is_qgis_widget(widget, "QgsCheckableComboBox"):
        return _no_user_path(
            widget,
            "a QgsCheckableComboBox's items are checked in its list; "
            "there is no person's path for it yet",
        )
    prepared = _prepare_widget_value(widget, value)
    if "error" in prepared:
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
    return bool(selection.isSelected(_visible_cell(view, row) or row))


def _by_hand(widget: Any, steps: Callable[[], dict | None]) -> Callable[[], dict]:
    """人の道の ``apply``：窓をアクティブにして ``steps`` を走らせ、あとで戻す（D8）。

    ``steps`` は道の途中で合わなかったとき失敗の dict を返す。
    """

    def apply() -> dict:
        with acting_as_a_person(widget, restore=True) as info:
            reveal(widget)
            failed = steps()
        keys = _window_keys(info)
        return {**failed, **keys} if failed is not None else keys

    return apply


def _combo_by_hand(widget: QComboBox, idx: int) -> Callable[[], dict] | dict:
    """コンボ：一覧を開き、今の項目を狙いの項目にして、一覧に Return（D3）。

    開くアニメーション（``UI_AnimateCombo``）があると、Windows 系のスタイルでは約 150ms
    後に一覧が現れて開いたまま残るので、``showPopup()`` の間だけ止めて、すぐ戻す。
    無効な項目は一覧の今の項目にならず、Return で前の項目が選ばれてしまうので、入れる前の
    確かめ（:func:`_prepare_widget_value`）で断っている。
    """
    model, root = widget.model(), widget.rootModelIndex()
    if _list_row_hidden(widget.view(), idx, root):
        return _item_refused(widget, "item_hidden", f"item {idx} of the combo box is hidden")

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


def _list_row_hidden(view: Any, row: int, root: Any) -> bool:
    """コンボの一覧の行が隠れているか（一覧の view の種類で引数が違う）。"""
    if isinstance(view, QTreeView):
        return bool(view.isRowHidden(row, root))
    if isinstance(view, (QListView, QTableView)):
        return bool(view.isRowHidden(row))
    return False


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
        _send_mouse(bar, pos, "left")
        return None

    return _by_hand(widget, steps)


def _tab_unreachable(widget: QTabWidget, idx: int) -> dict | None:
    """タブバーが隠れている・タブが隠れている・スクロールで見えていない、は人には押せない。"""
    bar = widget.tabBar()
    if not bar.isVisible():
        return _item_refused(widget, "item_hidden", "the tab bar is hidden")
    is_visible = getattr(widget, "isTabVisible", None)  # Qt 5.15 から
    if is_visible is not None and not is_visible(idx):
        return _item_refused(widget, "item_hidden", f"tab {idx} is hidden")
    if bar.tabRect(idx).intersected(bar.rect()).isEmpty():
        return _item_refused(widget, "item_hidden", f"tab {idx} is scrolled out of the tab bar")
    return None


def _row_by_hand(widget: QAbstractItemView, target: Any) -> Callable[[], dict] | dict:
    """行：行のセルにマウス（``click(cell=)`` と同じ道、D3）。押したあと選ばれたかも確かめる。

    押すのは、文字で当てた列のセル。既定の設定の表（``SelectItems``）では押したセルだけが
    選ばれるので、確かめる :func:`_row_selected` と同じセルを押す。

    複数選択（``MultiSelection``）では選ばれている行を押すと外れるので、もう選ばれて
    いれば押さない（D2.8）。
    """
    current = widget.model().index(target.row(), target.column(), target.parent())
    path = _row_path(widget, current)
    where = {"path": path} if len(path) > 1 else {"row": path[0]}
    press = _mouse_press(widget, "left", {**where, "column": current.column()}, {}, through=False)
    if isinstance(press, dict):
        return press

    def steps() -> dict | None:
        if not target.isValid():
            return _missed(widget, "row_gone", "the row was removed before it was selected")
        multi = widget.selectionMode() == QAbstractItemView.SelectionMode.MultiSelection
        if multi and _row_selected(widget, target):
            return None
        pressed = press()
        if pressed.get("success") is False:
            return pressed
        if widget.selectionModel() is not None and not _row_selected(widget, target):
            return {
                "success": False,
                "error": "value_not_applied",
                "message": "the row became current but is not selected",
                "hint": "the app may have changed the selection when the row was clicked",
                "widget": _widget_summary(widget),
            }
        return None

    return _by_hand(widget, steps)


def _prepare_toggle(widget: Any, value: Any) -> dict:
    """チェックボックス・ラジオ：``checkState()`` が望む状態になるまで ``click()``（D3）。

    チェックの付く枠（``QGroupBox``）は ``click()`` を持たないので、印の位置を押す。
    三状態なら最大 2 回。すでに望む状態なら何もしない（D2.8）。ならなければ読み直しで
    ``value_not_applied``（グループの中で排他のラジオは外せない）。三状態のチェックは
    「一部チェック」を ``"partial"`` と読む（``isChecked()`` は一部でも True）。
    """
    prepared = _prepare_widget_value(widget, value)
    if "error" in prepared:
        return prepared
    wanted = prepared["expected"]
    tristate = isinstance(widget, QCheckBox) and widget.isTristate()

    def state() -> Any:
        if tristate and widget.checkState() == Qt.CheckState.PartiallyChecked:
            return "partial"
        return widget.isChecked()

    def steps() -> dict | None:
        if _is_checkable_group(widget):
            pressed = _press_group_check(widget)
            return pressed if pressed.get("success") is False else None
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


def _row_check_by_hand(widget: QAbstractItemView, prepared: dict) -> Callable[[], dict]:
    """行のチェック：チェックの印の位置にマウス（D3）。

    delegate が人のクリックと同じ道でモデルの ``setData`` を呼び、``clicked`` も出る。
    すでに望む状態なら何もしない（D2.8）。状態が変わらなければ読み直しで
    ``value_not_applied``。
    """
    target, read, wanted = prepared["target"], prepared["read"], prepared["expected"]
    viewport = widget.viewport()

    def steps() -> dict | None:
        if not target.isValid():
            return _missed(widget, "row_gone", "the row was removed before it was checked")
        index = widget.model().index(target.row(), target.column(), target.parent())
        _expand_ancestors(widget, index)  # 人と同じく、畳まれた段を開いてから押す
        widget.scrollTo(index)
        tristate = bool(index.flags() & Qt.ItemFlag.ItemIsUserTristate)
        for sent in range(2 if tristate else 1):
            index = widget.model().index(target.row(), target.column(), target.parent())
            pos = _check_indicator_center(widget, index)
            if not viewport.rect().contains(pos):
                return _missed(widget, "click_missed", "the check box is not on the screen")
            reveal(viewport, pos)
            covered = covered_point(viewport, pos)
            if covered is not None:
                # 1 度押したあとで覆われた。Locator が試し直して押し重ねないように数を付ける
                return {**covered, "clicks_sent": sent} if sent else covered
            focus_like_a_click(viewport)
            _send_mouse(viewport, pos, "left")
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


def _item_refused(widget: Any, error: str, message: str) -> dict:
    """人には選べない項目・タブ（無効・隠れている）。待てば直る（D2.5）。"""
    return {"success": False, "error": error, "message": message, "widget": _widget_summary(widget)}


def _user_path_failed(widget: Any, message: str) -> dict:
    """人の道のあとの状態が合わない（下位クラスの作りの違いなど、D3）。setter には切り替えない。"""
    return {
        "success": False,
        "error": "user_path_failed",
        "message": message,
        "hint": "the widget does not behave like its Qt base class on a person's path",
        "widget": _widget_summary(widget),
    }


def _prepare_cell_check(widget: Any, cell: Any, value: Any) -> dict:
    """表・ツリー・リストの行のチェックを付け外す前の確認（``cell`` 付きの値の設定）。

    人がそのチェックを押せるときだけ入れる：項目が有効（``ItemIsEnabled``）で、人が
    チェックできる（``ItemIsUserCheckable`` で、チェックの欄が出ている）、列が見えて
    いる。行の指定・隠した行・開けないツリーの扱いは ``click`` の ``cell`` と同じ。
    ``apply`` はモデルの ``setData``（``set_value`` の道。delegate がクリックで呼ぶのと
    同じなので ``itemChanged`` / ``dataChanged`` は出るが、``clicked`` は出ない）。
    ``check`` / ``uncheck`` は :func:`_row_check_by_hand` で印の位置へのマウスに替える。
    """
    if not isinstance(widget, QAbstractItemView) or widget.model() is None:
        return {"success": False, "error": "cell_needs_a_view", "widget": _widget_summary(widget)}
    checked = _as_bool(value)
    if checked is None:
        return _invalid(widget, value, "true / false")
    index, error = _resolve_row(widget, cell)
    if error is not None:
        return error
    summary = _cell_summary(widget, index)
    if isinstance(widget, (QTableView, QTreeView)) and not _column_shown(
        widget, _column_header(widget), index.column()
    ):
        return {
            "success": False,
            "error": "column_hidden",
            "cell": summary,
            "widget": _widget_summary(widget),
        }
    flags = index.flags()
    if not flags & Qt.ItemFlag.ItemIsEnabled:
        return {
            "success": False,
            "error": "cell_disabled",
            "cell": summary,
            "widget": _widget_summary(widget),
        }
    state_now = _check_state(index.data(Qt.ItemDataRole.CheckStateRole))
    # チェックの欄は、CheckStateRole に値のあるセルにだけ描かれる（QTreeWidgetItem は
    # 既定で ItemIsUserCheckable を持つが、欄が無ければ人には押せない）
    if not flags & Qt.ItemFlag.ItemIsUserCheckable or state_now is None:
        error = {
            "success": False,
            "error": "cell_not_checkable",
            "cell": summary,
            "check_state": state_now,
            "widget": _widget_summary(widget),
        }
        if not isinstance(widget, QListView):
            error["hint"] = "point at the column that has the check box with column"
        return error
    collapsed, error = _collapsed_ancestors(widget, index)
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
        _expand_ancestors(widget, target)  # 人と同じく、畳まれた段を開いてから押す
        widget.scrollTo(target)
        if not widget.model().setData(target, number, Qt.ItemDataRole.CheckStateRole):
            raise RuntimeError("the model refused the check state (setData returned False)")

    def read() -> str | None:
        if not persistent.isValid():
            return None
        return _check_state(current().data(Qt.ItemDataRole.CheckStateRole))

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
    moment, form = _date_time_value(widget, value)
    if moment is None:
        return _invalid(widget, value, form)
    setter = {"date": "setDate", "time": "setTime"}.get(_date_time_kind(widget), "setDateTime")
    return {
        "apply": lambda: getattr(_date_time_api(widget), setter)(moment),
        "expected": moment.toString(form),
    }


def _date_time_kind(widget: Any) -> str:
    """日付・時刻の部品が扱う値：``date`` / ``time`` / ``datetime``。

    ``QDateEdit`` / ``QTimeEdit`` は ``QDateTimeEdit`` の下位クラスなので先に見る。QGIS の
    ``QgsDateEdit`` / ``QgsTimeEdit`` は ``QgsDateTimeEdit`` の下位クラスで、``QDateEdit`` /
    ``QTimeEdit`` ではないので、Qt の型の名前で見る。
    """
    if isinstance(widget, QDateEdit) or widget.inherits("QgsDateEdit"):
        return "date"
    if isinstance(widget, QTimeEdit) or widget.inherits("QgsTimeEdit"):
        return "time"
    return "datetime"


def _date_time_api(widget: Any) -> Any:
    """値を読み書きするときだけ使う、本来の型の ``widget``。

    ``QgsDateTimeEdit`` の空の値（NULL）は、同じ名前の関数を作り直した下位クラスでだけ
    扱える（virtual ではない）。C++ が作った部品を Python が ``QDateTimeEdit`` として包んで
    いると基底の関数が呼ばれるので、型を直す。直した wrapper は元と別のオブジェクトなので、
    取っておかずにその場で使う。
    """
    for name in ("QgsDateEdit", "QgsTimeEdit", "QgsDateTimeEdit"):
        if widget.inherits(name):
            if _is_qgis_widget(widget, name) or _qgis_gui_classes.get(name) is None:
                return widget
            try:
                from qgis.PyQt import sip  # pyright: ignore[reportAttributeAccessIssue]

                return sip.cast(widget, _qgis_gui_classes[name])
            except Exception:  # noqa: BLE001 - 直せなければ基底の関数で読み書きする
                logger.debug("Could not cast to %s", name, exc_info=True)
                return widget
    return widget


def _date_time_value(widget: Any, value: Any) -> tuple[Any, str]:
    """``value`` を部品の種類の値（``QDate`` / ``QTime`` / ``QDateTime``）にする。

    ``(値, 形)`` を返す。形が違えば値は None。
    """
    from qgis.PyQt.QtCore import QDate, QDateTime, QTime

    kind, form = {
        "date": (QDate, _DATE_FORMAT),
        "time": (QTime, _TIME_FORMAT),
        "datetime": (QDateTime, _DATETIME_FORMAT),
    }[_date_time_kind(widget)]
    moment = kind.fromString(str(value), form)
    return (moment if moment.isValid() else None), form


_qgis_gui_classes: dict[str, Any] = {}  # 名前 → クラス（無ければ None）


def _is_qgis_widget(widget: Any, name: str) -> bool:
    """``qgis.gui`` の ``name`` の部品か。

    ``qgis.gui`` は QGIS の中でしか無いので、ここで初めて import する（Qt だけの
    環境では常に False）。
    """
    if name not in _qgis_gui_classes:
        try:
            import qgis.gui

            _qgis_gui_classes[name] = getattr(qgis.gui, name, None)
        except ImportError:
            _qgis_gui_classes[name] = None
    cls = _qgis_gui_classes[name]
    return cls is not None and isinstance(widget, cls)


def _is_file_widget(widget: Any) -> bool:
    """QGIS のファイル・フォルダ選択の部品 ``QgsFileWidget`` か（#25）。"""
    return _is_qgis_widget(widget, "QgsFileWidget")


# QgsFileWidget.StorageMode の番号 → 名前（enum の .name が PyQt5 では無いことがある）
_STORAGE_MODES = {0: "GetFile", 1: "GetDirectory", 2: "GetMultipleFiles", 3: "SaveFile"}


def _file_widget_read_only(widget: Any) -> bool:
    """``QgsFileWidget`` が読み取り専用か。

    ``isReadOnly()`` を持たないので ``_widget_is_writable`` の一般の判定では見えない。
    ``setReadOnly()`` は（3.34 では）中の入力欄とボタンを無効にするだけで、部品自身は
    有効なまま。そこで中の入力欄（``lineEdit()`` は公開 API）が無効か読み取り専用かで
    見る。``readOnly()`` の getter がある版ならそれを使う。
    """
    try:
        getter = getattr(widget, "readOnly", None)
        if callable(getter):
            return bool(getter())
        line = widget.lineEdit()
        return not line.isEnabled() or bool(line.isReadOnly())
    except Exception:  # noqa: BLE001 - 判定できなければ入れてみる
        return False


def _storage_mode(widget: Any) -> str:
    try:
        raw = widget.storageMode()  # PyQt6 の enum は int() にできないことがある
        mode = int(getattr(raw, "value", raw))
    except Exception:  # noqa: BLE001 - 補助情報なので落とさない
        return "?"
    return _STORAGE_MODES.get(mode, str(mode))


def _prepare_file_path(widget: Any, value: Any) -> dict:
    """``QgsFileWidget`` にパスを入れる（#25）。

    ``setFilePath()`` で入れ、読み直しは ``filePath()``。どちらも QGIS の公開 API
    なので、中の入力欄の作りには依存しない。まだ無いパスも入れる（保存先や出力先の
    フォルダはこれから作る場所を指す）。複数ファイル（``GetMultipleFiles``）の
    list は受けない：まずは 1 つのパスだけ。
    """
    if not isinstance(value, str):
        return _invalid(widget, value, "a single path (str)")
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


def _read_value(widget: Any) -> Any:
    """今の値を読む（``prior_value`` / ``value_after``）。対象外の widget は None。

    日付・時刻は、``set_value`` などに渡す形と同じ文字で返す。QGIS の部品の空の値
    （NULL）は None。
    """
    if _is_file_widget(widget):
        return widget.filePath()
    if isinstance(widget, QLineEdit):
        return widget.text()
    if isinstance(widget, (QPlainTextEdit, QTextEdit)):
        return widget.toPlainText()
    if isinstance(widget, QComboBox):
        return widget.currentText()
    if isinstance(widget, (QCheckBox, QRadioButton)) or _is_checkable_group(widget):
        return widget.isChecked()
    if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
        return widget.value()
    if isinstance(widget, QDateTimeEdit):
        api, kind = _date_time_api(widget), _date_time_kind(widget)
        if kind == "date":
            moment, form = api.date(), _DATE_FORMAT
        elif kind == "time":
            moment, form = api.time(), _TIME_FORMAT
        else:
            moment, form = api.dateTime(), _DATETIME_FORMAT
        return moment.toString(form) if moment.isValid() else None
    if isinstance(widget, QTabWidget):
        return widget.currentIndex()
    if isinstance(widget, QListWidget):
        return widget.currentRow()
    if isinstance(widget, QTreeView):
        current = widget.currentIndex()
        path = _row_path(widget, current) if current.isValid() else []
        # 一番上の段の行は番号（今まで通り）、子の行は上の段からの番号の list（#30）
        return path if len(path) > 1 else current.row()
    if isinstance(widget, (QListView, QTableView)):
        return widget.currentIndex().row()
    return None


def _is_index(value: Any) -> bool:
    """番号として扱う値か（``True`` / ``False`` は番号にしない）。"""
    return isinstance(value, int) and not isinstance(value, bool)


def _as_bool(value: Any) -> bool | None:
    """チェックの値。真偽値か ``"true"`` / ``"false"``（大文字小文字は問わない）だけ。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _BOOL_STRINGS.get(value.strip().lower())
    return None


def _as_number(value: Any, *, integer: bool) -> Any:
    """数の欄の値（``int`` か ``float``、だめなら None）。

    数か数の文字だけ受ける（真偽値は受けない）。
    整数の欄に整数でない数を渡すと、``int()`` で黙って切り捨てて、読み直しても
    一致してしまうので断る。
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if not isinstance(value, (int, float)):
        return None
    if integer:
        if isinstance(value, float) and not value.is_integer():
            return None
        return int(value)
    return float(value)


def _out_of_range(widget: Any, value: int, count: int) -> dict:
    return {
        "success": False,
        "error": "index_out_of_range",
        "value": value,
        "count": count,
        "widget": _widget_summary(widget),
    }


def _not_found(error: str, widget: Any, value: Any, available: list[str]) -> dict:
    return {
        "success": False,
        "error": error,
        "value": value,
        "available": available,
        "widget": _widget_summary(widget),
    }


def _only_item(
    widget: Any, value: Any, texts: list[str], not_found: str
) -> tuple[int, dict | None]:
    """コンボの項目・タブのうち、文字が ``value`` の 1 つの番号（完全一致）。

    無ければ ``not_found``、2 つ以上なら番号付きの候補を付けた ``item_ambiguous``
    （黙って 1 つ目を選ばない）。失敗のときの番号は -1。
    """
    hits = [i for i, text in enumerate(texts) if text == str(value)]
    if len(hits) == 1:
        return hits[0], None
    if not hits:
        return -1, _not_found(not_found, widget, value, texts)
    return -1, {
        "success": False,
        "error": "item_ambiguous",
        "value": value,
        "candidates": [{"index": i, "text": texts[i]} for i in hits],
        "hint": "use the item number",
        "widget": _widget_summary(widget),
    }


def _invalid(widget: Any, value: Any, expected_form: str) -> dict:
    return {
        "success": False,
        "error": "invalid_value",
        "value": value,
        "expected_form": expected_form,
        "widget": _widget_summary(widget),
    }


def _menu_showing(action: Any) -> QMenu | None:
    """``action`` を項目に持つ、いま開いているポップアップのメニュー（無ければ None）。"""
    popup = real(QApplication.activePopupWidget())
    if isinstance(popup, QMenu) and any(a is action for a in popup.actions()):
        return popup
    return None


def activate_menu_action(menu: QMenu, action: QAction) -> None:
    """開いているメニューで ``action`` を選ぶ（人が選んだのと同じ形で、#22）。

    ``action.trigger()`` では、メニューを ``exec()`` で出した側に、選ばれた項目が
    返らない。項目をメニューの今の項目にして Return を送ると、``exec()`` がその
    項目を返し、``triggered`` も出る。下位メニューを持つ項目なら、それが開く。
    """
    menu.setActiveAction(action)
    QApplication.sendEvent(
        menu, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
    )


def _menu_items(menu: QMenu) -> list[dict]:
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
        node: dict[str, Any] = {
            "class": "QAction",
            "object_name": action.objectName(),
            "text": action.text(),
            "enabled": action.isEnabled(),
            # 文言を `&` や `(&N)` 抜きでも当てる印（実ツリー側と同じ比べ方）
            "menu_item": True,
        }
        if action.isCheckable():
            node["checkable"] = True
            node["checked"] = action.isChecked()
        if action.menu() is not None:
            node["submenu"] = True
        items.append(node)
    return items


def check_actionability(selector: dict, iface: Any = None, *, operation: str | None = None) -> dict:
    """Evaluate all actionability checks for a selector in a single round-trip.

    ADR-0002 §8.3 / §11.2 で要求される auto-wait 用の判定をまとめる。Client が
    各項目を個別 RTT で poll するのを避け、Worker 側で 1 コマンドに集約する。

    Args:
        selector: See ``_find_widget``.
        iface: Unused; kept for handler signature consistency.
        operation: ``actionable`` をどの操作の条件で決めるか（``"click"`` / ``"fill"`` /
            ``"set_value"`` など。``_REQUIREMENTS``）。省くと ``"click"``。操作の直前の
            Worker の確かめと同じ条件なので、Locator は操作ごとにこれで待つ。

    Returns:
        Dictionary:
            - exists: 候補が見つかったか。
            - visible: ``widget.isVisible()``（exists=False のときは False）。
            - enabled: ``widget.isEnabled()``（同上）。
            - not_covered: 上にモーダルが被っていないか
              （active_modal が無いか、見つかった widget が active_modal の
              子孫であれば True）。
            - editable: ``widget.isReadOnly()`` が False（または `isReadOnly`
              を持たない widget）。`fill()` / `select()` 系操作の前に確認する用途。
              `click()` 系は editable を要求しないので `actionable` には含めない。
            - actionable: ``operation`` の条件をすべて満たせば True。``"click"`` は
              ``visible`` / ``enabled`` / ``not_covered``、値の操作は ``editable`` も要る。
              ``"set_value"`` は ``visible`` / ``not_covered`` を要らない（ADR-0007 D5）。
            - widget: 見つかった widget の summary（exists=True のとき）。
            - diagnostics: ``_find_widget`` の diagnostics dict。既定の ``scope`` で
              探した窓に見えている widget が無かったときは、ほかの見えている窓で当たった数
              ``matches_elsewhere`` も入る（「消えた」と「別の窓が前に出ただけ」を分ける
              ため。:func:`_elsewhere`）。1 つ以上なら、その窓 ``elsewhere`` と理由の
              ``hint`` も。``operation`` 付き（操作の前の待ち）では、窓が無いときだけ。

        selector の書き間違いなら、さらに ``success: False`` と
        ``error: "invalid_selector"``、``message`` が付く。
    """
    del iface  # unused
    requirements = _REQUIREMENTS.get(operation or "click")
    if requirements is None:
        return {
            "success": False,
            "error": "invalid_argument",
            "message": f"operation must be one of {sorted(_REQUIREMENTS)}, not {operation!r}",
        }
    widget, diagnostics = _find_widget(selector)

    if widget is None:
        missing: dict[str, Any] = {
            "exists": False,
            "visible": False,
            "enabled": False,
            "not_covered": False,
            "editable": False,
            "actionable": False,
            "geometry": None,
            "widget": None,
            "diagnostics": diagnostics,
        }
        if diagnostics.get("reason") == "invalid_selector":
            return {
                "success": False,
                "error": "invalid_selector",
                "message": diagnostics["message"],
                **missing,
            }
        missing["diagnostics"] = {
            **diagnostics,
            **_elsewhere(selector, diagnostics, polling=operation is not None),
        }
        return missing

    # 操作の直前の Worker の確かめ（_blocked）と同じ判断にする（ADR-0007 D2.4）
    state = _actionability(widget)
    actionable = all(state[name] for name in requirements)
    if not state["visible"] and operation is None and _searches_front_window(selector):
        diagnostics = {**diagnostics, **_shown_elsewhere(selector)}

    # ADR-0002 §8.3 stable check 用に widget の global geometry を返す。
    # アニメ中のフェードイン / スライド等を Client 側で 2 回比較で吸収する。
    # QAction には geometry が無いので None を入れる。
    geometry = None
    try:
        if hasattr(widget, "geometry"):
            rect = widget.geometry()
            # widget.geometry() は parent 座標系。stable 判定にはサイズ変化と
            # 親に対する移動を観測すれば十分（global 座標までは要らない）。
            geometry = {
                "x": int(rect.x()),
                "y": int(rect.y()),
                "width": int(rect.width()),
                "height": int(rect.height()),
            }
    except Exception:  # noqa: BLE001 - Qt 側の予期せぬ失敗で stable 判定を止めない
        geometry = None

    return {
        "exists": True,
        **state,
        "actionable": actionable,
        "geometry": geometry,
        "widget": _widget_summary(widget),
        "diagnostics": diagnostics,
    }


def _outermost(selector: dict) -> dict:
    """探す窓を決める selector（``Locator.locator()`` で重ねたときは一番外側）。"""
    chain = selector.get("_scope_chain") or []
    return chain[0] if chain else selector


def _searches_front_window(selector: dict) -> bool:
    """既定の ``scope``（前に出ているモーダルかアクティブな窓）で探すか。

    ``scope`` か ``root_object_name`` を書いたら、その範囲だけを見る。
    """
    outermost = _outermost(selector)
    return "scope" not in outermost and "root_object_name" not in outermost


def _elsewhere(selector: dict, diagnostics: dict, *, polling: bool) -> dict:
    """見つからなかったとき、ほかの見えている窓に当たるものが残っているか。

    既定の ``scope`` は前に出ている窓だけを探すので、別の窓が前に出ただけでも見つからなく
    なる。それを「消えた」「0 個」と言わないための数。前に出ている窓が無いとき（モーダルが
    閉じて QGIS が後ろにある、など）は、``scope="modal"`` / ``"active_window"`` と書いて
    あっても探す場所が無いので、同じく数える。

    見ない（空の dict）：範囲を書いたとき、曖昧・書き間違い、操作の前の待ち
    （``polling``。「見つからない」で待ち続けるだけなので、毎回全部の窓は見ない）。
    """
    place = diagnostics
    while place.get("reason") == "chain_step_not_found":
        place = place["step_diagnostics"]
    reason = place.get("reason")
    if reason == "no_root_widget":
        wanted = "root_object_name" not in _outermost(selector) and place.get("scope") != "any"
    else:
        wanted = reason == "no_match" and not polling and _searches_front_window(selector)
    return _shown_elsewhere(selector) if wanted else {}


def _shown_elsewhere(selector: dict) -> dict:
    """前に出ている窓の外で、``selector`` に当たる見えている widget の数と、その窓。

    数え方は ``count`` と同じ（``index`` は見ない）。``QAction`` は、メニューバー・開いた
    メニュー・ツールバーに出ているものだけ（閉じたメニューの項目は、人には見えない）。
    """
    counted = count_selector(selector)
    front = _front_window()
    # 数え終わるまで持っておく。手放すと wrapper が消え、同じ部品が別の id で戻る
    counted_before = _matches_within(front, counted) if front is not None else []
    seen = {id(w) for w in counted_before}
    total = 0
    windows: list[dict] = []
    for top in map(real, QApplication.topLevelWidgets()):
        if top is front or not top.isVisible():
            continue
        found = [
            match
            for match in _matches_within(top, counted)
            if id(match) not in seen
            and (_action_hosts(match) if isinstance(match, QAction) else match.isVisible())
        ]
        if not found:
            continue
        counted_before += found
        seen.update(id(match) for match in found)
        total += len(found)
        windows.append({**_widget_summary(top), "title": top.windowTitle()})
    result: dict[str, Any] = {"matches_elsewhere": total}
    if total:
        result["elsewhere"] = windows[:10]
        result["hint"] = (
            "only the front window is searched by default, and another visible window still has "
            "a match; to check one window only, add scope or root_object_name"
        )
    return result


def _matches_within(root: QWidget, selector: dict) -> list[Any]:
    """``root`` の中で ``selector`` に当たるもの。途中の段が 1 つに決まらなければ無し。"""
    parent = root
    for step in selector.get("_scope_chain") or []:
        parent, _ = _find_widget_within(parent, step)
        if parent is None:
            return []
    return _collect_candidates([parent], selector)


def _front_window() -> QWidget | None:
    """既定の ``scope`` で探す窓：前に出ているモーダル、無ければアクティブな窓。"""
    modal = real(QApplication.activeModalWidget())
    return modal if modal is not None else real(QApplication.activeWindow())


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
    if _is_file_widget(widget):
        return not _file_widget_read_only(widget)
    return True


def _list_modal_stack() -> list[QWidget]:
    """ADR-0002 §8.4: 現在の modal stack を「外側 → 内側」で best-effort 並べる。

    Qt API では modal の open 順を直接取れないので、parent chain depth で推定する
    （深いほど後から開かれた = より「内側」）。同じ depth なら順序は不定。
    結果の最後の要素が最前面（``activeModalWidget()`` と同じ）になる想定。

    使い道は ``scope="modal_stack[N]"``。N=0 で外側、N=-1 で最前面。
    入れ子 modal（QFileDialog の中で警告ダイアログが出る等）の外側に届きたい
    ケースを救う。
    """
    app = QApplication.instance()
    if app is None:
        return []
    modals: list[QWidget] = []
    for w in map(real, QApplication.topLevelWidgets()):
        try:
            if w.isVisible() and hasattr(w, "isModal") and w.isModal():
                modals.append(w)
        except Exception:  # noqa: BLE001 - visibility / modality check は防御的
            logger.debug("Skipping a window whose modality cannot be read", exc_info=True)

    def _depth(widget: QWidget) -> int:
        d = 0
        try:
            p = widget.parent()
            while p is not None:
                d += 1
                p = p.parent()
        except Exception:  # noqa: BLE001
            return d
        return d

    return sorted(modals, key=_depth)


def _is_not_covered_by_modal(widget: Any) -> bool:
    """active modal が存在する場合、widget がその子孫であれば「覆われていない」。

    QAction は QWidget ツリーに乗らないので、ホストする QMenu/QToolBar の
    上位を辿る。`_find_widget` はそれらを root として返さないため、保守的に
    「QAction は modal 配下にない限り常に not_covered=True」を返す（誤検知より
    検出漏れを優先；操作実行時に Qt が disabled として弾く想定）。
    """
    app = QApplication.instance()
    if app is None:
        return True
    modal = real(QApplication.activeModalWidget())
    if modal is None:
        return True

    # QAction の場合は parent() を辿って QWidget を探す。
    if isinstance(widget, QAction):
        host = widget.parent()
        if not isinstance(host, QWidget):
            return True
        widget_for_check: QWidget = host
    elif isinstance(widget, QWidget):
        widget_for_check = widget
    else:
        return True

    if widget_for_check is modal:
        return True
    window = widget_for_check.window()
    if window.isVisible() and window.windowType() == Qt.WindowType.Popup:
        # 開いているポップアップ（メニュー・コンボの一覧）は、モーダルの上でも人が押せる。
        # 親の無いメニューは、モーダルの子孫にならない
        return True
    parent = widget_for_check.parentWidget()
    while parent is not None:
        if parent is modal:
            return True
        parent = parent.parentWidget()
    return False


def _build_buddy_label_map(roots: list[QWidget]) -> dict[int, tuple[QWidget, str]]:
    """Walk roots and build ``{id(widget): (widget, label_text)}`` for ``QLabel.buddy()``.

    ``QLabel`` の ``buddy()`` は「このラベルがどの widget を指しているか」を返す
    Qt 標準の関連付け。`_find_widget` の ``label`` selector で使う:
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


def _buddy_label(buddy_map: dict[int, tuple[QWidget, str]], widget: Any) -> str | None:
    """``widget`` に対応するラベルの文字（無ければ None）。"""
    entry = buddy_map.get(id(widget))
    return entry[1] if entry is not None else None


def _find_widget(selector: dict) -> tuple[Any, dict]:
    """Resolve a widget by selector.

    Selector keys (all optional; combined with AND semantics):
        object_name: Qt ``objectName()``.
        object_name_re: Regular expression searched in ``objectName()`` (#39).
        text: Button text / label text / action text.
        class: Python class name (e.g. "QPushButton").
        title: Window title (for dialog selection).
        label: Match widgets associated with a ``QLabel`` whose ``text()`` equals
               this value via ``QLabel.buddy()`` (Playwright ``getByLabel`` 相当).
               ラベル文字列で対応 input を引きたい用途で objectName 未付与の
               widget を救う。
        placeholder: Match widgets whose ``placeholderText()`` equals this value
               (Playwright ``getByPlaceholder`` 相当). LineEdit / TextEdit 等で有効。
        window: ``True`` matches only windows (``isWindow()``), ``False`` only
               widgets inside a window (#38).
        class_inherits: Match objects whose Qt class is this class or inherits
               it (``QObject.inherits()``). Unlike ``class``, it sees the C++
               type of a widget that sip wraps as a base class (a
               ``QgsAttributeDialog`` that Python sees as a ``QDialog``, #38).
               ``window`` and ``class_inherits`` are not in snapshots, so the
               snapshot-based lookups refuse them.
        index: 0-based index among matches. **If the selector matches multiple
               widgets and ``index`` is not given, ``selector_ambiguous`` is
               reported (strict mode).** Set ``index`` explicitly to opt out
               of strict mode and pick the N-th match.
        scope: "modal" (default) — search only the active modal;
               "active_window" — search within ``activeWindow()``;
               "popup" — search the open popup (``activePopupWidget()``, e.g. a
               ``QMenu`` shown with ``exec()``). A menu's items are ``QAction``s
               matched by ``text`` (also without ``&`` and a trailing ``(&N)``)
               or ``object_name``; clicking one chooses it in the menu (#22);
               "any" — search all top-level widgets.
        root_object_name: If set, constrain search under the top-level
               widget whose objectName equals this value (e.g. "QgisApp").
               If no top-level widget has that name, a visible widget with that
               objectName inside a window is used as the root (a dock or panel
               in the main window, #20); more than one is ``selector_ambiguous``.
               Note: this walks ``findChildren`` from that root, which follows
               the ``QObject`` parent-child tree across window boundaries, so a
               modeless dialog parented to the root is reachable here. The
               ``snapshot_ui`` path differs — it reports such a dialog as its own
               root rather than nested under ``main_window`` (see ``snapshot_ui``
               "disjoint forest" note).
        _scope_chain: 内部用。`Locator.locator(child)` でネスト時に
               外側 → 内側の selector list を渡す。各要素を順に解決して
               最深 widget を root に leaf selector を適用する
               （Playwright Locator chain 相当、ADR-0002 Roadmap）。

    Strict mode (ADR-0002 Roadmap):
        Multiple matches without an explicit ``index`` returns
        ``(None, {"reason": "selector_ambiguous", ...})``. This catches
        objectName collisions early instead of silently picking the first
        match. To preserve the legacy "first match" behaviour, set
        ``index=0`` explicitly.

    A misspelled selector (an unknown key, a wrong type, an unknown ``scope``, a
    broken regular expression) returns
    ``(None, {"reason": "invalid_selector", "message": ..., ...})``.

    Returns:
        Tuple of (widget or None, diagnostics dict).
    """
    problem = selector_problem(selector)
    if problem is not None:
        return None, {"reason": "invalid_selector", "message": problem, "selector": selector}
    app = QApplication.instance()
    if app is None:
        return None, {"reason": "no_qapplication"}

    # ---- _scope_chain 解決（Locator chain）----
    # 内部は Pure な再帰で済む: 各 step を `_find_widget` で解決し、結果
    # widget を leaf selector の `_explicit_roots` として渡す。chain は連続
    # 適用するので深さ N でも O(N) 回の Worker 内呼び出しで済む。
    chain = selector.get("_scope_chain") or []
    if chain:
        parent_widget, step_diag = _find_widget(chain[0])
        if parent_widget is None:
            return None, _chain_step_not_found(0, chain[0], step_diag)
        for step_index, step in enumerate(chain[1:], start=1):
            step_widget, step_diag = _find_widget_within(parent_widget, step)
            if step_widget is None:
                return None, _chain_step_not_found(step_index, step, step_diag)
            parent_widget = step_widget
        # leaf 部分（chain を除いた残り）を innermost parent 内で解決
        leaf = {k: v for k, v in selector.items() if k != "_scope_chain"}
        return _find_widget_within(parent_widget, leaf)

    scope = selector.get("scope", "modal")
    roots: list[QWidget] = []
    modal_stack_match = MODAL_STACK_RE.match(scope)

    if "root_object_name" in selector:
        name = selector["root_object_name"]
        for top in map(real, QApplication.topLevelWidgets()):
            if top.objectName() == name:
                roots.append(top)
        if not roots:
            # 一番上の窓に無ければ、窓の中の widget（ドック、パネルなど）を根にする（#20）
            inner = _widgets_named(name)
            if len(inner) > 1:
                return None, {
                    "reason": "selector_ambiguous",
                    "root_object_name": name,
                    "match_count": len(inner),
                    "candidates": [_widget_summary(w) for w in inner[:10]],
                    "hint": "root_object_name matches several widgets; use _scope_chain",
                }
            roots.extend(inner)
    elif scope == "modal":
        front = _front_window()
        if front is not None:
            roots.append(front)
    elif modal_stack_match:
        # ADR-0002 §8.4 入れ子 modal: modal_stack[N] で N 番目を取る。
        # N=0 は外側（最初に開いた）、N=-1 は内側（最前面）。``activeModalWidget`` は
        # 最前面 1 個しか返さないので、入れ子 modal の外側に届かないケースを救う。
        idx = int(modal_stack_match.group(1))
        stack = _list_modal_stack()
        if not stack:
            return None, {"reason": "no_modals_in_stack", "scope": scope}
        try:
            roots.append(stack[idx])
        except IndexError:
            return None, {
                "reason": "modal_stack_index_out_of_range",
                "scope": scope,
                "stack_size": len(stack),
            }
    elif scope == "active_window":
        win = real(QApplication.activeWindow())
        if win is not None:
            roots.append(win)
    elif scope == "popup":
        # 開いているポップアップ（QMenu.exec() のメニューなど）。モーダルではないので
        # "modal" では届かない（#22）
        popup = real(QApplication.activePopupWidget())
        if popup is None:
            return None, {"reason": "no_popup", "scope": scope}
        roots.append(popup)
    else:  # "any"（ほかの scope は selector_problem が断っている）
        roots = [w for w in map(real, QApplication.topLevelWidgets()) if w.isVisible()]

    if not roots:
        return None, {"reason": "no_root_widget", "scope": scope}

    candidates = _collect_candidates(roots, selector)
    return _finalize_match(candidates, selector, roots)


def _widgets_named(name: str) -> list[QWidget]:
    """一番上の窓の中から、objectName が ``name`` の見えている widget を集める（重複なし）。

    見えていないものは入れない。閉じたあとまだ消えていない窓の中の widget まで
    拾うと、同じ名前が重なって ``selector_ambiguous`` になるため。
    """
    found: list[QWidget] = []
    seen: set[int] = set()
    for top in map(real, QApplication.topLevelWidgets()):
        for widget in children(top, QWidget, name):
            if not widget.isVisible():
                continue
            if id(widget) not in seen:
                seen.add(id(widget))
                found.append(widget)
    return found


def _chain_step_not_found(step_index: int, step: dict, step_diag: dict) -> dict:
    return {
        "reason": "chain_step_not_found",
        "step_index": step_index,
        "step_selector": step,
        "step_diagnostics": step_diag,
    }


def _find_widget_within(root: QWidget, selector: dict) -> tuple[Any, dict]:
    """指定 root 配下に閉じて selector を解決する（Locator chain 内部用）。

    `_find_widget` の scope/root_object_name 解決を skip し、与えられた root
    （およびその子孫）だけを対象にマッチング + strict mode 解釈を行う。
    chain ステップで「親 widget の中で次の selector を引く」用途。

    `_scope_chain` を持つ selector を渡すと再帰的に解決される。
    """
    # 内部からさらに chain がネストしている場合は再帰的に解決する
    chain = selector.get("_scope_chain") or []
    if chain:
        parent_widget = root
        for step_index, step in enumerate(chain):
            step_widget, step_diag = _find_widget_within(parent_widget, step)
            if step_widget is None:
                return None, _chain_step_not_found(step_index, step, step_diag)
            parent_widget = step_widget
        leaf = {k: v for k, v in selector.items() if k != "_scope_chain"}
        return _find_widget_within(parent_widget, leaf)

    roots = [root]
    candidates = _collect_candidates(roots, selector)
    return _finalize_match(candidates, selector, roots)


def _collect_candidates(roots: list[QWidget], selector: dict) -> list[QWidget | QAction]:
    """selector の match キーで roots 配下の QWidget / QAction を絞り込む。

    `_find_widget` と `_find_widget_within` で共有する純粋なフィルタ。scope /
    `root_object_name` / `index` / strict mode は呼び出し側の責務。

    `label` 指定があれば buddy map を 1 度だけ lazy 構築する（無指定なら
    余計なツリー走査を発生させない）。

    QAction は QWidget ツリーに乗らないので `findChildren(QAction)` で別途
    収集する（class 指定が None / "QAction" のときのみ、かつ名前か文字で指している
    とき：素のフィルタなしで全 QAction を返すのは候補爆発するため）。``attr`` などの
    ほかの条件は、型が QAction と分かる指定（``class`` / ``class_inherits``）と一緒の
    ときだけ。数えるときは ``attr`` が必ず付くので、それだけで集めると関係のない
    メニュー項目まで数に入る。QAction に無い ``title`` / ``label`` / ``placeholder`` が
    あれば集めない。
    """
    object_name = selector.get("object_name")
    text = selector.get("text")
    class_name = selector.get("class")
    title = selector.get("title")
    placeholder = selector.get("placeholder")
    label_text = selector.get("label")
    # 部分一致・正規表現・role・任意の属性は、snapshot と同じ record で判定する
    extended = {k: selector[k] for k in _RECORD_KEYS if k in selector}
    # 窓か・型の系譜は、snapshot に無いのでその場の Qt のオブジェクトで判定する（#38）
    live_only = {k: selector[k] for k in LIVE_ONLY_KEYS if k in selector}

    buddy_map: dict[int, tuple[QWidget, str]] | None = None
    candidates: list[QWidget | QAction] = []
    for root in roots:
        for widget in _walk_widgets(root):
            if class_name is not None and type(widget).__name__ != class_name:
                continue
            if object_name is not None and widget.objectName() != object_name:
                continue
            if text is not None:
                widget_text = _widget_text(widget)
                if widget_text != text:
                    continue
            if title is not None and _title_of(widget) != title:
                continue
            if placeholder is not None:
                read_placeholder = getattr(widget, "placeholderText", None)
                if read_placeholder is None:
                    continue
                try:
                    if read_placeholder() != placeholder:
                        continue
                except Exception:  # noqa: BLE001
                    logger.debug("Skipping a widget with no readable placeholder", exc_info=True)
                    continue
            if label_text is not None:
                if buddy_map is None:
                    buddy_map = _build_buddy_label_map(roots)
                if _buddy_label(buddy_map, widget) != label_text:
                    continue
            if extended and not record_matches_selector(_live_record(widget), extended):
                continue
            if live_only and not record_matches_selector(qt_record(widget), live_only):
                continue
            candidates.append(widget)

        names_an_action = (title is None and label_text is None and placeholder is None) and (
            object_name is not None
            or text is not None
            or any(k in extended for k in ("text_contains", "text_re", "object_name_re"))
            or (bool(extended) and (class_name == "QAction" or "class_inherits" in live_only))
        )
        if class_name in (None, "QAction") and names_an_action:
            is_menu = isinstance(root, QMenu)
            # メニューが根なら、その項目だけ（#22）。項目はメニューの子とは限らない
            # （addAction(既存の action)）うえ、findChildren では下位メニューの項目
            # まで拾い、開いていない項目と重なる
            actions = (
                # 見えていない項目は人には選べない（snapshot の menu_items と同じ）
                [a for a in root.actions() if not a.isSeparator() and a.isVisible()]
                if is_menu
                else children(root, QAction)
            )
            for action in actions:
                if object_name is not None and action.objectName() != object_name:
                    continue
                if text is not None:
                    # メニューの項目は、表示どおりの文言（`&` や `(&N)` 抜き）でも当てる
                    forms = label_forms(action.text()) if is_menu else (action.text(),)
                    if text not in forms:
                        continue
                if class_name is not None and class_name != "QAction":
                    continue
                if extended and not record_matches_selector(_action_record(action), extended):
                    continue
                if live_only and not record_matches_selector(qt_record(action), live_only):
                    continue
                candidates.append(action)

    # 同一 widget が複数 root 経由で重複収集される場合に id() で排除する。
    # 例: scope="any" は全可視 top-level widget を root にするため、parent 付け
    # された top-level dialog が「main window の子孫」としても「独立 root」とし
    # ても walk され、同じ widget が 2 回入る。strict mode がこれを ambiguous と
    # 誤判定して click/fill が selector_ambiguous で失敗するのを防ぐ
    # （snapshot 側 snapshot_ui の root 分離と対になる live tree 側の対策）。
    seen: set[int] = set()
    unique: list[QWidget | QAction] = []
    for cand in candidates:
        cid = id(cand)
        if cid in seen:
            continue
        seen.add(cid)
        unique.append(cand)
    return unique


def _finalize_match(
    candidates: list[QWidget | QAction], selector: dict, roots: list[QWidget]
) -> tuple[Any, dict]:
    """候補リスト → 確定 widget + diagnostics への変換（strict / index 解釈含む）。

    `selector_match.resolve_with_index` に委譲することで snapshot 側
    (`_find_in_snapshot`) と同一 semantics を保証する。``records`` は
    `_widget_summary` 形式（diagnostics の `candidates` に出す前提）。
    """
    if not candidates:
        return None, {
            "reason": "no_match",
            "selector": selector,
            "searched_roots": [_widget_summary(r) for r in roots],
        }

    records = [_widget_summary(c) for c in candidates]
    chosen_record, diagnostics = resolve_with_index(records, selector)
    if chosen_record is None:
        if diagnostics.get("reason") == "selector_ambiguous":
            diagnostics["selector"] = selector
        return None, diagnostics

    # records と candidates は同じ index 並びなので、確定 record の位置を取って
    # 元の widget を返す。`index` 未指定単一マッチも `index=N` 指定も対応できる。
    # 位置は同じオブジェクトかどうかで探す。`records.index()` は中身の等しい最初の
    # 要素を返すので、要約（クラス・object_name）が同じ候補だと、`index=1` でも
    # 1 つ目に戻っていた（#20）
    chosen_index = next(i for i, record in enumerate(records) if record is chosen_record)
    return candidates[chosen_index], diagnostics


def _title_of(widget: Any) -> str | None:
    """人に見えている題名（selector の ``title`` と snapshot の ``title``、#37）。

    - 窓（``isWindow()``）、ドック（``QDockWidget``。ドックしていても題名の帯に出る）、
      ``QMdiSubWindow`` は ``windowTitle()``
    - メニューは ``QMenu.title()``（``windowTitle`` はふつう空。dialog handler の
      predicate と同じ題名）
    - ``QGroupBox`` は枠に出る ``title()``
    - それ以外は None。窓でない部品の ``windowTitle``（Designer の既定の ``"Form"``
      など）は人には見えないので、当てない
    """
    if not isinstance(widget, QWidget):
        return None
    if isinstance(widget, QMenu) and widget.title():
        return widget.title()
    if isinstance(widget, QGroupBox):
        return widget.title() or None
    if widget.isWindow() or isinstance(widget, (QDockWidget, QMdiSubWindow)):
        return widget.windowTitle() or None
    return None


# record で判定する selector のキー（snapshot の解決と同じ判定にする）
_RECORD_KEYS = ("role", "text_contains", "text_re", "attr", "title_contains", "object_name_re")


def _live_record(widget: QWidget) -> dict:
    """snapshot の 1 つの node と同じ形の record（子は含めない）。"""
    return _describe_widget(widget, 0, True)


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


def _action_record(action: Any) -> dict:
    return {
        "class": "QAction",
        "object_name": action.objectName(),
        "text": action.text(),
        "enabled": action.isEnabled(),
        "visible": action.isVisible(),
    }


def _walk_widgets(root: QWidget) -> Iterator[QWidget]:
    yield root
    yield from children(root, QWidget)


# 伏せ字にならない部品に秘密を出す QGIS の画面：Qt の型の名前 → 秘密の欄の objectName。
# QGIS 3.34・3.44・4.0 の src/auth・src/gui/auth・src/ui の .ui を総当たりにして選んだ
# （ユーザー名・クライアント ID・URL・証明書のパスは秘密にしない）
_SECRET_FIELDS: dict[str, frozenset[str]] = {
    # トークン、API ヘッダ、リクエストに足すパラメータ
    "QgsAuthEsriTokenEdit": frozenset({"mTokenEdit"}),
    "QgsAuthMapTilerHmacSha256Edit": frozenset({"mTokenEdit"}),
    "QgsAuthApiHeaderEdit": frozenset({"tblwdgHeaderPairs"}),
    "QgsAuthOAuth2Edit": frozenset({"leApiKey", "tblwdgQueryPairs"}),
    "QgsHttpHeaderWidget": frozenset({"tblwdgQueryPairs"}),
    "QgsGdalCredentialOptionsWidget": frozenset({"mTableView"}),
    "QgsIdeOptionsWidget": frozenset({"mTokenLineEdit"}),
    # パスワード込みの接続の文字列
    "QgsAuthConfigUriEdit": frozenset({"teDataUri"}),
    # 「表示」のチェックで伏せ字が外れるパスワード（3.34 はただの QLineEdit）
    "QgsAuthBasicEdit": frozenset({"lePassword"}),
    "QgsAuthAwsS3Edit": frozenset({"lePassword"}),
    "QgsAuthPkiPathsEdit": frozenset({"lePkiPathsKeyPass"}),
    "QgsAuthPkcs12Edit": frozenset({"lePkcs12KeyPass"}),
    "QgsAuthImportIdentityDialog": frozenset({"lePkiPathsKeyPass", "lePkiPkcs12KeyPass"}),
}
_SECRET_NAMES = frozenset().union(*_SECRET_FIELDS.values())


def _is_secret_widget(widget: Any) -> bool:
    """秘密の欄か（文字を外に出してはいけない欄か）。

    - ``echoMode`` が ``Normal`` 以外（``Password`` / ``PasswordEchoOnEdit`` / ``NoEcho``）の
      ``QLineEdit``
    - ``QgsPasswordLineEdit``。目のボタンで ``Normal`` に切り替えられるので、型で判定する
    - QGIS の画面で、伏せ字にならない部品に秘密を出す欄（``_SECRET_FIELDS``）と、その中の
      部品（表のセルに開いた編集の欄など）
    """
    if isinstance(widget, QLineEdit):
        # C++ が作った部品は Python では QLineEdit に見えることがあるので、Qt の型でも見る
        if widget.inherits("QgsPasswordLineEdit") or any(
            cls.__name__ == "QgsPasswordLineEdit" for cls in type(widget).__mro__
        ):
            return True
        try:
            if widget.echoMode() != QLineEdit.EchoMode.Normal:
                return True
        except Exception:  # noqa: BLE001 - 判定できなければ伏せる側に倒す
            return True
    elif not isinstance(widget, (QPlainTextEdit, QTextEdit, QAbstractItemView)):
        return False
    return _in_secret_field(widget)


def _in_secret_field(widget: QWidget) -> bool:
    """``widget`` が ``_SECRET_FIELDS`` の欄か、その中の部品か。"""
    names: set[str] = set()  # ここまでに通った、秘密かもしれない名前
    current: QWidget | None = widget
    while current is not None:
        if names and any(
            names & fields and current.inherits(owner) for owner, fields in _SECRET_FIELDS.items()
        ):
            return True
        name = current.objectName()
        if name in _SECRET_NAMES:
            names.add(name)
        current = current.parentWidget()
    return False


def _widget_text(widget: Any) -> str | None:
    """widget の表示文字列。秘密の欄は None（要約にも探索にも使わせない）。"""
    if _is_secret_widget(widget):
        return None
    if isinstance(widget, QAbstractButton):
        return widget.text()
    if isinstance(widget, QLabel):
        return widget.text()
    if isinstance(widget, QAction):
        return widget.text()
    if hasattr(widget, "text") and callable(widget.text):
        try:
            value = widget.text()
            if isinstance(value, str):
                return value
        except TypeError:
            return None
    return None


def _widget_summary(widget: Any) -> dict:
    info: dict[str, Any] = {
        "class": type(widget).__name__,
        "object_name": widget.objectName() if hasattr(widget, "objectName") else "",
    }
    text = _widget_text(widget) if isinstance(widget, QWidget) else None
    if isinstance(widget, QAction):
        text = widget.text()
    if text:
        info["text"] = text
    if _is_secret_widget(widget):
        info["masked"] = True
    role = widget_role(widget)
    if role is not None:
        info["role"] = role
    return info


def _describe_widget(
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
    title = _title_of(widget)  # 人に見えている題名だけ（#37）
    if title:
        info["title"] = title

    _populate_widget_value(widget, info)

    # buddy 経由で対応するラベル文字列を持っていれば付ける（D: getByLabel）。
    # placeholder は _fill_line_edit が既に populate 済み。
    if buddy_map is not None:
        label_text = _buddy_label(buddy_map, widget)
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
            _describe_widget(
                child, max_depth - 1, include_invisible, child_cap, buddy_map, exclude_ids
            )
        )
        emitted += 1
    if children:
        info["children"] = children
    return info


def _populate_widget_value(widget: Any, info: dict) -> None:
    """Attach value/state fields based on widget class."""
    if _is_file_widget(widget):
        info["file_path"] = widget.filePath()
        info["storage_mode"] = _storage_mode(widget)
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
    if _is_secret_widget(widget):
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
    info["value"] = _read_value(widget)


def _fill_spin(widget: QSpinBox | QDoubleSpinBox, info: dict) -> None:
    info["value"] = widget.value()
    info["min"] = widget.minimum()
    info["max"] = widget.maximum()


def _fill_label(widget: QLabel, info: dict) -> None:
    info["text"] = widget.text()


def _fill_plain_text(widget: QPlainTextEdit, info: dict) -> None:
    if _is_secret_widget(widget):
        info["masked"] = True
    else:
        info["text"] = widget.toPlainText()


def _fill_text_edit(widget: QTextEdit, info: dict) -> None:
    if _is_secret_widget(widget):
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
      （``path`` の list）に出す（#30）。人に見えている行だけ。widget の子
      （``children``）と取り違えないよう別の名前にしている
    - どちらも ``row_count``（全体の行数）。``_MAX_ITEM_ROWS`` 行 / ``_MAX_ITEM_COLUMNS``
      列を超えた分は返さず、``truncated: true`` を付ける（表は ``column_count`` も）

    ``QHeaderView`` は表の子として同じモデルを持つので読まない（二重になる）。
    モデルの値に秘密かどうかの区別は無いので、値は伏せない。秘密を並べる表
    （:func:`_is_secret_widget`）だけは、中身を出さずに ``masked: true`` と ``row_count``。
    """
    if isinstance(widget, QHeaderView):
        return
    if _is_secret_widget(widget):
        info["masked"] = True
        if widget.model() is not None:
            info["row_count"] = widget.model().rowCount(widget.rootIndex())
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
    n_rows = min(total_rows, _MAX_ITEM_ROWS)
    current = widget.currentIndex()
    info["row_count"] = total_rows
    truncated = total_rows > n_rows
    if is_list:
        column = widget.modelColumn()
        info["items"] = [_display(model.index(r, column, root)) for r in range(n_rows)]
        info["current_row"] = current.row() if current.isValid() else None
    else:
        n_cols = min(total_cols, _MAX_ITEM_COLUMNS)
        # 見出しを隠したツリー（レイヤパネルなど）では、モデルの見出しは Qt の既定の
        # 連番になるだけなので出さない
        if _header_shown(widget):
            info["columns"] = [_display_header(model, c) for c in range(n_cols)]
        info["rows"] = [
            [_display(model.index(r, c, root)) for c in range(n_cols)] for r in range(n_rows)
        ]
        info["current"] = _cell_summary(widget, current) if current.isValid() else None
        if total_cols > n_cols:
            info["column_count"] = total_cols
            truncated = True
        if isinstance(widget, QTreeView):
            budget = _MAX_ITEM_ROWS - n_rows
            if _fill_tree_rows(widget, model, root, n_rows, n_cols, budget, info):
                truncated = True
    if truncated:
        info["truncated"] = True


def _fill_tree_rows(
    widget: Any, model: Any, root: Any, n_rows: int, n_cols: int, budget: int, info: dict
) -> bool:
    """開いている段の子の行（``child_rows``）と畳まれた行（``collapsed_rows``）。

    行の数は ``rows`` と合わせて ``_MAX_ITEM_ROWS`` まで。切ったら True。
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
                if len(collapsed) < _MAX_ITEM_ROWS:
                    collapsed.append(path)
                else:
                    cut = True
                continue
            total = model.rowCount(item)
            take = max(0, min(total, budget))
            budget -= take
            if take < total:
                cut = True
            child_rows.append(
                {
                    "path": path,
                    "rows": [
                        [_display(model.index(c_row, c, item)) for c in range(n_cols)]
                        for c_row in range(take)
                    ],
                    "row_count": total,
                }
            )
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


def _display(index: Any) -> Any:
    """セルの表示値。JSON にできる値（str / 数値 / bool / None）はそのまま、ほかは str。"""
    try:
        value = index.data(Qt.ItemDataRole.DisplayRole)
    except Exception:  # noqa: BLE001
        return None
    return _jsonable(value)


def _display_header(model: Any, column: int) -> Any:
    try:
        value = model.headerData(column, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole)
    except Exception:  # noqa: BLE001
        return None
    return _jsonable(value)


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    try:
        is_null = getattr(value, "isNull", None)
        if is_null is not None and is_null():  # QVariant / QGIS の NULL、空の QDate など
            return None
    except Exception:  # noqa: BLE001 - 引数の要る isNull など。値として扱う
        logger.debug("isNull() of %s failed", type(value).__name__, exc_info=True)
    # QDate / QTime / QDateTime は ISO 形式に。str() だと "PyQt5.QtCore.QDate(...)" になる
    try:
        return value.toString(Qt.DateFormat.ISODate)
    except Exception:  # noqa: BLE001 - toString(format) を持たない型
        return str(value)


def _fill_tab_widget(widget: QTabWidget, info: dict) -> None:
    info["current_index"] = widget.currentIndex()
    info["tabs"] = [widget.tabText(i) for i in range(widget.count())]
