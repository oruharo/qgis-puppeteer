"""部品を 1 つ探して、状態と値をまとめて返す（``qgis_inspect_widget``、ADR-0009 D1）。

待ち・確かめ・値の読み取りは、全部これを使う。操作（``state.resolve_actionable_widget``）と
同じ ``find_widget`` で探すので、読んだ部品と操作する部品が食い違わない。
"""

from __future__ import annotations

from typing import Any

from qgis.PyQt.QtWidgets import QAction, QApplication, QWidget

from qgis_puppeteer.errors import failure
from qgis_puppeteer.qgis_tools.qt_objects import real
from qgis_puppeteer.qgis_tools.ui.describe import action_hosts, action_node
from qgis_puppeteer.qgis_tools.ui.find import (
    collect_candidates,
    find_widget,
    front_window,
    is_shown,
)
from qgis_puppeteer.qgis_tools.ui.snapshot import describe_alone
from qgis_puppeteer.qgis_tools.ui.state import REQUIREMENTS, actionability
from qgis_puppeteer.qgis_tools.ui.widget import value_fields, widget_summary

_ELSEWHERE_HINT = (
    "only the front window is searched by default, and another visible window still has "
    "a match; to check one window only, add scope or root_object_name"
)


def inspect_widget(
    selector: dict, iface: Any = None, *, operation: str | None = None, snapshot: bool = False
) -> dict:
    """``selector`` の部品を 1 度だけ探し、状態と値を返す（待たない）。

    Args:
        selector: See ``find_widget``.
        iface: Unused; kept for handler signature consistency.
        operation: ``actionable`` を、どの操作の条件で決めるか（``REQUIREMENTS``）。省くと
            ``"click"``。操作の直前の Worker の確かめと同じ条件。操作の前の待ちなので、
            ほかの窓は見ない。
        snapshot: その部品の写し（``qgis_snapshot_ui`` の 1 つ分と同じ形）も返すか。

    Returns:
        - ``status``: ``found`` / ``not_found`` / ``ambiguous``（親や窓の指定が複数に
          当たったときも） / ``elsewhere``（探した窓には無いが、ほかの見えている窓にある）
        - ``count``: 当たった、見えている部品の数。``index`` は見ない。selector に
          ``attr={"visible": ...}`` があれば、当たった数。探した窓に無ければ、ほかの見えて
          いる窓の数。親が曖昧で数えられなければ None
        - ``actionable``: ``operation`` ができるか（``found`` のほかは False）
        - ``diagnostics``: 見つからない理由・候補・ほかの窓（``elsewhere``）。無ければ省く
        - ``found`` のときだけ、``widget``・``visible``・``enabled``・``not_covered``・
          ``editable``・``geometry``（動きが止まったかを比べるため。QAction は None）と、
          部品にあれば ``value``・``text``・``checked``・``row_count``・``masked``

        selector の書き間違いは ``success: False``、``error: "invalid_selector"``。
    """
    del iface
    requirements = REQUIREMENTS.get(operation or "click")
    if requirements is None:
        return failure(
            "invalid_argument",
            f"operation must be one of {sorted(REQUIREMENTS)}, not {operation!r}",
        )
    if operation is None and _searches_front_window(selector) and front_window() is None:
        # QGIS が後ろにあって、前に出ている窓が無い。読むだけなら、見えている窓の全部から探す
        selector = _in_any_window(selector)
    widget, diagnostics = find_widget(selector)
    if widget is None and diagnostics.get("reason") == "invalid_selector":
        return failure("invalid_selector", diagnostics["message"], diagnostics=diagnostics)

    place = diagnostics
    while place.get("reason") == "chain_step_not_found":
        place = place["step_diagnostics"]
    count: int | None = place.get("visible_count", 0)
    ambiguous = place.get("reason") == "selector_ambiguous"
    if ambiguous and count and (place is not diagnostics or "root_object_name" in place):
        count = None  # 親や窓が決まらないので、その中は数えられない
    elif place is not diagnostics and not ambiguous:
        count = 0  # 親が無い。visible_count は、親の selector に当たった数

    elsewhere: dict[str, Any] = {}
    if count == 0 and operation is None and _may_be_elsewhere(selector, place):
        count, windows = _shown_elsewhere(selector)
        if count:
            elsewhere = {"elsewhere": windows[:10], "hint": _ELSEWHERE_HINT}

    result: dict[str, Any] = {"success": True}
    if widget is not None:
        state = actionability(widget)
        result |= {
            "status": "found",
            "count": count,
            "widget": widget_summary(widget),
            **state,
            "actionable": all(state[name] for name in requirements),
            "geometry": _geometry(widget),
            **value_fields(widget),
        }
        if snapshot:
            is_action = isinstance(widget, QAction)
            result["snapshot"] = action_node(widget) if is_action else describe_alone(widget)
        if elsewhere:
            result["diagnostics"] = elsewhere
        return result
    status = "ambiguous" if ambiguous else "elsewhere" if elsewhere else "not_found"
    diagnostics = {k: v for k, v in diagnostics.items() if k != "visible_count"}
    return {
        **result,
        "status": status,
        "count": count,
        "actionable": False,
        "diagnostics": {**diagnostics, **elsewhere},
    }


def _geometry(widget: Any) -> dict | None:
    """親の中での位置と大きさ。続けて 2 回読んで同じなら、動きが止まっている（ADR-0002 §8.3）。"""
    if not isinstance(widget, QWidget):
        return None
    rect = widget.geometry()
    return {
        "x": int(rect.x()),
        "y": int(rect.y()),
        "width": int(rect.width()),
        "height": int(rect.height()),
    }


# ------------------------------------------------------------
# ほかの見えている窓
# ------------------------------------------------------------


def _outermost(selector: dict) -> dict:
    """探す窓を決める selector（``Locator.locator()`` で重ねたときは一番外側）。"""
    chain = selector.get("_scope_chain") or []
    return chain[0] if chain else selector


def _searches_front_window(selector: dict) -> bool:
    """既定の ``scope``（前に出ているモーダルかアクティブな窓）で探すか。

    ``scope`` か ``root_object_name`` を書いたら、その範囲だけを見る。
    """
    if not isinstance(selector, dict):
        return False  # 書き間違いは find_widget が断る
    outermost = _outermost(selector)
    return (
        isinstance(outermost, dict)
        and "scope" not in outermost
        and ("root_object_name" not in outermost)
    )


def _in_any_window(selector: dict) -> dict:
    """``selector`` を、見えている窓の全部から探す形にする。"""
    chain = selector.get("_scope_chain") or []
    if not chain:
        return {**selector, "scope": "any"}
    return {**selector, "_scope_chain": [{**chain[0], "scope": "any"}, *chain[1:]]}


def _may_be_elsewhere(selector: dict, place: dict) -> bool:
    """探した窓に見えている部品が無いとき、ほかの見えている窓も見るか。

    既定の ``scope`` は前に出ている窓だけを探すので、別の窓が前に出ただけでも見つからなく
    なる。それを「消えた」「0 個」と言わないため。``scope="modal"`` / ``"active_window"`` と
    書いてあっても、そういう窓が無ければ探す場所が無いので、同じく見る。
    """
    if place.get("reason") == "no_root_widget":
        return "root_object_name" not in _outermost(selector) and place.get("scope") != "any"
    return _searches_front_window(selector)


def _shown_elsewhere(selector: dict) -> tuple[int, list[dict]]:
    """前に出ている窓の外で、``selector`` に当たる見えている部品の数と、その窓。

    ``index`` は見ない。``QAction`` は、メニューバー・開いたメニュー・ツールバーに出ている
    ものだけ（閉じたメニューの項目は、人には見えない）。
    """
    front = front_window()
    # 数え終わるまで持っておく。手放すと wrapper が消え、同じ部品が別の id で戻る
    counted_before = _matches_within(front, selector) if front is not None else []
    seen = {id(w) for w in counted_before}
    total = 0
    windows: list[dict] = []
    for top in map(real, QApplication.topLevelWidgets()):
        if top is front or not top.isVisible():
            continue
        found = [
            match
            for match in _matches_within(top, selector)
            if id(match) not in seen
            and (action_hosts(match) if isinstance(match, QAction) else is_shown(match))
        ]
        if not found:
            continue
        counted_before += found
        seen.update(id(match) for match in found)
        total += len(found)
        windows.append({**widget_summary(top), "title": top.windowTitle()})
    return total, windows


def _matches_within(root: QWidget, selector: dict) -> list[Any]:
    """``root`` の中で ``selector`` に当たるもの。途中の段は 1 つに決めず、見えている全部を見る。"""
    roots: list[QWidget] = [root]
    for step in selector.get("_scope_chain") or []:
        found = collect_candidates(roots, step)
        roots = [w for w in found if isinstance(w, QWidget) and is_shown(w)]
    return collect_candidates(roots, {k: v for k, v in selector.items() if k != "_scope_chain"})
