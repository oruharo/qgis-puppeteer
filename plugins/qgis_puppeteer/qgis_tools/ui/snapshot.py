"""画面にある部品の木を、そのまま読む（``qgis_snapshot_ui``）。"""

from __future__ import annotations

from typing import Any

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QApplication, QDialog, QMenu, QWidget

from qgis_puppeteer.qgis_tools.qt_objects import real
from qgis_puppeteer.qgis_tools.ui.describe import (
    DEFAULT_MAX_DEPTH,
    build_buddy_label_map,
    describe_widget,
    menu_items,
)

_MAIN_WINDOW = "QgisApp"

# 人が窓とは思わない、一時的な窓（メニュー、コンボの一覧、吹き出し）
_PASSING_WINDOWS = (
    Qt.WindowType.Popup,
    Qt.WindowType.ToolTip,
    Qt.WindowType.SplashScreen,
    Qt.WindowType.Desktop,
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

            - other_windows: Other visible top-level windows that are not a
              ``QDialog`` (floating docks, plugin windows, ...; not the QGIS main
              window, menus or tool tips).

    A widget reported as its own root (``active_modal`` / a ``visible_dialogs`` entry /
    ``main_window``) is left out of every other root, so a modeless dialog whose parent
    is the main window appears only once. An ``other_windows`` entry may also appear
    under its parent.
    """
    app = QApplication.instance()
    result: dict[str, Any] = {
        "active_modal": None,
        "active_popup": None,
        "visible_dialogs": [],
        "active_window": None,
        "other_windows": [],
    }

    if app is None:
        return result

    active_modal = real(QApplication.activeModalWidget())
    active_popup = real(QApplication.activePopupWidget())

    # 別の root として出す部品は、ほかの root の中には出さない（同じ部品を 2 度出さない）
    dialog_widgets = [
        top
        for top in map(real, QApplication.topLevelWidgets())
        if top is not active_modal
        and isinstance(top, QDialog)
        and (include_invisible or top.isVisible())
    ]
    main_widget = _main_window() if include_main_window else None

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
            active_popup,
            max_depth,
            include_invisible,
            buddy_map=build_buddy_label_map([active_popup]),
            exclude_ids=exclude_ids,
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

    for top in map(real, QApplication.topLevelWidgets()):
        if (
            top is not active_modal
            and not isinstance(top, QDialog)
            and top.objectName() != _MAIN_WINDOW
            and top.windowType() not in _PASSING_WINDOWS
            and (include_invisible or top.isVisible())
        ):
            result["other_windows"].append(
                describe_widget(
                    top,
                    max_depth,
                    include_invisible,
                    buddy_map=build_buddy_label_map([top]),
                    exclude_ids=exclude_ids,
                )
            )

    return result


def _main_window() -> QWidget | None:
    tops = map(real, QApplication.topLevelWidgets())
    return next((top for top in tops if top.objectName() == _MAIN_WINDOW), None)


def describe_alone(widget: QWidget) -> dict:
    """``widget`` 1 つの写し。中に親子でつながった別のダイアログは入れない。"""
    exclude_ids = {
        id(top)
        for top in map(real, QApplication.topLevelWidgets())
        if top is not widget and isinstance(top, QDialog)
    }
    return describe_widget(
        widget,
        DEFAULT_MAX_DEPTH,
        False,
        buddy_map=build_buddy_label_map([widget.window()]),
        exclude_ids=exclude_ids,
    )
