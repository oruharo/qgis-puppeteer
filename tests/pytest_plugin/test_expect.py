"""ADR-0002 §12 web-first assertions の単体テスト。

`expect(locator).to_*` が:
- 条件を満たすまで poll し、満たせば return
- timeout で AssertionError
- ambiguous のまま期限になれば SelectorAmbiguousError
- not_ で否定形が逆の挙動
を検証する。Worker / QGIS は使わず、フェイク client で振る舞いを差し込む。
"""

# pyright: reportArgumentType=false
# client の代わりに、使うメソッドだけのフェイクを渡すため

from __future__ import annotations

from typing import Any

import pytest
from pytest_qgis_puppeteer import SelectorAmbiguousError, expect
from pytest_qgis_puppeteer.automation_client import WidgetOperationError
from pytest_qgis_puppeteer.locator import Locator
from qgis_puppeteer.errors import failure

# ============================================================
# フェイク client (test_locator.py と同形式)
# ============================================================


class _FakeClient:
    def __init__(self, responses: dict[str, list[Any]]) -> None:
        self._responses = responses
        self.calls: list[tuple[str, dict[str, Any], str | None]] = []

    def _take(self, command: str) -> Any:
        queue = self._responses.get(command)
        if not queue:
            raise AssertionError(f"unexpected call: {command} (no response queued)")
        return queue.pop(0)

    def inspect_widget(
        self,
        selector: dict[str, Any],
        *,
        operation: str | None = None,
        instance: str | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        self.calls.append(("qgis_inspect_widget", {"selector": selector}, instance))
        return self._take("qgis_inspect_widget")

    def read_cell(
        self,
        selector: dict[str, Any],
        cell: Any,
        *,
        role: str | int = "display",
        instance: str | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            ("qgis_read_rows", {"selector": selector, "cell": cell, "role": role}, instance)
        )
        result = self._take("qgis_read_rows")
        if not result.get("success"):
            raise WidgetOperationError("qgis_read_rows", result)
        return result


# ============================================================
# helpers
# ============================================================


def _fake_clock(monkeypatch: pytest.MonkeyPatch, *, step: float) -> None:
    """``sleep`` のたびに ``step`` 秒進む時計。"""
    now = [0.0]

    def sleep(_seconds: float) -> None:
        now[0] += step

    monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", sleep)
    monkeypatch.setattr("qgis_puppeteer.deadline.time.monotonic", lambda: now[0])


def _act_result(*, visible: bool = True, enabled: bool = True, **facts: Any) -> dict[str, Any]:
    return {
        "status": "found",
        "count": 1 if visible else 0,
        "visible": visible,
        "enabled": enabled,
        "actionable": visible and enabled,
        "widget": {"class": "QPushButton", "object_name": "btn"},
        **facts,
    }


def _missing() -> dict[str, Any]:
    diagnostics = {"reason": "no_match"}
    return {"status": "not_found", "count": 0, "actionable": False, "diagnostics": diagnostics}


def _ambiguous_result(count: int | None = 3) -> dict[str, Any]:
    return {
        "status": "ambiguous",
        "count": count,
        "actionable": False,
        "diagnostics": {
            "reason": "selector_ambiguous",
            "match_count": 3,
            "candidates": [
                {"class": "QPushButton", "object_name": "ok"},
                {"class": "QPushButton", "object_name": "cancel"},
            ],
        },
    }


# ============================================================
# to_be_visible / to_be_hidden
# ============================================================


class TestToBeVisible:
    def test_passes_immediately_when_visible(self) -> None:
        client = _FakeClient({"qgis_inspect_widget": [_act_result(visible=True)]})
        loc = Locator(client, {"object_name": "btn"})
        # 例外を上げずに return する
        expect(loc).to_be_visible()

    def test_polls_until_visible(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [
                    _act_result(visible=False),
                    _act_result(visible=False),
                    _act_result(visible=True),
                ]
            }
        )
        loc = Locator(client, {"object_name": "btn"})
        expect(loc).to_be_visible()
        # 3 回 poll した
        assert len(client.calls) == 3

    def test_times_out_when_never_visible(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # deadline を確実に超えさせる
        _fake_clock(monkeypatch, step=0.4)
        client = _FakeClient({"qgis_inspect_widget": [_act_result(visible=False)] * 10})
        loc = Locator(client, {"object_name": "btn"})
        with pytest.raises(AssertionError, match="to_be_visible"):
            expect(loc, timeout_s=1.0).to_be_visible()


class TestToBeHidden:
    def test_passes_when_widget_disappears(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [
                    _act_result(visible=True),
                    _act_result(visible=False),
                ]
            }
        )
        loc = Locator(client, {"object_name": "spinner"})
        expect(loc).to_be_hidden()


# ============================================================
# to_be_enabled / to_be_disabled
# ============================================================


class TestEnabledDisabled:
    def test_to_be_enabled_polls(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [
                    _act_result(enabled=False),
                    _act_result(enabled=True),
                ]
            }
        )
        loc = Locator(client, {"object_name": "submit"})
        expect(loc).to_be_enabled()

    def test_to_be_disabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [
                    _act_result(enabled=True),
                    _act_result(enabled=False),
                ]
            }
        )
        loc = Locator(client, {"object_name": "submit"})
        expect(loc).to_be_disabled()

    @pytest.mark.parametrize("negated", [False, True], ids=["to_be_disabled", "not_enabled"])
    def test_disabled_fails_when_no_widget_matches(
        self, monkeypatch: pytest.MonkeyPatch, negated: bool
    ) -> None:
        """見つからない結果も enabled=False。selector の書き間違いで通らないこと。"""
        _fake_clock(monkeypatch, step=0.4)
        client = _FakeClient({"qgis_inspect_widget": [_missing()] * 10})
        loc = Locator(client, {"object_name": "sumbit"})
        assertion = expect(loc, timeout_s=1.0)
        with pytest.raises(AssertionError, match="no widget matched") as excinfo:
            if negated:
                assertion.not_.to_be_enabled()
            else:
                assertion.to_be_disabled()
        assert "'status': 'not_found'" in str(excinfo.value)  # last_check が載る
        assert len(client.calls) > 1  # すぐには諦めず、現れるのを待った

    def test_to_be_disabled_waits_for_the_widget_to_appear(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient({"qgis_inspect_widget": [_missing(), _act_result(enabled=False)]})
        loc = Locator(client, {"object_name": "submit"})
        expect(loc).to_be_disabled()
        assert len(client.calls) == 2

    def test_hidden_still_passes_when_no_widget_matches(self) -> None:
        """「見えない」は無くても満たす（to_be_hidden / not_.to_be_visible は今のまま）。"""
        client = _FakeClient({"qgis_inspect_widget": [_missing()] * 2})
        loc = Locator(client, {"object_name": "spinner"})
        expect(loc).to_be_hidden()
        expect(loc).not_.to_be_visible()

    def test_not_to_be_disabled_waits_for_enabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient({"qgis_inspect_widget": [_missing(), _act_result(enabled=True)]})
        loc = Locator(client, {"object_name": "submit"})
        expect(loc).not_.to_be_disabled()
        assert len(client.calls) == 2


# ============================================================
# to_have_text / to_contain_text
# ============================================================


class TestToHaveText:
    def test_passes_when_text_matches(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [_act_result(text="Logged in")],
            }
        )
        loc = Locator(client, {"object_name": "status"})
        expect(loc).to_have_text("Logged in")

    def test_polls_until_text_changes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [
                    _act_result(text="Loading..."),
                    _act_result(text="Loading..."),
                    _act_result(text="Loading..."),
                    _act_result(text="Done"),
                ],
            }
        )
        loc = Locator(client, {"object_name": "status"})
        expect(loc).to_have_text("Done")

    def test_times_out_with_last_value_in_message(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _fake_clock(monkeypatch, step=0.4)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [_act_result(text="Loading...")] * 5,
            }
        )
        loc = Locator(client, {"object_name": "status"})
        with pytest.raises(AssertionError) as exc_info:
            expect(loc, timeout_s=1.0).to_have_text("Done")
        assert "Loading..." in str(exc_info.value)
        assert "to_have_text" in str(exc_info.value)


class TestToContainText:
    def test_substring_match(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [_act_result(text="12 件 表示中")],
            }
        )
        loc = Locator(client, {"object_name": "status"})
        expect(loc).to_contain_text("件")

    def test_a_missing_widget_does_not_match(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _fake_clock(monkeypatch, step=0.4)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [_missing()] * 5,
            }
        )
        loc = Locator(client, {"object_name": "missing"})
        with pytest.raises(AssertionError):
            expect(loc, timeout_s=1.0).to_contain_text("X")


# ============================================================
# not_ プロパティ
# ============================================================


class TestNegation:
    def test_not_to_be_visible_passes_when_hidden(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient({"qgis_inspect_widget": [_act_result(visible=False)]})
        loc = Locator(client, {"object_name": "spinner"})
        expect(loc).not_.to_be_visible()

    def test_not_to_have_text_passes_when_text_differs(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [_act_result(text="Done")],
            }
        )
        loc = Locator(client, {"object_name": "status"})
        expect(loc).not_.to_have_text("Loading...")

    @pytest.mark.parametrize(
        "assertion",
        [
            lambda e: e.not_.to_have_text("Loading..."),
            lambda e: e.not_.to_contain_text("Loading"),
            lambda e: e.not_.to_have_value(3),
            lambda e: e.not_.to_be_checked(),
            lambda e: e.not_.to_have_row_count(5),
        ],
        ids=["text", "contain_text", "value", "checked", "row_count"],
    )
    def test_value_negations_fail_when_no_widget_matches(
        self, monkeypatch: pytest.MonkeyPatch, assertion: Any
    ) -> None:
        """見つからないと値は None。「値が違う」とみなすと、selector の書き間違いで通る。"""
        _fake_clock(monkeypatch, step=0.4)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [_missing()] * 10,
            }
        )
        loc = Locator(client, {"object_name": "stauts"})
        with pytest.raises(AssertionError, match="no widget matched") as excinfo:
            assertion(expect(loc, timeout_s=1.0))
        assert "'status': 'not_found'" in str(excinfo.value)
        assert len(client.calls) > 1  # すぐには諦めず、現れるのを待った

    def test_value_negation_waits_for_the_widget_to_appear(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [_missing(), _act_result(text="Done")],
            }
        )
        loc = Locator(client, {"object_name": "status"})
        expect(loc).not_.to_have_text("Loading...")
        assert len(client.calls) == 2

    def test_double_not_returns_normal(self) -> None:
        # not_.not_ は元に戻る（純粋プロパティの動作確認）
        client = _FakeClient({"qgis_inspect_widget": [_act_result(visible=True)]})
        loc = Locator(client, {"object_name": "btn"})
        expect_handle = expect(loc).not_.not_
        # not_.not_.to_be_visible() は通常の to_be_visible() と同じ
        expect_handle.to_be_visible()


# ============================================================
# 複数に当たったとき：期限まで待ち、決まらなければ SelectorAmbiguousError
# ============================================================


class TestAmbiguous:
    @pytest.mark.parametrize(
        "assertion",
        [
            lambda e: e.to_be_visible(),
            lambda e: e.to_be_hidden(),
            lambda e: e.not_.to_be_visible(),
            lambda e: e.to_have_text("X"),
            lambda e: e.not_.to_have_text("X"),
        ],
    )
    def test_it_is_named_at_the_deadline(
        self, monkeypatch: pytest.MonkeyPatch, assertion: Any
    ) -> None:
        _fake_clock(monkeypatch, step=0.4)
        client = _FakeClient({"qgis_inspect_widget": [_ambiguous_result()] * 10})
        with pytest.raises(SelectorAmbiguousError, match="matched 3 widgets"):
            assertion(expect(Locator(client, {"class": "QLabel"}), timeout_s=1.0))
        assert len(client.calls) > 1

    def test_an_ambiguity_that_passes_is_waited_out(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _fake_clock(monkeypatch, step=0.4)
        states = [_ambiguous_result(), _act_result(text="Done")]
        client = _FakeClient({"qgis_inspect_widget": states})
        expect(Locator(client, {"class": "QLabel"}), timeout_s=1.0).to_have_text("Done")


# ============================================================
# 個別 timeout
# ============================================================


class TestPerCallTimeout:
    def test_method_timeout_overrides_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # default 5.0、method 上書き 0.1
        _fake_clock(monkeypatch, step=0.06)
        client = _FakeClient({"qgis_inspect_widget": [_act_result(visible=False)] * 5})
        loc = Locator(client, {"object_name": "btn"})
        with pytest.raises(AssertionError):
            expect(loc).to_be_visible(timeout_s=0.1)


# ============================================================
# to_be_checked(cell=...)：表・ツリーの行のチェック
# ============================================================


def _cell(state: str | None) -> dict[str, Any]:
    return {"success": True, "cell": {"row": 0, "column": 0, "path": [1, 0]}, "value": state}


class TestToBeCheckedCell:
    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)

    def test_waits_until_the_row_is_checked(self) -> None:
        client = _FakeClient(
            {
                "qgis_read_rows": [
                    failure("row_not_found"),
                    _cell("unchecked"),
                    _cell("checked"),
                ],
            }
        )
        loc = Locator(client, {"object_name": "layers"})
        expect(loc).to_be_checked(cell={"path": ["roads", "primary"]})
        reads = [c[1] for c in client.calls if c[0] == "qgis_read_rows"]
        assert reads[-1] == {
            "selector": {"object_name": "layers"},
            "cell": {"path": ["roads", "primary"]},
            "role": "check",
        }

    @pytest.mark.parametrize("state", ["unchecked", "partial"])
    def test_not_is_met_by_unchecked_and_partial(self, state: str) -> None:
        client = _FakeClient({"qgis_read_rows": [_cell(state)]})
        expect(Locator(client, {"object_name": "layers"})).not_.to_be_checked(cell=0)

    @pytest.mark.parametrize("negated", [False, True])
    def test_a_cell_without_a_check_box_meets_neither(
        self, monkeypatch: pytest.MonkeyPatch, negated: bool
    ) -> None:
        _fake_clock(monkeypatch, step=10.0)
        client = _FakeClient({"qgis_read_rows": [_cell(None)] * 2})
        assertions = expect(Locator(client, {"object_name": "layers"}))
        if negated:
            assertions = assertions.not_
        with pytest.raises(AssertionError, match="the cell has no check box"):
            assertions.to_be_checked(cell=0, timeout_s=1.0)

    @pytest.mark.parametrize(
        ("error", "raised"),
        [("widget_not_found", AssertionError), ("selector_ambiguous", SelectorAmbiguousError)],
    )
    def test_a_widget_that_cannot_be_read_fails_at_the_deadline(
        self, monkeypatch: pytest.MonkeyPatch, error: str, raised: type[Exception]
    ) -> None:
        _fake_clock(monkeypatch, step=10.0)
        refused = failure(error, diagnostics={"match_count": 2})
        client = _FakeClient({"qgis_read_rows": [refused] * 2})
        layers = Locator(client, {"object_name": "layers"})
        with pytest.raises(raised, match="no widget matches the selector|matched 2 widgets"):
            expect(layers).not_.to_be_checked(cell=0, timeout_s=1.0)
        assert len(client.calls) == 2


# ============================================================
# to_have_count（#35）
# ============================================================


class TestToHaveCount:
    def test_waits_until_the_count_and_does_not_abort_on_several(self) -> None:
        states = [_ambiguous_result(), _act_result(), _missing()]
        client = _FakeClient({"qgis_inspect_widget": states})
        loc = Locator(client, {"scope": "any", "class": "QDialog", "index": 1})
        expect(loc, poll_interval_s=0.0).to_have_count(0, timeout_s=1.0)

    def test_times_out_with_the_last_count(self) -> None:
        client = _FakeClient({"qgis_inspect_widget": [_ambiguous_result()] * 50})
        loc = Locator(client, {"class": "QDialog"})
        with pytest.raises(AssertionError, match="'count': 3"):
            expect(loc, poll_interval_s=0.01).to_have_count(1, timeout_s=0.05)

    def test_negated(self) -> None:
        client = _FakeClient({"qgis_inspect_widget": [_ambiguous_result()]})
        loc = Locator(client, {"class": "QDialog"})
        expect(loc, poll_interval_s=0.0).not_.to_have_count(0, timeout_s=1.0)

    def test_an_ambiguous_parent_has_no_count(self) -> None:
        client = _FakeClient({"qgis_inspect_widget": [_ambiguous_result(None)]})
        loc = Locator(client, {"object_name": "form"}).locator({"class": "QLineEdit"})
        with pytest.raises(SelectorAmbiguousError):
            expect(loc).to_have_count(0, timeout_s=0)


class TestToHaveRowCount:
    """#36"""

    def test_waits_for_the_row_count(self) -> None:
        states = [_act_result(row_count=100), _act_result(row_count=2500)]
        client = _FakeClient({"qgis_inspect_widget": states})
        loc = Locator(client, {"object_name": "t"})
        expect(loc, poll_interval_s=0.0).to_have_row_count(2500, timeout_s=1.0)


class TestLocatorReadRows:
    """#36: 見えるまで待ち（無効でもよい）、client の read_rows に渡す。"""

    def test_waits_until_visible_then_reads(self) -> None:
        class Client(_FakeClient):
            def read_rows(self, selector: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
                self.calls.append(("read_rows", {"selector": selector, **kwargs}, None))
                return {"rows": [["a"]], "row_count": 1, "start": 0}

        disabled = _act_result(enabled=False)
        client = Client({"qgis_inspect_widget": [_missing(), disabled]})
        loc = Locator(client, {"object_name": "t"}, poll_interval_s=0.0)

        assert loc.read_rows(role="user")["rows"] == [["a"]]
        name, params, _ = client.calls[-1]
        assert name == "read_rows"
        assert params["role"] == "user"
        assert params["selector"] == {"object_name": "t"}
