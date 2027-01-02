"""部品・行・メニューの項目を押す（``qgis_click_widget``）。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from qgis.PyQt.QtCore import QEvent, QPersistentModelIndex, QPointF, Qt
from qgis.PyQt.QtGui import QContextMenuEvent, QKeyEvent, QMouseEvent
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QAction,
    QApplication,
    QComboBox,
    QMenu,
    QMenuBar,
    QScrollArea,
    QStyle,
    QStyleOptionFrame,
    QStyleOptionGroupBox,
    QTabBar,
    QToolBar,
    QToolButton,
    QWidget,
)

from qgis_puppeteer.errors import add_details, failure, is_failure
from qgis_puppeteer.qgis_tools import queued
from qgis_puppeteer.qgis_tools.qt_objects import real, watching
from qgis_puppeteer.qgis_tools.ui.describe import action_hosts
from qgis_puppeteer.qgis_tools.ui.failures import failed_on
from qgis_puppeteer.qgis_tools.ui.find import is_not_covered_by_modal
from qgis_puppeteer.qgis_tools.ui.rows import collapsed_ancestors, resolve_row, scroll_to
from qgis_puppeteer.qgis_tools.ui.state import (
    covered_point,
    mask_result,
    recheck_then,
    resolve_actionable_widget,
    visible_cell,
)
from qgis_puppeteer.qgis_tools.ui.widget import cell_summary, is_checkable_group, widget_summary
from qgis_puppeteer.qgis_tools.ui.window import WidgetGone, focus_like_a_click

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
        selector: See ``find_widget`` for selector syntax.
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
            送る先は :func:`mouse_press`。
            ``"right"`` は ``QContextMenuEvent`` も送るので、``customContextMenuRequested``
            が出る。
            右クリックで開くメニューは ``exec()`` で止まるので、``wait=False`` で積み、
            ``scope="popup"`` で項目を選ぶ。
        cell: 表・ツリー・リストの行の指定（``{"row": N}`` か
            ``{"text": セルの文字, "column": 見出しの名前か番号}``、ツリーの子の行は
            ``{"path": [...]}``。:func:`resolve_row`）。そのセルの位置にクリックを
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
        return failure("invalid_argument", f"kind must be one of {_CLICK_KINDS}, not {kind!r}")
    widget, error = resolve_actionable_widget(selector, operation="click")
    if error is not None:
        return error

    result: dict[str, Any] = {"success": True, "widget": widget_summary(widget)}
    click = getattr(widget, "click", None)
    if kind != "left" or cell is not None:
        press = mouse_press(widget, kind, cell, result)
        if isinstance(press, dict):
            return mask_result(widget, press)
    elif isinstance(widget, QWidget) and callable(click):
        button = widget

        def click_button() -> None:
            reveal(button)
            focus_like_a_click(button)
            if isinstance(button, QToolButton) and _opens_menu_at_once(button):
                # click() は、メニューが閉じたあとにボタンの defaultAction も動かす。
                # 人が押したときは、メニューが開くだけ
                button.showMenu()
            else:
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
        press = mouse_press(widget, "left", None, result)
        if isinstance(press, dict):
            return press
    else:
        return failure("widget_not_clickable", widget=widget_summary(widget))

    press = gone_is_failure(press)
    if not wait:
        queued.run_later(
            recheck_then(widget, "click", press), what="qgis_click_widget", target=widget
        )
        result["queued"] = True
        return result
    outcome = press()
    if isinstance(outcome, dict):
        if is_failure(outcome):
            return outcome  # 押す点に当たらなかった、メニューが開かなかった など
        result.update(outcome)
    active = real(QApplication.activeWindow())
    if isinstance(widget, QWidget) and active is not None:
        # 人の道は Qt の中のアクティブな窓を替え、click は戻さない（ADR-0007 D8）。
        # scope="active_window" の指す先が記録から分かるように残す
        result["active_window"] = {**widget_summary(active), "title": active.windowTitle()}
    return result


def gone_is_failure(press: Callable[[], Any]) -> Callable[[], Any]:
    """``press`` がフォーカスを移して部品が消えたら、``widget_gone`` の失敗を返すようにする。"""

    def run() -> Any:
        try:
            return press()
        except WidgetGone as exc:
            return failure("widget_gone", str(exc))

    return run


def _opens_menu_at_once(button: QToolButton) -> bool:
    """押すとメニューだけが開くボタンか（``InstantPopup`` で、メニューがある）。"""
    if button.popupMode() != QToolButton.ToolButtonPopupMode.InstantPopup:
        return False
    default = button.defaultAction()
    return (
        button.menu() is not None
        or (default is not None and default.menu() is not None)
        or any(action is not default for action in button.actions())
    )


def mouse_press(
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
        return failure("widget_not_clickable", widget=widget_summary(widget))
    index = None
    if cell is not None:
        if not isinstance(widget, QAbstractItemView):
            return failure("cell_needs_a_view", widget=widget_summary(widget))
        index, error = resolve_row(widget, cell)
        if error is not None:
            return error
        # 隠した列（ID の列など、行の目印にだけ使う）のセルは人には押せないので、
        # 同じ行の見えている最初の列に送る
        index = visible_cell(widget, index)
        if index is None:
            return failure("no_visible_column", widget=widget_summary(widget))
        if not index.flags() & Qt.ItemFlag.ItemIsEnabled:
            # 無効な項目は、押しても Qt が黙って無視する
            return failure(
                "cell_disabled", cell=cell_summary(widget, index), widget=widget_summary(widget)
            )
        result["cell"] = cell_summary(widget, index)
        collapsed, error = collapsed_ancestors(widget, index)
        if error is not None:
            return error
        if collapsed:
            result["expanded"] = collapsed
    target = widget.viewport() if isinstance(widget, QAbstractScrollArea) else widget
    # 積んでから押すまでにモデルが変わっても、同じ項目を追えるように
    persistent = QPersistentModelIndex(index) if index is not None else None
    view: Any = widget  # persistent があるのは、表・ツリー・リストのときだけ

    def press() -> dict:
        if persistent is None and kind != "right" and is_checkable_group(widget):
            return press_group_check(widget, kind)
        reveal(widget)
        pos = target.rect().center()
        if persistent is not None:
            if not persistent.isValid():
                return failed_on(widget, "row_gone", "the row was removed before the click")
            current = view.model().index(persistent.row(), persistent.column(), persistent.parent())
            scroll_to(view, current)
            # セルが viewport より広いと、中心が画面の外になる。見えている部分の中心へ
            rect = view.visualRect(current).intersected(target.rect())
            if rect.isEmpty():
                return failed_on(widget, "click_missed", "the cell is not on the screen")
            pos = rect.center()
            hit = view.indexAt(pos)
            if hit.row() != current.row() or hit.parent() != current.parent():
                return failed_on(widget, "click_missed", f"the point hits row {hit.row()}")
        return _press_at(target, pos, kind, through=through)

    return press


def _press_at(target: QWidget, pos: Any, kind: str, *, through: bool = True) -> dict:
    """``target`` の ``pos`` を押す。失敗の dict か、結果に添えるもの（:func:`mouse_press`）。"""
    reveal(target, pos)
    hit, local = _hit_at(target, pos) if through else (target, pos)
    refused = covered_point(hit, local)
    if refused is None and kind != "right":
        refused = _no_item_at(hit, local)
    if refused is not None:
        return refused
    extra: dict[str, Any] = {}
    if hit is not target:
        extra["pressed_widget"] = widget_summary(hit)
    focus_like_a_click(hit)
    if not send_mouse(hit, local, kind):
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
    return add_details(
        failed_on(hit, "no_item_at_point", "there is no item at the centre of the widget"),
        hint=hint,
    )


def press_group_check(box: Any, kind: str = "left") -> dict:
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
        return failed_on(box, "click_missed", "the check box of the group box was not found")
    if box.childAt(pos) is not None:
        return failed_on(box, "click_missed", "a widget inside the group box covers its check box")
    return _press_at(box, pos, kind, through=False)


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
    hosts = [host for host in action_hosts(action) if is_not_covered_by_modal(host)]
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
    if is_failure(pressed):
        return pressed
    if not menu.isVisible():
        return _menu_not_opened(action, "the menu did not open", "it may be empty or disabled")
    return {"menu_opened": True}


def _menu_not_opened(action: Any, message: str, hint: str) -> dict:
    return add_details(failed_on(action, "menu_not_opened", message), hint=hint)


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


def send_mouse(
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
    accepted = False
    with watching(target) as gone:
        for each in events:
            QApplication.sendEvent(target, each)
            # 親へ流れた先で受け取られても、Qt が元のイベントに書き戻す
            accepted = accepted or each.isAccepted()
            if gone[0]:
                return True
    return accepted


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
