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

selector（か、その親・窓の指定）が複数の見えている widget に当たる間は、どの条件も満たさずに
待つ（前の窓が閉じきる前に次の窓が開くと、一時的に 2 つ見えるため）。期限まで決まらなければ
:class:`SelectorAmbiguousError`。

## 決められないとき

widget が無い、値の無い部品、ほかの窓にある、といった「決められない」間は、``not_`` も
含めて満たさない（`qgis_puppeteer.waiting.read`）。「見えない」だけは、無くても満たす。

## タイムアウト

各メソッドは ``timeout_s`` で個別指定可能。未指定なら ``expect()`` 生成時の
既定値（5.0 秒）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from qgis_puppeteer.client import RequestError
from qgis_puppeteer.deadline import Deadline
from qgis_puppeteer.protocol import error_code_value
from qgis_puppeteer.waiting import UNKNOWN, read, undecided_by_ambiguity, why_unknown

from pytest_qgis_puppeteer._asking import NoAnswerError, ambiguous_error, ask
from pytest_qgis_puppeteer.automation_client import WidgetOperationError

if TYPE_CHECKING:
    from pytest_qgis_puppeteer.locator import Locator

logger = logging.getLogger("pytest_qgis_puppeteer.expect")

# Locator と揃える（ADR-0002 §8.3 推奨値）
_DEFAULT_TIMEOUT_S = 5.0
_DEFAULT_POLL_INTERVAL_S = 0.25


# 部品を読んでいる間に消えた、など。次に確かめれば読めることがある
_WORTH_ANOTHER_LOOK = "worker_execution_error"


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
    # 状態系
    # ------------------------------------------------------------

    def to_be_visible(self, *, timeout_s: float | None = None) -> None:
        """widget が visible になるまで poll。"""
        self._poll("visible", lambda v: v is True, "to_be_visible", True, timeout_s)

    def to_be_hidden(self, *, timeout_s: float | None = None) -> None:
        """widget が visible でなくなるまで poll（消えてもよい）。"""
        self._poll("visible", lambda v: v is False, "to_be_hidden", True, timeout_s)

    def to_be_enabled(self, *, timeout_s: float | None = None) -> None:
        """widget が enabled になるまで poll。

        ``not_.to_be_enabled()`` は ``to_be_disabled()`` と同じく widget があることも要る。
        """
        self._poll("enabled", lambda v: v is True, "to_be_enabled", True, timeout_s)

    def to_be_disabled(self, *, timeout_s: float | None = None) -> None:
        """widget があって disabled になるまで poll（見つからなければ満たさない）。"""
        self._poll("enabled", lambda v: v is False, "to_be_disabled", True, timeout_s)

    # ------------------------------------------------------------
    # 値系
    # ------------------------------------------------------------

    def to_have_text(self, expected: str, *, timeout_s: float | None = None) -> None:
        """``locator.get_text()`` が ``expected`` と完全一致するまで poll。"""
        self._poll(
            "text",
            lambda v: v == expected,
            "to_have_text",
            expected,
            timeout_s,
        )

    def to_contain_text(self, substring: str, *, timeout_s: float | None = None) -> None:
        """``locator.get_text()`` が ``substring`` を含むまで poll。"""
        self._poll(
            "text",
            lambda v: isinstance(v, str) and substring in v,
            "to_contain_text",
            substring,
            timeout_s,
        )

    def to_have_value(self, expected: Any, *, timeout_s: float | None = None) -> None:
        """``locator.get_value()`` が ``expected`` と一致するまで poll。"""
        self._poll(
            "value",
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
        self._poll("checked", lambda v: v is True, "to_be_checked", True, timeout_s)

    def to_have_row_count(self, count: int, *, timeout_s: float | None = None) -> None:
        """表・ツリー・リストの行の数が ``count`` になるまで poll（#36）。

        全体の行の数を見る（snapshot の 100 行の上限は効かない）。
        ツリーは一番上の段の行の数。
        """
        self._poll("row_count", lambda v: v == count, "to_have_row_count", count, timeout_s)

    def to_have_count(self, count: int, *, timeout_s: float | None = None) -> None:
        """selector に当たる**見えている** widget の数が ``count`` になるまで poll（#35）。

        ``to_have_count(0)`` で「1 つも無い」（窓が全部閉じた、など）を待てる。ほかの
        ``to_*`` と違い、複数に当たる selector でもよい（数えるのが目的なので）。
        ``index`` は無視する。閉じたがまだ消えていない窓のような、見えていない widget は
        数えない（数えるなら ``attr={"visible": False}`` などで明示する）。待たずに今の数を
        読むなら ``locator.count()``（#41。これを繰り返し呼ぶ）。
        """
        self._poll("count", lambda v: v == count, "to_have_count", count, timeout_s)

    # ------------------------------------------------------------
    # 内部: polling
    # ------------------------------------------------------------

    def _poll(
        self,
        what: str,
        condition: Callable[[Any], bool],
        name: str,
        expected: Any,
        timeout_s: float | None,
    ) -> None:
        """widget の ``what``（:func:`qgis_puppeteer.waiting.read`）が条件を満たすまで poll。

        決められない間（UNKNOWN）は、否定形も含めて満たさない。見つからないのを「値が違う」
        「無効」とみなすと、selector の書き間違いでもすぐ通ってしまう。
        """
        effective_timeout = self._timeout_s if timeout_s is None else float(timeout_s)
        deadline = Deadline(effective_timeout)
        last: dict[str, Any] = {}
        read_error: RequestError | None = None

        def fail(note: str | None) -> None:
            self._raise_assertion(name, expected, last, effective_timeout, note=note)

        for _ in deadline.polls(self._poll_interval_s):
            read_error = None
            try:
                last = self._ask(
                    lambda wait: self._locator._inspect(timeout_s=wait), deadline, fail
                )
            except RequestError as exc:
                if _error_code(exc) != _WORTH_ANOTHER_LOOK:
                    raise  # QGIS が居ない、など。待っても変わらない
                logger.debug("the widget could not be read in expect poll: %s", exc)
                read_error = exc
                continue
            seen = read(last, what)
            if seen is not UNKNOWN and condition(seen) != self._negated:
                return

        if read_error is not None:
            fail(f"the widget could not be read: {read_error}")
        if undecided_by_ambiguity(last, what):
            raise ambiguous_error(self._locator._effective_selector(), last)
        fail(why_unknown(last, what))

    def _poll_cell_check(self, cell: dict[str, Any] | int, timeout_s: float | None) -> None:
        """``cell`` の行のチェックの状態（``qgis_read_rows`` の ``cell``）を poll する。"""
        effective_timeout = self._timeout_s if timeout_s is None else float(timeout_s)
        deadline = Deadline(effective_timeout)
        locator = self._locator
        last: dict[str, Any] = {}

        def no_answer(note: str) -> None:
            self._raise_assertion(
                "to_be_checked", {"cell": cell}, {"last": last}, effective_timeout, note=note
            )

        for _ in deadline.polls(self._poll_interval_s):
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
                last = exc.result  # 部品や行がまだ無い・読めない・複数に当たる間は待つ
            state = last.get("value") if last.get("success") else None
            if state is not None and (state == "checked") != self._negated:
                return
        if last.get("error") == "selector_ambiguous":
            raise ambiguous_error(locator._effective_selector(), last["details"])
        note = None
        if not last.get("success"):
            note = f"the cell was not read: {last.get('message')}"
        elif last.get("value") is None:
            note = "the cell has no check box"
        self._raise_assertion(
            "to_be_checked", {"cell": cell}, {"last": last}, effective_timeout, note=note
        )

    def _ask(
        self, call: Callable[[float], Any], deadline: Deadline, no_answer: Callable[[str], None]
    ) -> Any:
        """``call`` を、残りの時間だけ待って呼ぶ。

        client の既定の 30 秒で待つと、固まった QGIS では ``timeout_s`` が短くても長く
        待つ。答えが無ければ ``no_answer`` を呼ぶ（``AssertionError`` を上げる）。
        """
        try:
            return ask(call, deadline)
        except NoAnswerError as exc:
            no_answer(str(exc))
            raise  # no_answer は必ず例外を上げる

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
