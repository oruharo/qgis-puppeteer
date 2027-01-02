"""部品が操作できる状態か（見える・覆われていない・無効でない）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QAction,
    QApplication,
    QTableView,
    QTreeView,
    QWidget,
)

from qgis_puppeteer.qgis_tools.qt_objects import real
from qgis_puppeteer.qgis_tools.ui.describe import action_hosts
from qgis_puppeteer.qgis_tools.ui.find import (
    collect_candidates,
    find_widget,
    find_widget_within,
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
    widget_summary,
)
from qgis_puppeteer.waiting import count_selector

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


def resolve_actionable_widget(selector: dict, *, operation: str) -> tuple[Any, dict | None]:
    """selector を解決し、``operation`` の条件（``_REQUIREMENTS``）を確かめる。

    `find_widget` 失敗時のエラーコード変換（``selector_ambiguous`` /
    ``invalid_selector`` / ``widget_not_found``）と、:func:`blocked_result` の確かめをまとめる。

    Returns:
        成功時は ``(widget, None)``（``QWidget`` か ``QAction``）、失敗時は ``(None, error_dict)``。
        ``error_dict`` は ``{"success": False, "error": ..., ...}`` 形式で
        そのまま RPC 応答として返せる。
    """
    widget, diagnostics = find_widget(selector)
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
    state = _actionability(widget)
    for name in _REQUIREMENTS[operation]:
        if state[name]:
            continue
        code, message, hint = _BLOCKED[name]
        error: dict[str, Any] = {
            "success": False,
            "error": code,
            "message": message,
            "widget": widget_summary(widget),
        }
        if hint is not None:
            error["hint"] = hint
        if name == "not_covered":
            modal = real(QApplication.activeModalWidget())
            if modal is not None:
                error["covered_by"] = {**widget_summary(modal), "title": modal.windowTitle()}
        return error
    return None


def recheck_then(widget: Any, operation: str, fn: Callable[[], Any]) -> Callable[[], Any]:
    """``wait=False`` で積む処理：実行するときに、できる状態かを確かめ直す。"""

    def run() -> Any:
        error = blocked_result(widget, operation)
        if error is not None:
            return error
        return fn()

    return run


def _actionability(widget: Any) -> dict[str, bool]:
    """``widget`` が見えているか・覆われていないか・有効か・書き込めるか。

    ``check_actionability`` と :func:`blocked_result` が同じ判断をするための 1 か所。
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
    return {
        "success": False,
        "error": "point_covered",
        "message": "another widget is on top of the point; a person would click that instead",
        "pixel": [point.x(), point.y()],
        "covered_by": widget_summary(hit),
        "widget": widget_summary(target),
    }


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
    for key in ("prior_value", "value_after", "expected", "value"):
        if key in result:
            result[key] = None
    for key in ("requested", "text", "available", "candidates"):
        result.pop(key, None)
    result["masked"] = True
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
    return {
        "success": False,
        "error": "cell_disabled",
        "cell": cell_summary(view, cell),
        "widget": widget_summary(view),
    }


def item_refused(widget: Any, error: str, message: str) -> dict:
    """人には選べない項目・タブ（無効・隠れている）。待てば直る（D2.5）。"""
    return {"success": False, "error": error, "message": message, "widget": widget_summary(widget)}


def check_actionability(selector: dict, iface: Any = None, *, operation: str | None = None) -> dict:
    """Evaluate all actionability checks for a selector in a single round-trip.

    ADR-0002 §8.3 / §11.2 で要求される auto-wait 用の判定をまとめる。Client が
    各項目を個別 RTT で poll するのを避け、Worker 側で 1 コマンドに集約する。

    Args:
        selector: See ``find_widget``.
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
            - diagnostics: ``find_widget`` の diagnostics dict。既定の ``scope`` で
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
    widget, diagnostics = find_widget(selector)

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

    # 操作の直前の Worker の確かめ（blocked_result）と同じ判断にする（ADR-0007 D2.4）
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
        "widget": widget_summary(widget),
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
    front = front_window()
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
            and (action_hosts(match) if isinstance(match, QAction) else match.isVisible())
        ]
        if not found:
            continue
        counted_before += found
        seen.update(id(match) for match in found)
        total += len(found)
        windows.append({**widget_summary(top), "title": top.windowTitle()})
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
        parent, _ = find_widget_within(parent, step)
        if parent is None:
            return []
    return collect_candidates([parent], selector)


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
