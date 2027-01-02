"""待ち合わせの条件の判定（Qt 非依存の純粋関数、ADR-0009 D1）。

``qgis_inspect_widget`` の結果（state）から、知りたいことを :func:`read` で読む。MCP の
``qgis_wait_for`` と pytest の ``expect`` / Locator が、同じ読み方をする。くり返して
呼ぶ側（待つ間隔・時間切れ）はここに持たない。

:func:`read` は、決められないときに :data:`UNKNOWN` を返す。「決められない」を「無い」と
みなさないため、その間は条件もその否定形も満たさない：

| ``status`` | ``visible`` | ``count`` | ほか |
|---|---|---|---|
| ``found`` | 見えているか | 見えている数 | 部品にある値。無ければ UNKNOWN |
| ``not_found`` | False | 0 | UNKNOWN |
| ``elsewhere`` | UNKNOWN | ほかの窓の数 | UNKNOWN |
| ``ambiguous`` | UNKNOWN（見えているものが 0 なら False） | 数。親が曖昧なら UNKNOWN | UNKNOWN |

``found`` でも、見えていないうえに、ほかの見えている窓にもあるなら ``visible`` は UNKNOWN。

条件（``until``）と pytest の書き方：visible / hidden は ``to_be_visible`` /
``to_be_hidden``、enabled / disabled は ``to_be_enabled`` / ``to_be_disabled``、actionable と
editable は操作の自動の待ち、count は ``to_have_count``、text / text_contains / value /
checked / unchecked / row_count は ``to_have_text`` など。modal / modal_closed / popup /
popup_closed は snapshot の ``active_modal`` / ``active_popup`` で決める（``wait_for_modal``
など）。

selector の書き間違いは、どの条件も待たずに断る（:func:`validate`、QGIS 側が見つけた
ものは :func:`raise_if_invalid`）。
"""

from __future__ import annotations

from typing import Any, Literal

from qgis_puppeteer.selector_match import (
    InvalidSelectorError,
    label_forms,
    selector_problem,
)

WaitUntil = Literal[
    "visible",
    "hidden",
    "enabled",
    "disabled",
    "actionable",
    "editable",
    "count",
    "text",
    "text_contains",
    "value",
    "checked",
    "unchecked",
    "row_count",
    "modal",
    "modal_closed",
    "popup",
    "popup_closed",
]

UNKNOWN: Any = object()
"""決められない（:func:`read`）。"""

RETRYABLE_ERRORS: frozenset[str] = frozenset(
    {
        "widget_not_visible",
        "widget_covered",
        "point_covered",
        "widget_disabled",
        "widget_readonly",
        "row_hidden",
        "cell_disabled",
        "item_disabled",
        "item_hidden",
    }
)
"""操作が断られた理由のうち、待てば直るもの（ADR-0007 D2.5）。

見えない・モーダルに覆われている・押す点に別の部品が重なっている・無効・読み取り専用、
と、行が隠れている・セルが無効。ほとんどは操作の前に断るので、何も変わっていない。
Locator はこの理由なら時間切れまで試し直す。ただし、打っている途中でモーダルが開いた
（``keys_sent`` 付き）など、途中まで実行してから断られたものは試し直さない。
ほかの理由（値の形・候補に無い・読み直して違う など）は待っても直らないので、すぐ失敗にする。
"""

WINDOW_CONDITIONS: frozenset[str] = frozenset({"modal", "modal_closed", "popup", "popup_closed"})
"""snapshot の ``active_modal`` / ``active_popup`` で決まる条件。selector は使わない。"""

NEEDS_EXPECTED: frozenset[str] = frozenset({"count", "text", "text_contains", "value", "row_count"})
"""``expected`` が要る条件。"""


def validate(
    until: str, selector: dict[str, Any] | None, expected: Any, title_contains: str | None
) -> str | None:
    """引数の組み合わせが通らなければ、その理由を返す（通れば None）。"""
    if until in WINDOW_CONDITIONS:
        if selector is not None:
            return f"until={until!r} waits for the window itself and takes no selector"
        if expected is not None:
            return f"until={until!r} takes no expected; use title_contains to pick the window"
        if title_contains is not None and until in ("modal_closed", "popup_closed"):
            return f"until={until!r} waits for whatever is open to close; drop title_contains"
        return None
    if selector is None:
        return f"until={until!r} needs a selector"
    problem = selector_problem(selector)
    if problem is not None:
        return problem
    if title_contains is not None:
        return "title_contains is only for until='modal' / 'popup'"
    if until in NEEDS_EXPECTED and expected is None:
        return f"until={until!r} needs expected"
    if until not in NEEDS_EXPECTED and expected is not None:
        return f"until={until!r} takes no expected"
    if until in ("count", "row_count") and (
        isinstance(expected, bool) or not isinstance(expected, int) or expected < 0
    ):
        return f"until={until!r} needs a whole number of 0 or more as expected"
    if until in ("text", "text_contains") and not isinstance(expected, str):
        return f"until={until!r} needs a string as expected"
    return None


def raise_if_invalid(state: dict[str, Any]) -> None:
    """QGIS 側が selector の書き間違いで断った結果なら :class:`InvalidSelectorError`。"""
    if state.get("error") == "invalid_selector":
        raise InvalidSelectorError(str(state.get("message") or "invalid selector"))


def read(state: dict[str, Any], what: str) -> Any:
    """``qgis_inspect_widget`` の結果から 1 つ読む。決められなければ :data:`UNKNOWN`。

    Args:
        what: ``visible`` / ``count`` / ``enabled`` / ``actionable`` / ``editable`` /
            ``value`` / ``text`` / ``checked`` / ``row_count``

    Raises:
        InvalidSelectorError: QGIS 側が selector の書き間違いで断った。
    """
    raise_if_invalid(state)
    status = state.get("status")
    if what == "count":
        count = state.get("count")
        return UNKNOWN if count is None else count
    if status != "found":
        return False if what == "visible" and state.get("count") == 0 else UNKNOWN
    if what == "visible" and not state.get("visible") and "elsewhere" in _diagnostics(state):
        return UNKNOWN
    return state.get(what, UNKNOWN)


def undecided_by_ambiguity(state: dict[str, Any], what: str) -> bool:
    """selector が複数に当たったせいで、``what`` を決められないか。"""
    return state.get("status") == "ambiguous" and read(state, what) is UNKNOWN


def _diagnostics(state: dict[str, Any]) -> dict[str, Any]:
    diagnostics = state.get("diagnostics")
    return diagnostics if isinstance(diagnostics, dict) else {}


def why_unknown(state: dict[str, Any], what: str) -> str | None:
    """``what`` を決められない理由の文。決められれば None。"""
    if read(state, what) is not UNKNOWN:
        return None
    status = state.get("status")
    if status == "not_found":
        return "no widget matched the selector"
    if status == "ambiguous":
        return "the selector, or the parent or window it names, matched several widgets"
    if status == "elsewhere" or what == "visible":
        return (
            "only the front window is searched by default, and another visible window has a "
            "match (see diagnostics.elsewhere); add scope or root_object_name"
        )
    if state.get("masked"):
        return f"the widget hides what it holds (a password field), so its {what} is not read"
    return f"the widget has no {what}"


def ambiguity(state: dict[str, Any]) -> dict[str, Any]:
    """曖昧だった selector（親や窓の指定なら、その段）の数と候補。"""
    place = _diagnostics(state)
    while isinstance(place.get("step_diagnostics"), dict):
        place = place["step_diagnostics"]
    return {"match_count": place.get("match_count"), "candidates": place.get("candidates") or []}


_FACTS = {
    "hidden": "visible",
    "disabled": "enabled",
    "unchecked": "checked",
    "text_contains": "text",
}


def fact_of(until: str) -> str:
    """selector を使う条件 ``until`` が、:func:`read` で読むもの。"""
    return _FACTS.get(until, until)


def evaluate(until: str, state: dict[str, Any], expected: Any = None) -> bool:
    """selector を使う条件を、``qgis_inspect_widget`` の結果で決める。"""
    if until in WINDOW_CONDITIONS:
        raise ValueError(f"not a widget condition: {until!r}")
    seen = read(state, fact_of(until))
    if seen is UNKNOWN:
        return False
    if until in ("hidden", "disabled", "unchecked"):
        return seen is False
    if until == "text_contains":
        return expected in seen
    if until in NEEDS_EXPECTED:
        return bool(seen == expected)
    if until == "editable":
        return bool(seen and state.get("actionable"))
    return seen is True


def read_window(until: str, snapshot: dict[str, Any]) -> dict[str, Any] | None:
    """:data:`WINDOW_CONDITIONS` の条件が見る窓（``active_modal`` / ``active_popup``）。"""
    key = "active_modal" if until.startswith("modal") else "active_popup"
    window = snapshot.get(key)
    return window if isinstance(window, dict) else None


def evaluate_window(until: str, window: dict[str, Any] | None, title_contains: str | None) -> bool:
    """:data:`WINDOW_CONDITIONS` の条件を、:func:`read_window` で読んだ窓で決める。

    モーダルの題名は部分一致（pytest の ``wait_for_modal``）。ポップアップの題名は
    ``&`` のニーモニックを除いた形でも比べる（``wait_for_popup``）。
    """
    if until in ("modal_closed", "popup_closed"):
        return window is None
    if window is None:
        return False
    if title_contains is None:
        return True
    title = window.get("title") or ""
    if until == "modal":
        return title_contains in title
    return any(title_contains in form for form in label_forms(title))


def window_summary(window: dict[str, Any] | None) -> dict[str, Any] | None:
    """結果に添える窓の要約。子の widget の木は省く（要るなら qgis_snapshot_ui）。

    ポップアップのメニューの項目（``menu_items``）は、次に選ぶ項目を決める材料なので残す。
    """
    if window is None:
        return None
    return {k: v for k, v in window.items() if k != "children"}
