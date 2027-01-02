"""selector で部品を探す。"""

from __future__ import annotations

import logging
from typing import Any

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QAction, QApplication, QMenu, QWidget

from qgis_puppeteer.qgis_tools.qt_objects import children, real
from qgis_puppeteer.qgis_tools.ui.describe import (
    RECORD_KEYS,
    action_record,
    buddy_label,
    build_buddy_label_map,
    live_record,
    qt_record,
)
from qgis_puppeteer.qgis_tools.ui.widget import text_of, title_of, walk_widgets, widget_summary
from qgis_puppeteer.selector_match import (
    LIVE_ONLY_KEYS,
    MODAL_STACK_RE,
    label_forms,
    record_matches_selector,
    resolve_with_index,
    selector_problem,
)

logger = logging.getLogger(__name__)


def front_window() -> QWidget | None:
    """既定の ``scope`` で探す窓：前に出ているモーダル、無ければアクティブな窓。"""
    modal = real(QApplication.activeModalWidget())
    return modal if modal is not None else real(QApplication.activeWindow())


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


def is_not_covered_by_modal(widget: Any) -> bool:
    """active modal が存在する場合、widget がその子孫であれば「覆われていない」。

    QAction は QWidget ツリーに乗らないので、ホストする QMenu/QToolBar の
    上位を辿る。`find_widget` はそれらを root として返さないため、保守的に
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


def find_widget(selector: dict) -> tuple[Any, dict]:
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
    # 内部は Pure な再帰で済む: 各 step を `find_widget` で解決し、結果
    # widget を leaf selector の `_explicit_roots` として渡す。chain は連続
    # 適用するので深さ N でも O(N) 回の Worker 内呼び出しで済む。
    chain = selector.get("_scope_chain") or []
    if chain:
        parent_widget, step_diag = find_widget(chain[0])
        if parent_widget is None:
            return None, _chain_step_not_found(0, chain[0], step_diag)
        for step_index, step in enumerate(chain[1:], start=1):
            step_widget, step_diag = find_widget_within(parent_widget, step)
            if step_widget is None:
                return None, _chain_step_not_found(step_index, step, step_diag)
            parent_widget = step_widget
        # leaf 部分（chain を除いた残り）を innermost parent 内で解決
        leaf = {k: v for k, v in selector.items() if k != "_scope_chain"}
        return find_widget_within(parent_widget, leaf)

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
                    "candidates": [widget_summary(w) for w in inner[:10]],
                    "hint": "root_object_name matches several widgets; use _scope_chain",
                }
            roots.extend(inner)
    elif scope == "modal":
        front = front_window()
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

    candidates = collect_candidates(roots, selector)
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


def find_widget_within(root: QWidget, selector: dict) -> tuple[Any, dict]:
    """指定 root 配下に閉じて selector を解決する（Locator chain 内部用）。

    `find_widget` の scope/root_object_name 解決を skip し、与えられた root
    （およびその子孫）だけを対象にマッチング + strict mode 解釈を行う。
    chain ステップで「親 widget の中で次の selector を引く」用途。

    `_scope_chain` を持つ selector を渡すと再帰的に解決される。
    """
    # 内部からさらに chain がネストしている場合は再帰的に解決する
    chain = selector.get("_scope_chain") or []
    if chain:
        parent_widget = root
        for step_index, step in enumerate(chain):
            step_widget, step_diag = find_widget_within(parent_widget, step)
            if step_widget is None:
                return None, _chain_step_not_found(step_index, step, step_diag)
            parent_widget = step_widget
        leaf = {k: v for k, v in selector.items() if k != "_scope_chain"}
        return find_widget_within(parent_widget, leaf)

    roots = [root]
    candidates = collect_candidates(roots, selector)
    return _finalize_match(candidates, selector, roots)


def collect_candidates(roots: list[QWidget], selector: dict) -> list[QWidget | QAction]:
    """selector の match キーで roots 配下の QWidget / QAction を絞り込む。

    `find_widget` と `find_widget_within` で共有する純粋なフィルタ。scope /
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
    extended = {k: selector[k] for k in RECORD_KEYS if k in selector}
    # 窓か・型の系譜は、snapshot に無いのでその場の Qt のオブジェクトで判定する（#38）
    live_only = {k: selector[k] for k in LIVE_ONLY_KEYS if k in selector}

    buddy_map: dict[int, tuple[QWidget, str]] | None = None
    candidates: list[QWidget | QAction] = []
    for root in roots:
        for widget in walk_widgets(root):
            if class_name is not None and type(widget).__name__ != class_name:
                continue
            if object_name is not None and widget.objectName() != object_name:
                continue
            if text is not None:
                widget_text = text_of(widget)
                if widget_text != text:
                    continue
            if title is not None and title_of(widget) != title:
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
                    buddy_map = build_buddy_label_map(roots)
                if buddy_label(buddy_map, widget) != label_text:
                    continue
            if extended and not record_matches_selector(live_record(widget), extended):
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
                if extended and not record_matches_selector(action_record(action), extended):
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
    `widget_summary` 形式（diagnostics の `candidates` に出す前提）。
    """
    if not candidates:
        return None, {
            "reason": "no_match",
            "selector": selector,
            "searched_roots": [widget_summary(r) for r in roots],
        }

    records = [widget_summary(c) for c in candidates]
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
