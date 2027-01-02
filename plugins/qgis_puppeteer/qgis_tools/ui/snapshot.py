"""画面にある部品の木を、そのまま読む（``qgis_snapshot_ui``）。"""

from __future__ import annotations

from typing import Any

from qgis.PyQt.QtWidgets import QApplication, QDialog, QMenu, QWidget

from qgis_puppeteer.qgis_tools.qt_objects import real
from qgis_puppeteer.qgis_tools.ui.describe import (
    DEFAULT_MAX_DEPTH,
    build_buddy_label_map,
    describe_widget,
    menu_items,
)


def snapshot_ui(
    max_depth: int = DEFAULT_MAX_DEPTH,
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
    ``find_widget`` with ``root_object_name="QgisApp"`` still reaches it via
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
        buddy_map = build_buddy_label_map([active_modal])
        result["active_modal"] = describe_widget(
            active_modal,
            max_depth,
            include_invisible,
            buddy_map=buddy_map,
            exclude_ids=exclude_ids,
        )

    if active_popup is not None:
        popup_node = describe_widget(
            active_popup, max_depth, include_invisible, exclude_ids=exclude_ids
        )
        if isinstance(active_popup, QMenu):
            popup_node["menu_items"] = menu_items(active_popup)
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
        buddy_map = build_buddy_label_map([top])
        result["visible_dialogs"].append(
            describe_widget(
                top,
                max_depth,
                include_invisible,
                buddy_map=buddy_map,
                exclude_ids=exclude_ids,
            )
        )

    if main_widget is not None:
        buddy_map = build_buddy_label_map([main_widget])
        result["main_window"] = describe_widget(
            main_widget,
            max_depth,
            include_invisible,
            buddy_map=buddy_map,
            exclude_ids=exclude_ids,
        )

    return result
