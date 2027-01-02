"""ADR-0002 §11 Locator の単体テスト。

Worker / Hub / QGIS は使わず、`E2EAutomationClient` をフェイクに差し替えて
Locator の auto-wait と各操作メソッドのコマンド配線だけを検証する。

`time.sleep` は monkeypatch で no-op 化し、`time.monotonic` はステップ式に
進めて poll loop の deadline 判定だけテストする。
"""

# pyright: reportArgumentType=false
# client の代わりに、使うメソッドだけのフェイクを渡すため

from __future__ import annotations

from typing import Any

import pytest
from pytest_qgis_puppeteer import SelectorAmbiguousError
from pytest_qgis_puppeteer.automation_client import WidgetOperationError
from pytest_qgis_puppeteer.locator import (
    Locator,
    WidgetNotActionableError,
)

# ============================================================
# フェイク E2EAutomationClient
# ============================================================


def _fake_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """待った分だけ進む時計。今の時刻（1 要素の list）を返す。"""
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", sleep)
    monkeypatch.setattr("qgis_puppeteer.deadline.time.monotonic", lambda: now[0])
    return now


class _FakeClient:
    """`E2EAutomationClient` の最小フェイク。

    `_responses` に「コマンド名 → 戻り値の list（1 呼び出しごとに pop(0)）」を
    指定しておき、テストごとに必要な振る舞いを差し込む。
    """

    def __init__(self, responses: dict[str, list[Any]]) -> None:
        self._responses = responses
        self.calls: list[tuple[str, dict[str, Any], str | None]] = []

    def _take(self, command: str) -> Any:
        queue = self._responses.get(command)
        if not queue:
            raise AssertionError(
                f"unexpected call: {command} (no response queued)",
            )
        value = queue.pop(0)
        if isinstance(value, Exception):
            raise value  # 本物のクライアントは success: false を例外にする
        return value

    def inspect_widget(
        self,
        selector: dict[str, Any],
        *,
        operation: str | None = None,
        snapshot: bool = False,
        instance: str | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"selector": selector}
        if operation is not None:
            params["operation"] = operation
        if snapshot:
            params["snapshot"] = True
        self.calls.append(("qgis_inspect_widget", params, instance))
        return self._take("qgis_inspect_widget")

    def click_widget(
        self,
        selector: dict[str, Any],
        *,
        wait: bool = True,
        kind: str = "left",
        cell: Any = None,
        instance: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"selector": selector}
        if not wait:
            params["wait"] = False
        if kind != "left":
            params["kind"] = kind
        if cell is not None:
            params["cell"] = cell
        self.calls.append(("qgis_click_widget", params, instance))
        return self._take("qgis_click_widget")

    def close_widget(
        self, selector: dict[str, Any], *, wait: bool = True, instance: str | None = None
    ) -> dict[str, Any]:
        self.calls.append(("qgis_close_widget", {"selector": selector}, instance))
        return self._take("qgis_close_widget")

    def _value(
        self,
        command: str,
        selector: dict[str, Any],
        value: Any = None,
        *,
        wait: bool = True,
        verify: bool = True,
        cell: Any = None,
        commit: bool = True,
        instance: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"selector": selector}
        if command not in ("qgis_check", "qgis_uncheck"):
            params["value"] = value
        if not wait:
            params["wait"] = False
        if not verify:
            params["verify"] = False
        if not commit:
            params["commit"] = False
        if cell is not None:
            params["cell"] = cell
        self.calls.append((command, params, instance))
        return self._take(command)

    def fill(self, selector: dict[str, Any], value: Any, **kwargs: Any) -> dict[str, Any]:
        return self._value("qgis_fill", selector, value, **kwargs)

    def select(self, selector: dict[str, Any], value: Any, **kwargs: Any) -> dict[str, Any]:
        return self._value("qgis_select", selector, value, **kwargs)

    def check(self, selector: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        return self._value("qgis_check", selector, **kwargs)

    def uncheck(self, selector: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        return self._value("qgis_uncheck", selector, **kwargs)

    def set_value(self, selector: dict[str, Any], value: Any, **kwargs: Any) -> dict[str, Any]:
        return self._value("qgis_set_value", selector, value, **kwargs)

    def blur(self, selector: dict[str, Any], *, instance: str | None = None) -> dict[str, Any]:
        self.calls.append(("qgis_blur", {"selector": selector}, instance))
        return self._take("qgis_blur")

    def press_key(
        self,
        key: str | None = None,
        *,
        text: str | None = None,
        modifiers: Any = None,
        target: Any = "canvas",
        wait: bool = True,
        instance: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"target": target}
        if key is not None:
            params["key"] = key
        if text is not None:
            params["text"] = text
        if modifiers:
            params["modifiers"] = list(modifiers)
        self.calls.append(("qgis_press_key", params, instance))
        return self._take("qgis_press_key")


# ============================================================
# 即時状態チェック（wait なし）
# ============================================================


class TestImmediateChecks:
    def test_exists_returns_true_when_widget_found(self) -> None:
        client = _FakeClient({"qgis_inspect_widget": [{"status": "found", "actionable": False}]})
        loc = Locator(client, {"object_name": "btn"})
        assert loc.exists() is True

    def test_exists_returns_false_when_not_found(self) -> None:
        client = _FakeClient(
            {"qgis_inspect_widget": [{"status": "not_found", "actionable": False}]}
        )
        loc = Locator(client, {"object_name": "missing"})
        assert loc.exists() is False

    def test_is_visible_reflects_response(self) -> None:
        client = _FakeClient(
            {"qgis_inspect_widget": [{"status": "found", "visible": True, "actionable": True}]}
        )
        loc = Locator(client, {"object_name": "btn"})
        assert loc.is_visible() is True

    def test_is_enabled_reflects_response(self) -> None:
        client = _FakeClient(
            {"qgis_inspect_widget": [{"status": "found", "enabled": False, "actionable": False}]}
        )
        loc = Locator(client, {"object_name": "btn"})
        assert loc.is_enabled() is False


class TestCount:
    """#41: 待たずに 1 回だけ数える。数え方は to_have_count と同じ"""

    @staticmethod
    def _several(n: int | None) -> dict[str, Any]:
        return {"status": "ambiguous", "count": n, "actionable": False, "diagnostics": {}}

    def test_counts_several_without_an_ambiguity_error(self) -> None:
        client = _FakeClient({"qgis_inspect_widget": [self._several(3)]})
        loc = Locator(client, {"scope": "any", "class": "QDialog", "index": 1}, instance="w1")
        assert loc.count() == 3
        # 待たない。index を外すのは QGIS 側
        selector = {"scope": "any", "class": "QDialog", "index": 1}
        assert client.calls == [("qgis_inspect_widget", {"selector": selector}, "w1")]

    def test_one_and_none(self) -> None:
        found = {"status": "found", "count": 1, "actionable": True}
        missing = {"status": "not_found", "count": 0, "actionable": False}
        client = _FakeClient({"qgis_inspect_widget": [found, missing]})
        loc = Locator(client, {"object_name": "btn"})
        assert loc.count() == 1
        assert loc.count() == 0

    def test_an_ambiguous_parent_cannot_be_counted(self) -> None:
        client = _FakeClient({"qgis_inspect_widget": [self._several(None)] * 2})
        loc = Locator(client, {"object_name": "form"}).locator({"class": "QLineEdit"})
        with pytest.raises(SelectorAmbiguousError):
            loc.count()
        with pytest.raises(SelectorAmbiguousError):
            loc.exists()


# ============================================================
# auto-wait（操作系）
# ============================================================


class TestAutoWaitClick:
    def test_click_succeeds_when_immediately_actionable(self) -> None:
        """初回 check で actionable なら sleep 不要で即 click。"""
        client = _FakeClient(
            {
                "qgis_inspect_widget": [
                    {
                        "status": "found",
                        "visible": True,
                        "enabled": True,
                        "not_covered": True,
                        "actionable": True,
                    }
                ],
                "qgis_click_widget": [{"success": True}],
            }
        )
        loc = Locator(client, {"object_name": "ok"})
        result = loc.click()
        assert result == {"success": True}
        commands = [c[0] for c in client.calls]
        assert commands == ["qgis_inspect_widget", "qgis_click_widget"]

    def test_wait_false_is_forwarded(self) -> None:
        """#21: ``wait=False`` は click にも値の設定にも渡る。既定では送らない。"""
        ready = {
            "status": "found",
            "visible": True,
            "enabled": True,
            "not_covered": True,
            "editable": True,
            "actionable": True,
        }
        client = _FakeClient(
            {
                "qgis_inspect_widget": [ready] * 3,
                "qgis_click_widget": [{"success": True, "queued": True}, {"success": True}],
                "qgis_check": [{"success": True, "queued": True}],
            }
        )
        loc = Locator(client, {"object_name": "ok"})
        assert loc.click(wait=False) == {"success": True, "queued": True}
        loc.check(wait=False)
        loc.click()
        sent = [c[1] for c in client.calls if c[0] != "qgis_inspect_widget"]
        assert sent == [
            {"selector": {"object_name": "ok"}, "wait": False},
            {"selector": {"object_name": "ok"}, "wait": False},
            {"selector": {"object_name": "ok"}},
        ]

    def test_dblclick_and_right_click_forward_kind_and_cell(self) -> None:
        """#24: dblclick は kind="double"、click(kind="right") は右クリック。"""
        ready = {
            "status": "found",
            "visible": True,
            "enabled": True,
            "not_covered": True,
            "actionable": True,
        }
        client = _FakeClient(
            {
                "qgis_inspect_widget": [ready] * 2,
                "qgis_click_widget": [
                    {"success": True, "cell": {"row": 1, "column": 0}},
                    {"success": True, "queued": True},
                ],
            }
        )
        loc = Locator(client, {"object_name": "table"})
        assert loc.dblclick(cell={"text": "beta"})["cell"] == {"row": 1, "column": 0}
        loc.click(kind="right", cell={"row": 2}, wait=False)
        sent = [c[1] for c in client.calls if c[0] == "qgis_click_widget"]
        assert sent == [
            {"selector": {"object_name": "table"}, "kind": "double", "cell": {"text": "beta"}},
            {
                "selector": {"object_name": "table"},
                "wait": False,
                "kind": "right",
                "cell": {"row": 2},
            },
        ]

    def test_click_polls_until_actionable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """初回 disabled → 2 回目 actionable で click が走る。

        sleep を no-op 化しないと test が遅くなるので monkeypatch する。
        """
        sleeps: list[float] = []
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda s: sleeps.append(s))
        client = _FakeClient(
            {
                "qgis_inspect_widget": [
                    {
                        "status": "found",
                        "visible": True,
                        "enabled": False,
                        "not_covered": True,
                        "actionable": False,
                    },
                    {
                        "status": "found",
                        "visible": True,
                        "enabled": True,
                        "not_covered": True,
                        "actionable": True,
                    },
                ],
                "qgis_click_widget": [{"success": True}],
            }
        )
        loc = Locator(client, {"object_name": "ok"}, default_timeout_s=5.0)
        loc.click()
        # 初回 + 2 回目で 1 sleep 入る
        assert len(sleeps) == 1
        commands = [c[0] for c in client.calls]
        assert commands == [
            "qgis_inspect_widget",
            "qgis_inspect_widget",
            "qgis_click_widget",
        ]

    def test_click_raises_on_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """timeout までずっと non-actionable なら WidgetNotActionableError。"""
        _fake_clock(monkeypatch)

        client = _FakeClient(
            {
                "qgis_inspect_widget": [
                    {
                        "status": "found",
                        "visible": True,
                        "enabled": False,
                        "not_covered": True,
                        "actionable": False,
                    }
                ]
                * 20
            }
        )
        loc = Locator(client, {"object_name": "ok"}, default_timeout_s=1.0, poll_interval_s=0.1)
        with pytest.raises(WidgetNotActionableError) as exc_info:
            loc.click()
        # 最後の check 結果を保持しているか
        assert exc_info.value.last_check["enabled"] is False
        # click_widget は呼ばれていない
        assert all(c[0] == "qgis_inspect_widget" for c in client.calls)


class TestRetryOnRefusal:
    """ADR-0007 D2.5: Worker が待てば直る理由で断ったら、待ち直して試す。"""

    _READY = {
        "status": "found",
        "visible": True,
        "enabled": True,
        "not_covered": True,
        "editable": True,
        "actionable": True,
    }

    @staticmethod
    def _refused(error: str) -> WidgetOperationError:
        return WidgetOperationError("qgis_click_widget", {"success": False, "error": error})

    def test_a_retryable_refusal_waits_and_tries_again(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """待ち終えたあとにモーダルが開いて断られても、閉じれば押せる。"""
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._READY] * 2,
                "qgis_click_widget": [self._refused("widget_covered"), {"success": True}],
            }
        )
        loc = Locator(client, {"object_name": "ok"})

        assert loc.click() == {"success": True}
        assert [c[0] for c in client.calls] == [
            "qgis_inspect_widget",
            "qgis_click_widget",
            "qgis_inspect_widget",
            "qgis_click_widget",
        ]

    def test_a_refusal_waiting_cannot_fix_fails_at_once(self) -> None:
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._READY],
                "qgis_fill": [
                    WidgetOperationError("qgis_fill", {"success": False, "error": "invalid_value"})
                ],
            }
        )
        loc = Locator(client, {"object_name": "ok"})

        with pytest.raises(WidgetOperationError) as exc_info:
            loc.fill("x")
        assert exc_info.value.error == "invalid_value"
        assert len(client.calls) == 2

    @pytest.mark.parametrize(
        ("command", "act", "done"),
        [
            ("qgis_press_key", lambda loc: loc.press_sequentially("abc"), {"keys_sent": 2}),
            ("qgis_check", lambda loc: loc.check(cell=0), {"clicks_sent": 1}),
            (
                "qgis_check",
                lambda loc: loc.check(cell=0),
                {"prior_value": "unchecked", "value_after": "partial"},
            ),
        ],
    )
    def test_what_was_partly_done_is_never_repeated(
        self, command: str, act: Any, done: dict[str, Any]
    ) -> None:
        """打ち終えた文字・変わった値の上に、もう一度同じ操作を重ねない。"""
        refused = {"success": False, "error": "widget_covered", **done}
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._READY],
                command: [WidgetOperationError(command, refused)],
            }
        )
        with pytest.raises(WidgetOperationError) as exc_info:
            act(Locator(client, {"object_name": "ok"}))
        assert exc_info.value.result == refused
        assert [c[0] for c in client.calls] == ["qgis_inspect_widget", command]

    def test_nothing_done_yet_is_tried_again(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        unchanged = {
            "success": False,
            "error": "point_covered",
            "prior_value": "unchecked",
            "value_after": "unchecked",
        }
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._READY] * 2,
                "qgis_check": [WidgetOperationError("qgis_check", unchanged), {"success": True}],
            }
        )
        assert Locator(client, {"object_name": "ok"}).check(cell=0) == {"success": True}

    def test_the_last_refusal_is_raised_when_time_runs_out(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """押す点がずっと重なっていれば、時間切れで point_covered のまま失敗する。"""
        _fake_clock(monkeypatch)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._READY] * 2,
                "qgis_click_widget": [self._refused("point_covered")] * 2,
            }
        )
        loc = Locator(client, {"object_name": "ok"}, default_timeout_s=0.25)

        with pytest.raises(WidgetOperationError) as exc_info:
            loc.click(cell={"row": 0})
        assert exc_info.value.error == "point_covered"
        assert [c[0] for c in client.calls].count("qgis_click_widget") == 2


class TestSelectorAmbiguous:
    """ADR-0002 §8.2 strict mode: 複数マッチで selector_ambiguous → 即時 abort。

    poll を続けても候補は減らないので、auto-wait が早期に
    :class:`SelectorAmbiguousError` を上げて timeout を待たないこと。
    """

    def _ambiguous_result(self) -> dict[str, Any]:
        """Worker 側 strict mode が返す形を模擬した inspect_widget 結果。"""
        return {
            "status": "ambiguous",
            "count": 3,
            "actionable": False,
            "diagnostics": {
                "reason": "selector_ambiguous",
                "selector": {"class": "QPushButton"},
                "match_count": 3,
                "candidates": [
                    {"class": "QPushButton", "object_name": "ok_btn", "text": "OK"},
                    {"class": "QPushButton", "object_name": "cancel_btn", "text": "Cancel"},
                    {"class": "QPushButton", "object_name": "", "text": "Apply"},
                ],
                "hint": "Add 'index' to disambiguate",
            },
        }

    def test_click_aborts_immediately_without_polling(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """初回 check で ambiguous → poll loop に入らず即例外。"""
        # sleep / monotonic は呼ばれないはず（早期 abort）。呼ばれたら test fail。
        sleep_calls = []
        monkeypatch.setattr(
            "qgis_puppeteer.deadline.time.sleep",
            lambda s: sleep_calls.append(s),
        )

        client = _FakeClient({"qgis_inspect_widget": [self._ambiguous_result()]})
        loc = Locator(
            client,
            {"class": "QPushButton"},
            default_timeout_s=5.0,
            poll_interval_s=0.25,
        )

        with pytest.raises(SelectorAmbiguousError):
            loc.click()

        # inspect_widget は 1 回だけ
        assert len(client.calls) == 1
        assert client.calls[0][0] == "qgis_inspect_widget"
        # poll の sleep は走っていない
        assert sleep_calls == []
        # click_widget は呼ばれていない（auto-wait で abort したため）
        assert "qgis_click_widget" not in [c[0] for c in client.calls]

    def test_exception_carries_diagnostics(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient({"qgis_inspect_widget": [self._ambiguous_result()]})
        loc = Locator(client, {"class": "QPushButton"})

        with pytest.raises(SelectorAmbiguousError) as exc_info:
            loc.click()

        last = exc_info.value.last_check
        assert last["diagnostics"]["reason"] == "selector_ambiguous"
        assert last["diagnostics"]["match_count"] == 3
        # 例外メッセージに candidates のプレビューが入る
        assert "match_count" not in str(exc_info.value)  # raw key 名は出さない
        assert "ok_btn" in str(exc_info.value)

    def test_fill_also_aborts_on_ambiguous(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """fill も auto-wait 経由なので同じく早期 abort されるべき。"""
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient({"qgis_inspect_widget": [self._ambiguous_result()]})
        loc = Locator(client, {"class": "QLineEdit"})
        with pytest.raises(SelectorAmbiguousError):
            loc.fill("value")
        assert "qgis_fill" not in [c[0] for c in client.calls]

    def test_resolves_after_ambiguous_disappears_does_not_apply(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """ambiguous は「時間で解決しない」前提なので、最初に ambiguous が
        出たら poll を続けない（次の check で OK になっても気にしない）。

        この挙動を保証するため、queue に [ambiguous, ok] を入れても 2 個目は
        消費されない（abort で 1 回だけ呼ばれる）ことを確認。
        """
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        ok = {
            "status": "found",
            "visible": True,
            "enabled": True,
            "not_covered": True,
            "actionable": True,
            "widget": {"class": "QPushButton", "object_name": "ok_btn"},
            "diagnostics": {"match_count": 1},
        }
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._ambiguous_result(), ok],
                "qgis_click_widget": [{"success": True}],
            }
        )
        loc = Locator(client, {"class": "QPushButton"})
        with pytest.raises(SelectorAmbiguousError):
            loc.click()
        # 2 個目の check は消費されないので queue に残るはず
        assert len(client._responses["qgis_inspect_widget"]) == 1


class TestWaitPerOperation:
    """ADR-0007 D2.4・D5: Locator は操作の名前を付けて待ち、Worker の ``actionable`` に従う。

    何を要るか（読み取り専用でない・見える など）は Worker が操作ごとに決めるので、
    Locator は ``actionable`` だけを見る。
    """

    @staticmethod
    def _result(*, actionable: bool = True, editable: bool = True) -> dict[str, Any]:
        return {
            "status": "found",
            "visible": True,
            "enabled": True,
            "not_covered": True,
            "editable": editable,
            "actionable": actionable,
            "widget": {"class": "QLineEdit", "object_name": "name"},
            "diagnostics": {"match_count": 1},
        }

    @pytest.mark.parametrize(
        ("method", "args", "operation"),
        [
            ("click", (), "click"),
            ("close", (), "close"),
            ("fill", ("x",), "fill"),
            ("select", ("x",), "select"),
            ("check", (), "check"),
            ("uncheck", (), "uncheck"),
            ("set_value", ("x",), "set_value"),
        ],
    )
    def test_each_operation_waits_under_its_own_name(
        self, method: str, args: tuple[Any, ...], operation: str
    ) -> None:
        command = {"click": "qgis_click_widget", "close": "qgis_close_widget"}.get(
            method, f"qgis_{method}"
        )
        client = _FakeClient(
            {"qgis_inspect_widget": [self._result()], command: [{"success": True}]}
        )
        loc = Locator(client, {"object_name": "name"})

        getattr(loc, method)(*args)

        assert client.calls[0] == (
            "qgis_inspect_widget",
            {"selector": {"object_name": "name"}, "operation": operation},
            None,
        )
        assert client.calls[1][0] == command

    def test_fill_polls_until_the_worker_says_actionable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """読み取り専用の間は Worker が actionable=False を返し、外れれば通る。"""
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [
                    self._result(actionable=False, editable=False),
                    self._result(actionable=False, editable=False),
                    self._result(),
                ],
                "qgis_fill": [{"success": True, "prior_value": ""}],
            }
        )
        loc = Locator(client, {"object_name": "name"}, default_timeout_s=10.0, poll_interval_s=0.1)

        assert loc.fill("hello")["success"] is True
        assert [c[0] for c in client.calls] == [
            "qgis_inspect_widget",
            "qgis_inspect_widget",
            "qgis_inspect_widget",
            "qgis_fill",
        ]

    def test_fill_times_out_when_it_stays_read_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _fake_clock(monkeypatch)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._result(actionable=False, editable=False)] * 20,
            }
        )
        loc = Locator(client, {"object_name": "name"}, default_timeout_s=1.0, poll_interval_s=0.1)

        with pytest.raises(WidgetNotActionableError) as exc_info:
            loc.fill("hello")
        assert exc_info.value.last_check["editable"] is False
        assert "qgis_fill" not in [c[0] for c in client.calls]


class TestAutoWaitVariants:
    """fill / select / check / uncheck / set_value のコマンド配線（ADR-0007 D1）。"""

    def _ok_check(self) -> dict[str, Any]:
        return {
            "status": "found",
            "visible": True,
            "enabled": True,
            "not_covered": True,
            "actionable": True,
        }

    def test_fill_calls_qgis_fill(self) -> None:
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._ok_check()],
                "qgis_fill": [{"success": True}],
            }
        )
        loc = Locator(client, {"object_name": "name_input"})
        loc.fill("haruo")
        last = client.calls[-1]
        assert last[0] == "qgis_fill"
        assert last[1]["value"] == "haruo"

    def test_fill_commit_false_and_blur(self) -> None:
        """ADR-0007 D4: commit=False は欄に残り、blur で離れる。"""
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._ok_check(), self._ok_check()],
                "qgis_fill": [{"success": True}],
                "qgis_blur": [{"success": True, "left": True}],
            }
        )
        loc = Locator(client, {"object_name": "name_input"})
        loc.fill("draft", commit=False)
        assert loc.blur()["left"] is True
        sent = [c for c in client.calls if c[0] != "qgis_inspect_widget"]
        assert sent == [
            (
                "qgis_fill",
                {"selector": {"object_name": "name_input"}, "value": "draft", "commit": False},
                None,
            ),
            ("qgis_blur", {"selector": {"object_name": "name_input"}}, None),
        ]
        checks = [c[1].get("operation") for c in client.calls if c[0] == "qgis_inspect_widget"]
        assert checks == ["fill", "blur"]

    def test_press_and_press_sequentially_send_keys_to_this_widget(self) -> None:
        """ADR-0007 D6: 送り先はこの部品（Worker が押してフォーカスを移してから打つ）。"""
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._ok_check(), self._ok_check()],
                "qgis_press_key": [{"success": True}, {"success": True}],
            }
        )
        loc = Locator(client, {"object_name": "name_input"})
        loc.press("Enter", modifiers=["ctrl"])
        loc.press_sequentially("ab")
        sent = [c[1] for c in client.calls if c[0] == "qgis_press_key"]
        target = {"object_name": "name_input"}
        assert sent == [
            {"target": target, "key": "Enter", "modifiers": ["ctrl"]},
            {"target": target, "text": "ab"},
        ]
        checks = [c[1].get("operation") for c in client.calls if c[0] == "qgis_inspect_widget"]
        assert checks == ["press", "press"]

    def test_select_calls_qgis_select(self) -> None:
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._ok_check()],
                "qgis_select": [{"success": True}],
            }
        )
        loc = Locator(client, {"object_name": "option_combo"})
        loc.select("option_a")
        assert client.calls[-1][:2] == (
            "qgis_select",
            {"selector": {"object_name": "option_combo"}, "value": "option_a"},
        )

    def test_check_and_uncheck_send_no_value(self) -> None:
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._ok_check()] * 2,
                "qgis_check": [{"success": True}],
                "qgis_uncheck": [{"success": True}],
            }
        )
        loc = Locator(client, {"object_name": "agree"})
        loc.check()
        loc.uncheck()
        sent = [c[:2] for c in client.calls if c[0] != "qgis_inspect_widget"]
        assert sent == [
            ("qgis_check", {"selector": {"object_name": "agree"}}),
            ("qgis_uncheck", {"selector": {"object_name": "agree"}}),
        ]

    def test_check_and_uncheck_pass_the_cell(self) -> None:
        """ツリーの行のチェックは ``cell`` を付けて送る。"""
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._ok_check()] * 2,
                "qgis_check": [{"success": True}],
                "qgis_uncheck": [{"success": True}],
            }
        )
        loc = Locator(client, {"object_name": "layers"})
        loc.check(cell={"path": ["roads", "primary"]})
        loc.uncheck(cell=2)
        sent = [c[1] for c in client.calls if c[0] in ("qgis_check", "qgis_uncheck")]
        assert sent == [
            {"selector": {"object_name": "layers"}, "cell": {"path": ["roads", "primary"]}},
            {"selector": {"object_name": "layers"}, "cell": 2},
        ]

    def test_set_value_passes_value_and_cell(self) -> None:
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._ok_check()],
                "qgis_set_value": [{"success": True}],
            }
        )
        loc = Locator(client, {"object_name": "layers"})
        loc.set_value(True, cell={"row": 0}, wait=False)
        assert client.calls[-1][:2] == (
            "qgis_set_value",
            {
                "selector": {"object_name": "layers"},
                "value": True,
                "wait": False,
                "cell": {"row": 0},
            },
        )


# ============================================================
# 親子の Locator と値取得
# ============================================================


class TestLocatorChain:
    """ADR-0002 Roadmap "Locator chain": ``parent.locator(child)`` で構築される
    `_scope_chain` の挙動を確認する。

    Locator 自体は state を持たないので chain も不変オブジェクトとして実装。
    操作時に Worker へ送る selector に ``_scope_chain`` キーを足す。
    """

    @staticmethod
    def _ok_check() -> dict[str, Any]:
        return {
            "status": "found",
            "visible": True,
            "enabled": True,
            "not_covered": True,
            "editable": True,
            "actionable": True,
            "widget": {"class": "QPushButton", "object_name": "submit"},
            "diagnostics": {"match_count": 1},
        }

    def test_locator_method_returns_new_locator(self) -> None:
        client = _FakeClient({})
        parent = Locator(client, {"object_name": "form"})
        child = parent.locator({"object_name": "submit"})
        # 別オブジェクト
        assert child is not parent
        # parent は無傷
        assert parent._parent_chain == []
        # child の chain には parent selector が入る
        assert child._parent_chain == [{"object_name": "form"}]
        assert child._selector == {"object_name": "submit"}

    def test_chain_serialized_to_scope_chain_key(self) -> None:
        client = _FakeClient({})
        parent = Locator(client, {"object_name": "form"})
        child = parent.locator({"object_name": "submit"})

        effective = child._effective_selector()
        assert effective == {
            "object_name": "submit",
            "_scope_chain": [{"object_name": "form"}],
        }

    def test_no_chain_serializes_without_scope_chain_key(self) -> None:
        # chain が空なら _scope_chain キーは付かない（旧バージョンの Worker 互換）
        client = _FakeClient({})
        loc = Locator(client, {"object_name": "btn"})
        assert loc._effective_selector() == {"object_name": "btn"}
        assert "_scope_chain" not in loc._effective_selector()

    def test_deep_chain(self) -> None:
        # 3 段ネスト
        client = _FakeClient({})
        outer = Locator(client, {"object_name": "panel"})
        middle = outer.locator({"object_name": "form"})
        inner = middle.locator({"object_name": "submit"})

        assert inner._parent_chain == [
            {"object_name": "panel"},
            {"object_name": "form"},
        ]
        eff = inner._effective_selector()
        assert eff["object_name"] == "submit"
        assert eff["_scope_chain"] == [
            {"object_name": "panel"},
            {"object_name": "form"},
        ]

    def test_click_via_chain_sends_scope_chain_to_worker(self) -> None:
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._ok_check()],
                "qgis_click_widget": [{"success": True}],
            }
        )
        parent = Locator(client, {"object_name": "form"})
        child = parent.locator({"object_name": "submit"})
        child.click()

        # inspect_widget + click_widget の両方に _scope_chain が乗る
        assert len(client.calls) == 2
        check_call = client.calls[0]
        click_call = client.calls[1]
        assert check_call[0] == "qgis_inspect_widget"
        assert check_call[1]["selector"] == {
            "object_name": "submit",
            "_scope_chain": [{"object_name": "form"}],
        }
        assert click_call[0] == "qgis_click_widget"
        assert click_call[1]["selector"] == {
            "object_name": "submit",
            "_scope_chain": [{"object_name": "form"}],
        }

    def test_fill_via_chain(self) -> None:
        client = _FakeClient(
            {
                "qgis_inspect_widget": [self._ok_check()],
                "qgis_fill": [{"success": True, "prior_value": ""}],
            }
        )
        form = Locator(client, {"object_name": "form"})
        username = form.locator({"object_name": "username"})
        username.fill("alice")

        set_call = client.calls[1]
        assert set_call[1]["selector"] == {
            "object_name": "username",
            "_scope_chain": [{"object_name": "form"}],
        }
        assert set_call[1]["value"] == "alice"

    def test_chain_does_not_mutate_parent(self) -> None:
        # 親 Locator から複数の子を作っても親は無傷
        client = _FakeClient({})
        parent = Locator(client, {"object_name": "form"})
        child1 = parent.locator({"object_name": "username"})
        child2 = parent.locator({"object_name": "password"})

        # parent の chain は空のまま、子は同じ parent_chain を持つ
        assert parent._parent_chain == []
        assert child1._parent_chain == [{"object_name": "form"}]
        assert child2._parent_chain == [{"object_name": "form"}]
        # 子同士の selector は独立
        assert child1._selector == {"object_name": "username"}
        assert child2._selector == {"object_name": "password"}


class TestReading:
    """今の値は、操作と同じ探し方の 1 回の問い合わせで読む。値の形は ``test_one_search.py``。"""

    @staticmethod
    def _locator(*states: dict[str, Any]) -> Locator:
        client = _FakeClient({"qgis_inspect_widget": list(states)})
        return Locator(client, {"object_name": "form"}).locator({"object_name": "name"})

    def test_text_and_value(self) -> None:
        state = {"status": "found", "count": 1, "value": 42, "text": "42 m"}
        loc = self._locator(state, state)
        assert loc.get_text() == "42 m"
        assert loc.get_value() == 42

    @pytest.mark.parametrize(
        "state", [{"status": "found", "count": 1}, {"status": "not_found", "count": 0}]
    )
    def test_nothing_to_read_is_none(self, state: dict[str, Any]) -> None:
        loc = self._locator(state, state, state)
        assert loc.get_text() is None
        assert loc.get_value() is None
        assert loc.snapshot() is None

    def test_snapshot_asks_for_the_node(self) -> None:
        node = {"class": "QLineEdit", "text": "alice"}
        client = _FakeClient(
            {"qgis_inspect_widget": [{"status": "found", "count": 1, "snapshot": node}]}
        )
        username = Locator(client, {"object_name": "form"}).locator({"object_name": "username"})
        assert username.snapshot() == node
        selector = {"object_name": "username", "_scope_chain": [{"object_name": "form"}]}
        sent = {"selector": selector, "snapshot": True}
        assert client.calls == [("qgis_inspect_widget", sent, None)]


# ============================================================
# ADR-0002 §8.3: stable check (geometry stability)
# ============================================================


class TestStableCheck:
    """``stable=True`` で auto-wait に geometry stability check が入る。"""

    def test_stable_flag_propagates_via_chain(self) -> None:
        """``locator()`` chain で stable が継承される。"""
        client = _FakeClient({})
        parent = Locator(client, {"object_name": "form"}, stable=True)
        child = parent.locator({"object_name": "input"})
        # 内部 _stable は継承
        assert child._stable is True

    def test_default_is_not_stable(self) -> None:
        client = _FakeClient({})
        loc = Locator(client, {"object_name": "x"})
        assert loc._stable is False

    def test_stable_requires_two_consecutive_same_geometries(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """stable=True のとき、最初の actionable=True 1 回目では未確定で
        2 回目に同じ geometry を見て初めて click に進む。"""
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        # 1 回目: actionable=True, geometry={x:0,y:0,w:100,h:30} → 未確定（stable=True 初回）
        # 2 回目: 同じ geometry → stable! → click を呼ぶ
        same_geom = {"x": 0, "y": 0, "width": 100, "height": 30}
        client = _FakeClient(
            {
                "qgis_inspect_widget": [
                    {"status": "found", "actionable": True, "geometry": same_geom},
                    {"status": "found", "actionable": True, "geometry": same_geom},
                ],
                "qgis_click_widget": [{"ok": True}],
            }
        )
        loc = Locator(client, {"object_name": "btn"}, stable=True)
        loc.click()
        # inspect_widget が 2 回呼ばれて、その後 click が呼ばれている
        check_calls = [c for c in client.calls if c[0] == "qgis_inspect_widget"]
        assert len(check_calls) == 2
        click_calls = [c for c in client.calls if c[0] == "qgis_click_widget"]
        assert len(click_calls) == 1

    def test_stable_keeps_polling_when_geometry_changes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """geometry が変わり続ける間は poll を続ける（アニメ中の widget）。"""
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        # 3 回 geometry が動いて 4 回目で 3 回目と同じ → stable で click
        g1 = {"x": 0, "y": 0, "width": 100, "height": 30}
        g2 = {"x": 0, "y": 5, "width": 100, "height": 30}
        g3 = {"x": 0, "y": 10, "width": 100, "height": 30}
        client = _FakeClient(
            {
                "qgis_inspect_widget": [
                    {"status": "found", "actionable": True, "geometry": g1},
                    {"status": "found", "actionable": True, "geometry": g2},
                    {"status": "found", "actionable": True, "geometry": g3},
                    {"status": "found", "actionable": True, "geometry": g3},
                ],
                "qgis_click_widget": [{"ok": True}],
            }
        )
        loc = Locator(client, {"object_name": "btn"}, stable=True)
        loc.click()
        assert len([c for c in client.calls if c[0] == "qgis_inspect_widget"]) == 4

    def test_non_stable_returns_immediately_on_actionable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``stable=False`` (既定) なら 1 回目 actionable=True で即 click。"""
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        client = _FakeClient(
            {
                "qgis_inspect_widget": [
                    {"status": "found", "actionable": True, "geometry": {"x": 0, "y": 0}},
                ],
                "qgis_click_widget": [{"ok": True}],
            }
        )
        loc = Locator(client, {"object_name": "btn"})  # stable 未指定 = False
        loc.click()
        # inspect_widget は 1 回のみ
        assert len([c for c in client.calls if c[0] == "qgis_inspect_widget"]) == 1

    def test_stable_resets_on_actionable_false(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """途中で actionable=False が来たら、それまでの stable 積み上げを reset。"""
        monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", lambda _s: None)
        same_geom = {"x": 0, "y": 0, "width": 100, "height": 30}
        client = _FakeClient(
            {
                "qgis_inspect_widget": [
                    {"status": "found", "actionable": True, "geometry": same_geom},
                    # actionable=False で reset → 次に同じ geometry を見ても直前 None なので未確定
                    {"status": "found", "actionable": False, "geometry": same_geom},
                    {"status": "found", "actionable": True, "geometry": same_geom},
                    {"status": "found", "actionable": True, "geometry": same_geom},
                ],
                "qgis_click_widget": [{"ok": True}],
            }
        )
        loc = Locator(client, {"object_name": "btn"}, stable=True)
        loc.click()
        # 4 回 inspect_widget を経て 4 回目で stable 達成
        assert len([c for c in client.calls if c[0] == "qgis_inspect_widget"]) == 4
