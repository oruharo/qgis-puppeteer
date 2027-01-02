"""Web-first assertions（Playwright 流の retry 内蔵 assertion）。

ADR-0002 §12 で計画されていた `expect(locator).to_*` を提供する。
通常の `assert locator.is_visible()` は 1-shot で flaky だが、
``expect(locator).to_be_visible()`` は内部で poll して条件を満たすまで待つ
（既定 5s × 250ms 間隔、`Locator.auto-wait` と同じ周期）。

## 提供メソッド

| メソッド | 用途 |
|---|---|
| `to_be_visible()` / `to_be_hidden()` | 表示状態 |
| `to_be_enabled()` / `to_be_disabled()` | 操作可能状態（disabled も widget があることを要る） |
| `to_have_text(expected)` | `get_text()` が完全一致 |
| `to_contain_text(substring)` | `get_text()` に部分一致 |
| `to_have_value(expected)` | `get_value()` が一致 |
| `to_be_checked()` / `not_.to_be_checked()` | check 状態（`cell=` で表・ツリーの行） |

## not_ プロパティ

`expect(loc).not_.to_be_visible()` で否定形（=「非表示になるまで待つ」）。
内部で polling 条件を反転する。

## strict mode との関係

selector が複数マッチする場合、`Locator._wait_actionable` 同様に
:class:`SelectorAmbiguousError` を上げて即時 abort する（poll を続けても
候補数は減らないため）。

## タイムアウト

各メソッドは ``timeout_s`` で個別指定可能。未指定なら ``expect()`` 生成時の
既定値（5.0 秒）。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from qgis_puppeteer.client import NotConnectedError, RequestError
from qgis_puppeteer.protocol import error_code_value
from qgis_puppeteer.selector_match import InvalidSelectorError
from qgis_puppeteer.waiting import evaluate_check, node_checked, node_value

from pytest_qgis_puppeteer.automation_client import WidgetOperationError
from pytest_qgis_puppeteer.locator import (
    SelectorAmbiguousError,
    _diagnostics_reason,
)

if TYPE_CHECKING:
    from pytest_qgis_puppeteer.locator import Locator

logger = logging.getLogger("pytest_qgis_puppeteer.expect")

# Locator と揃える（ADR-0002 §8.3 推奨値）
_DEFAULT_TIMEOUT_S = 5.0
_DEFAULT_POLL_INTERVAL_S = 0.25


# QGIS の答えを待つ、最短の秒数。``timeout_s`` が短くても、忙しいだけの QGIS の答えは待つ
_MIN_ANSWER_S = 5.0

_QGIS_GONE = ("instance_lost", "instance_disconnected", "instance_not_found")


def _error_code(exc: BaseException) -> str | None:
    return error_code_value(exc.code) if isinstance(exc, RequestError) else None


class _LocatorAssertions:
    """`expect(locator)` から返される assertion ハンドル。

    各 `to_*` メソッドは内部で poll を回し、条件を満たすまで待つ。timeout 時は
    ``AssertionError``、selector 多重マッチ時は :class:`SelectorAmbiguousError`。
    """

    def __init__(
        self,
        locator: Locator,
        *,
        timeout_s: float = _DEFAULT_TIMEOUT_S,
        poll_interval_s: float = _DEFAULT_POLL_INTERVAL_S,
        negated: bool = False,
    ) -> None:
        self._locator = locator
        self._timeout_s = timeout_s
        self._poll_interval_s = poll_interval_s
        self._negated = negated

    @property
    def not_(self) -> _LocatorAssertions:
        """否定形の assertion ハンドルを返す。

        例: ``expect(loc).not_.to_be_visible()`` → 非表示になるまで poll。
        """
        return _LocatorAssertions(
            self._locator,
            timeout_s=self._timeout_s,
            poll_interval_s=self._poll_interval_s,
            negated=not self._negated,
        )

    # ------------------------------------------------------------
    # 状態系（actionability check 経由）
    # ------------------------------------------------------------

    def to_be_visible(self, *, timeout_s: float | None = None) -> None:
        """widget が visible になるまで poll。"""
        self._poll_actionability("visible", True, "to_be_visible", timeout_s)

    def to_be_hidden(self, *, timeout_s: float | None = None) -> None:
        """widget が visible でなくなるまで poll（消えてもよい）。"""
        self._poll_actionability("visible", False, "to_be_hidden", timeout_s)

    def to_be_enabled(self, *, timeout_s: float | None = None) -> None:
        """widget が enabled になるまで poll。

        ``not_.to_be_enabled()`` は ``to_be_disabled()`` と同じく widget があることも要る。
        """
        self._poll_actionability("enabled", True, "to_be_enabled", timeout_s)

    def to_be_disabled(self, *, timeout_s: float | None = None) -> None:
        """widget があって disabled になるまで poll（見つからなければ満たさない）。"""
        self._poll_actionability("enabled", False, "to_be_disabled", timeout_s)

    # ------------------------------------------------------------
    # 値系（snapshot 経由）
    # ------------------------------------------------------------

    def to_have_text(self, expected: str, *, timeout_s: float | None = None) -> None:
        """``locator.get_text()`` が ``expected`` と完全一致するまで poll。"""
        self._poll_value(
            _node_text,
            lambda v: v == expected,
            "to_have_text",
            expected,
            timeout_s,
        )

    def to_contain_text(self, substring: str, *, timeout_s: float | None = None) -> None:
        """``locator.get_text()`` が ``substring`` を含むまで poll。"""
        self._poll_value(
            _node_text,
            lambda v: isinstance(v, str) and substring in v,
            "to_contain_text",
            substring,
            timeout_s,
        )

    def to_have_value(self, expected: Any, *, timeout_s: float | None = None) -> None:
        """``locator.get_value()`` が ``expected`` と一致するまで poll。"""
        self._poll_value(
            node_value,
            lambda v: v == expected,
            "to_have_value",
            expected,
            timeout_s,
        )

    def to_be_checked(
        self, *, timeout_s: float | None = None, cell: dict[str, Any] | int | None = None
    ) -> None:
        """widget のチェックが付くまで poll。``not_`` は外れるまで。

        チェックの状態を持たない部品（ラベル、チェックできないボタンや枠など）は、
        どちらの形も満たさない（別の部品に当たったときに、すぐ通らないように）。

        ``cell`` を渡すと、表・ツリー・リストのその行のチェックを見る（``cell`` の形は
        ``Locator.click`` と同じ）。``"checked"`` で満たし、``not_`` は ``"unchecked"`` /
        ``"partial"`` で満たす。行が見つからない間と、チェックの無いセルは、どちらの形も
        満たさない（selector や ``cell`` の書き間違いですぐ通らないように）。
        """
        if cell is not None:
            self._poll_cell_check(cell, timeout_s)
            return
        self._poll_value(
            node_checked,
            lambda v: v,  # チェックの状態が無ければ None のまま
            "to_be_checked",
            True,
            timeout_s,
            unknown_note="the widget has no check state",
        )

    def to_have_row_count(self, count: int, *, timeout_s: float | None = None) -> None:
        """表・ツリー・リストの行の数が ``count`` になるまで poll（#36）。

        snapshot の ``row_count``（全体の行の数。100 行の上限は効かない）で見る。
        ツリーは一番上の段の行の数。
        """
        self._poll_value(
            lambda node: node.get("row_count"),
            lambda v: v == count,
            "to_have_row_count",
            count,
            timeout_s,
        )

    def to_have_count(self, count: int, *, timeout_s: float | None = None) -> None:
        """selector に当たる**見えている** widget の数が ``count`` になるまで poll（#35）。

        ``to_have_count(0)`` で「1 つも無い」（窓が全部閉じた、など）を待てる。ほかの
        ``to_*`` と違い、複数に当たる selector でもよい（数えるのが目的なので）。
        ``index`` は無視する。閉じたがまだ消えていない窓のような、見えていない widget は
        数えない（数えるなら ``attr={"visible": False}`` などで明示する）。待たずに今の数を
        読むなら ``locator.count()``（#41。これを繰り返し呼ぶ）。
        """
        effective_timeout = self._timeout_s if timeout_s is None else float(timeout_s)
        deadline = time.monotonic() + effective_timeout
        last = -1

        def fail(note: str | None) -> None:
            self._raise_assertion(
                "to_have_count", count, {"last_count": last}, effective_timeout, note=note
            )

        while True:
            last = self._ask(lambda wait: self._locator._count(timeout_s=wait), deadline, fail)
            if (last == count) != self._negated:
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(self._poll_interval_s)
        fail(None)

    # ------------------------------------------------------------
    # 内部: polling
    # ------------------------------------------------------------

    def _poll_actionability(
        self,
        field: str,
        expected: bool,
        name: str,
        timeout_s: float | None,
    ) -> None:
        """`check_actionability` の特定 bool フィールド (visible / enabled) を poll。

        見つからない widget は ``visible`` も ``enabled`` も False で返る。「見えない」
        （``to_be_hidden`` / ``not_.to_be_visible``）は無くても満たすが、「無効」
        （``to_be_disabled`` / ``not_.to_be_enabled``）は widget があることも要る
        （Playwright の ``toBeDisabled`` と同じ）。でないと selector の書き間違いでも
        すぐ通ってしまう。「見えない」も、探す場所（モーダル・アクティブな窓）が
        無かっただけで、ほかの見えている窓に当たるなら満たさない。
        """
        effective_timeout = self._timeout_s if timeout_s is None else float(timeout_s)
        deadline = time.monotonic() + effective_timeout
        last_check: dict[str, Any] = {}
        # 待つ値。negated なら反転する
        wanted = expected != self._negated
        needs_widget = not wanted and field != "visible"

        def no_answer(note: str) -> None:
            self._raise_assertion(name, expected, last_check, effective_timeout, note=note)

        while True:
            last_check = self._ask(
                lambda wait: self._locator._check_actionability(timeout_s=wait),
                deadline,
                no_answer,
            )
            self._abort_if_ambiguous(last_check)
            if field == "visible" and not wanted:
                met = evaluate_check("hidden", last_check)
            else:
                met = bool(last_check.get(field, False)) == wanted
            if met and (not needs_widget or last_check.get("exists")):
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(self._poll_interval_s)

        note = None
        if needs_widget and not last_check.get("exists"):
            note = "no widget matched the selector, and this assertion needs one to exist"
        elif not wanted and (last_check.get("diagnostics") or {}).get("matches_elsewhere"):
            note = (
                "only the front window is searched by default, and another visible window still "
                "has a match (see diagnostics.elsewhere); add scope or root_object_name"
            )
        self._raise_assertion(name, expected, last_check, effective_timeout, note=note)

    def _poll_value(
        self,
        read: Callable[[dict[str, Any]], Any],
        condition: Callable[[Any], bool | None],
        name: str,
        expected: Any,
        timeout_s: float | None,
        *,
        unknown_note: str | None = None,
    ) -> None:
        """snapshot の node から ``read`` で読んだ値を ``condition`` で poll する。

        ``condition`` が None を返したら（値が無くて決められない）、否定形も含めて
        満たさない。そのまま時間切れになったら ``unknown_note`` を理由に添える。

        widget が snapshot に見つからない間は、否定形（``not_.to_have_text`` など）も
        含めて満たさない（Playwright と同じ）。見つからないと値は None になり、
        「値が違う」と区別できないため、否定形が selector の書き間違いでもすぐ
        通ってしまう。

        ambiguous の即時 abort のために `check_actionability` も毎回呼ぶ — ただし
        snapshot 経由の getter とは別経路なので、snapshot 側が ambiguous で None
        を返してもまだ「未存在」と区別できないため、actionability check で
        ambiguous を検出して early-fail する設計にする。
        """
        effective_timeout = self._timeout_s if timeout_s is None else float(timeout_s)
        deadline = time.monotonic() + effective_timeout
        last_value: Any = None
        last_check: dict[str, Any] = {}
        found = False
        read_error: Exception | None = None

        def fail(note: str | None) -> None:
            self._raise_assertion(
                name,
                expected,
                {"found": found, "last_value": last_value, "actionability": last_check},
                effective_timeout,
                note=note,
            )

        while True:
            # ambiguous の早期検出
            last_check = self._ask(
                lambda wait: self._locator._check_actionability(timeout_s=wait), deadline, fail
            )
            self._abort_if_ambiguous(last_check)

            read_error = None
            try:
                node = self._ask(
                    lambda wait: self._locator._snapshot(timeout_s=wait), deadline, fail
                )
            except (InvalidSelectorError, AssertionError, NotConnectedError):
                # 待っても変わらない：selector の誤り（#38 の LiveOnlySelectorError も）、
                # QGIS が答えない、Hub と切れた
                raise
            except Exception as exc:  # noqa: BLE001 — snapshot は client.snapshot_ui を通る
                if _error_code(exc) in _QGIS_GONE:
                    raise  # 「見つからない」ではなく、QGIS が居ない
                logger.debug("snapshot raised in expect poll: %s", exc)
                read_error = exc
                node = None
            found = node is not None
            last_value = read(node) if node is not None else None

            met = condition(last_value) if found else None
            if met is not None and met != self._negated:
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(self._poll_interval_s)

        note = None
        if read_error is not None:
            note = f"the UI snapshot failed: {read_error}"
        elif not found:
            note = "no widget matched the selector in the UI snapshot"
        elif met is None:
            note = unknown_note
        fail(note)

    def _poll_cell_check(self, cell: dict[str, Any] | int, timeout_s: float | None) -> None:
        """``cell`` の行のチェックの状態（``qgis_read_rows`` の ``cell``）を poll する。"""
        effective_timeout = self._timeout_s if timeout_s is None else float(timeout_s)
        deadline = time.monotonic() + effective_timeout
        locator = self._locator
        last: dict[str, Any] = {}

        def no_answer(note: str) -> None:
            self._raise_assertion(
                "to_be_checked", {"cell": cell}, {"last": last}, effective_timeout, note=note
            )

        while True:
            check = self._ask(
                lambda wait: locator._check_actionability(timeout_s=wait), deadline, no_answer
            )
            self._abort_if_ambiguous(check)
            if check.get("exists"):
                try:
                    last = self._ask(
                        lambda wait: locator._client.read_cell(
                            locator._effective_selector(),
                            cell,
                            role="check",
                            instance=locator._instance,
                            timeout_s=wait,
                        ),
                        deadline,
                        no_answer,
                    )
                except WidgetOperationError as exc:
                    last = exc.result  # 行がまだ無い・読めない間は待つ
            else:
                last = {"success": False, "error": "widget_not_found"}
            state = last.get("value") if last.get("success") else None
            if state is not None and (state == "checked") != self._negated:
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(self._poll_interval_s)
        note = None
        if not last.get("success"):
            note = f"the cell was not read: {last.get('error')}"
        elif last.get("value") is None:
            note = "the cell has no check box"
        self._raise_assertion(
            "to_be_checked", {"cell": cell}, {"last": last}, effective_timeout, note=note
        )

    def _ask(
        self, call: Callable[[float], Any], deadline: float, no_answer: Callable[[str], None]
    ) -> Any:
        """``call`` を、残りの時間（少なくとも ``_MIN_ANSWER_S`` 秒）だけ待って呼ぶ。

        client の既定の 30 秒で待つと、固まった QGIS では ``timeout_s`` が短くても長く
        待つ。答えが無ければ ``no_answer`` を呼ぶ（``AssertionError`` を上げる）。
        """
        wait = max(deadline - time.monotonic(), _MIN_ANSWER_S)
        try:
            return call(wait)
        except RequestError as exc:
            if _error_code(exc) != "instance_timeout":
                raise
            no_answer(
                f"QGIS did not answer within {wait:.1f}s, so it is busy or hung; "
                "raise timeout_s if it only needs more time"
            )
            raise  # no_answer は必ず例外を上げる

    def _abort_if_ambiguous(self, check_result: dict[str, Any]) -> None:
        if _diagnostics_reason(check_result) != "selector_ambiguous":
            return
        diag = check_result.get("diagnostics", {})
        match_count = diag.get("match_count")
        candidates = diag.get("candidates", [])
        preview = ", ".join(
            f"{c.get('class')}(objectName={c.get('object_name')!r})" for c in candidates[:3]
        )
        raise SelectorAmbiguousError(
            f"Selector {self._locator._selector!r} matched {match_count} widgets. "
            f"Top candidates: [{preview}]. expect() requires a unique match.",
            last_check=check_result,
        )

    def _raise_assertion(
        self,
        name: str,
        expected: Any,
        last: dict[str, Any],
        timeout_s: float,
        *,
        note: str | None = None,
    ) -> None:
        not_str = "not_." if self._negated else ""
        reason = f" ({note})" if note else ""
        raise AssertionError(
            f"expect({self._locator._selector!r}).{not_str}{name}("
            f"{expected!r}): timed out after {timeout_s}s{reason}. last={last!r}"
        )


def _node_text(node: dict[str, Any]) -> str | None:
    """``Locator.get_text()`` と同じく、node の ``text`` を読む（文字でなければ None）。"""
    text = node.get("text")
    return text if isinstance(text, str) else None


def expect(
    locator: Locator,
    *,
    timeout_s: float = _DEFAULT_TIMEOUT_S,
    poll_interval_s: float = _DEFAULT_POLL_INTERVAL_S,
) -> _LocatorAssertions:
    """Playwright 流の web-first assertion handle を生成する。

    Args:
        locator: 対象 :class:`pytest_qgis_puppeteer.locator.Locator`。
        timeout_s: assertion の既定 timeout（秒）。各 ``to_*`` で個別 override 可。
        poll_interval_s: poll 間隔（秒）。

    Returns:
        :class:`_LocatorAssertions` — ``to_be_visible`` 等のメソッドを生やす。

    Example:
        >>> expect(qgis.locator({"object_name": "status"})).to_have_text("OK")
        >>> expect(qgis.locator({"object_name": "spinner"})).not_.to_be_visible()
    """
    return _LocatorAssertions(
        locator,
        timeout_s=timeout_s,
        poll_interval_s=poll_interval_s,
    )
