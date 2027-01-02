"""テストのあとに残った状態を読む（#28）。

同じ QGIS を次のテストも使うので、前のテストが残した状態（閉じ忘れの窓、編集中の
レイヤ、変わったままのマップツール、選択など）で次のテストの結果が変わる。
pytest 側はテストの始めと終わりに :func:`get_leftover_state` を呼んで比べ、始めに
無かったのに残ったものを知らせる。ここは「今の状態」を読むだけで、比べ方も片付けも
持たない（片付けは利用者のデータを壊しうるので、利用側の役目）。

読むのは頼まれた項目だけ（毎テスト 2 回呼ぶので、要らない項目は読まない）。
"""

from __future__ import annotations

from typing import Any

from qgis.PyQt.QtWidgets import QApplication, QDialog

from qgis_puppeteer.qgis_tools.qt_objects import real
from qgis_puppeteer.qgis_tools.source_secrets import mask_secrets

ITEMS = (
    "dialogs",
    "popup",
    "editing",
    "editing_modified",
    "map_tool",
    "selection",
    "layer_tree",
    "layers",
    "active_layer",
    "project_dirty",
    "message_bar",
)


def get_leftover_state(params: dict, iface: Any = None) -> dict:
    """``qgis_get_leftover_state`` ハンドラ。

    params:
        - ``items``: 読む項目の list（:data:`ITEMS` から）。既定は全部

    Returns:
        ``{"success": True, "state": {項目: 値}}``。``editing`` と
        ``editing_modified`` は同じ値（編集中のレイヤの一覧。変更の有無は各レイヤの
        ``modified`` / ``undo`` で分かる）を返し、どちらで知らせるかは呼ぶ側が決める。
    """
    items = params.get("items")
    if items is None:
        items = list(ITEMS)
    if not isinstance(items, list) or not all(i in ITEMS for i in items):
        return {
            "success": False,
            "error": "invalid_argument",
            "message": f"items must be a list from {ITEMS}, not {items!r}",
        }
    readers = {
        "dialogs": _dialogs,
        "popup": _popup,
        "editing": _editing,
        "editing_modified": _editing,
        "map_tool": lambda: _map_tool(iface),
        "selection": _selection,
        "layer_tree": _layer_tree,
        "layers": _layers,
        "active_layer": lambda: _active_layer(iface),
        "project_dirty": _project_dirty,
        "message_bar": lambda: _message_bar(iface),
    }
    return {"success": True, "state": {item: readers[item]() for item in items}}


# ============================================================
# 項目ごとの読み方
# ============================================================


def _window(widget: Any, *, modal: bool) -> dict:
    return {
        "class": type(widget).__name__,
        "object_name": widget.objectName(),
        "title": widget.windowTitle(),
        "modal": modal,
    }


def _dialogs() -> list[dict]:
    """見えているダイアログとモーダル（ドックは入らない）。"""
    if QApplication.instance() is None:
        return []
    found: list[dict] = []
    seen: set[int] = set()
    modal = real(QApplication.activeModalWidget())
    if modal is not None:
        found.append(_window(modal, modal=True))
        seen.add(id(modal))
    for top in map(real, QApplication.topLevelWidgets()):
        if id(top) in seen or not isinstance(top, QDialog) or not top.isVisible():
            continue
        found.append(_window(top, modal=top.isModal()))
    return found


def _popup() -> dict | None:
    popup = real(QApplication.activePopupWidget())
    if popup is None:
        return None
    info = {"class": type(popup).__name__, "object_name": popup.objectName()}
    title = getattr(popup, "title", popup.windowTitle)()
    if title:
        info["title"] = title
    return info


def _editing() -> list[dict]:
    """編集中のベクタレイヤ。``modified`` は未保存の変更、``undo`` は取り消しの数。"""
    from qgis.core import QgsProject, QgsVectorLayer

    found = []
    for layer in QgsProject.instance().mapLayers().values():
        if isinstance(layer, QgsVectorLayer) and layer.isEditable():
            found.append(
                {
                    "id": layer.id(),
                    "name": layer.name(),
                    "modified": bool(layer.isModified()),
                    "undo": layer.undoStack().count() if layer.undoStack() else 0,
                }
            )
    return found


def _map_tool(iface: Any) -> str | None:
    if iface is None:
        return None
    tool = iface.mapCanvas().mapTool()
    return type(tool).__name__ if tool is not None else None


def _selection() -> dict[str, dict]:
    """選択のあるベクタレイヤの選択（``{layer_id: {"name", "count", "ids"}}``）。

    ``ids`` は選択した地物の id の要約（並べた id の hash）。数が同じでも、選んだ
    地物が変わったことが分かる。
    """
    import hashlib

    from qgis.core import QgsProject, QgsVectorLayer

    found = {}
    for layer_id, layer in QgsProject.instance().mapLayers().items():
        if isinstance(layer, QgsVectorLayer):
            ids = sorted(layer.selectedFeatureIds())
            if ids:
                digest = hashlib.sha1(
                    ",".join(map(str, ids)).encode(), usedforsecurity=False
                ).hexdigest()[:16]
                found[layer_id] = {"name": layer.name(), "count": len(ids), "ids": digest}
    return found


def _layer_tree() -> dict:
    """レイヤツリーの表示のチェックと、凡例の項目のチェック。

    - ``nodes``: ``{鍵: {"label", "checked"}}``。レイヤは ``layer:<id>``、グループは
      ``group:<親/…/名前>``。``label`` はツリーの道筋（``グループ › レイヤ``）
    - ``legend``: 凡例の項目にチェックがあるレイヤ（分類の表示など）の、すべての項目。
      鍵は ``<layer_id>/<項目の鍵>``、``label`` は ``レイヤ › 項目``
    """
    from qgis.core import QgsLayerTreeGroup, QgsLayerTreeLayer, QgsProject, QgsVectorLayer

    nodes: dict[str, dict] = {}

    def walk(group: Any, path: str, labels: list[str]) -> None:
        for child in group.children():
            if isinstance(child, QgsLayerTreeLayer):
                nodes[f"layer:{child.layerId()}"] = {
                    "label": " › ".join([*labels, child.name()]),
                    "checked": bool(child.itemVisibilityChecked()),
                }
            elif isinstance(child, QgsLayerTreeGroup):
                child_path = f"{path}/{child.name()}" if path else child.name()
                nodes[f"group:{child_path}"] = {
                    "label": " › ".join([*labels, child.name()]),
                    "checked": bool(child.itemVisibilityChecked()),
                }
                walk(child, child_path, [*labels, child.name()])

    walk(QgsProject.instance().layerTreeRoot(), "", [])

    legend: dict[str, dict] = {}
    for layer_id, layer in QgsProject.instance().mapLayers().items():
        renderer = layer.renderer() if isinstance(layer, QgsVectorLayer) else None
        if renderer is None or not renderer.legendSymbolItemsCheckable():
            continue
        for item in renderer.legendSymbolItems():
            key = item.ruleKey()
            if not key:
                continue
            legend[f"{layer_id}/{key}"] = {
                "label": f"{layer.name()} › {item.label()}",
                "checked": bool(renderer.legendSymbolItemChecked(key)),
            }
    return {"nodes": nodes, "legend": legend}


def _layers() -> dict:
    """プロジェクトのレイヤ（``{id: 名前}``）とグループ（``親/…/名前`` の list）。"""
    from qgis.core import QgsLayerTreeGroup, QgsProject

    groups: list[str] = []

    def walk(group: Any, path: str) -> None:
        for child in group.children():
            if isinstance(child, QgsLayerTreeGroup):
                child_path = f"{path}/{child.name()}" if path else child.name()
                groups.append(child_path)
                walk(child, child_path)

    walk(QgsProject.instance().layerTreeRoot(), "")
    layers = {lid: layer.name() for lid, layer in QgsProject.instance().mapLayers().items()}
    return {"layers": layers, "groups": groups}


def _active_layer(iface: Any) -> dict | None:
    if iface is None:
        return None
    layer = iface.activeLayer()
    return {"id": layer.id(), "name": layer.name()} if layer is not None else None


# メッセージバーの帯の level（Qgis.MessageLevel の値）
_LEVELS = {0: "info", 1: "warning", 2: "critical", 3: "success", 4: "none"}


def _message_bar(iface: Any) -> list[dict]:
    """メッセージバーに出ている帯（#32）。

    ``duration`` は自動で消えるまでの秒数（0 は閉じるまで残る）。どれを残ったと
    みなすかは呼ぶ側が決める。
    """
    if iface is None or not hasattr(iface, "messageBar"):
        return []
    bar = iface.messageBar()
    if bar is None:
        return []
    items = bar.items() if hasattr(bar, "items") else []
    found = []
    for item in items:
        try:
            raw = item.level()  # PyQt6 の enum は int() にできないことがある
            level = _LEVELS.get(int(getattr(raw, "value", raw)), str(raw))
        except Exception:  # noqa: BLE001 - 知らない level も文字で残す
            level = str(item.level())
        found.append(
            {
                "level": level,
                "title": mask_secrets(item.title()),
                "text": mask_secrets(item.text()),
                "duration": int(item.duration()),
            }
        )
    return found


def _project_dirty() -> bool:
    from qgis.core import QgsProject

    return bool(QgsProject.instance().isDirty())
