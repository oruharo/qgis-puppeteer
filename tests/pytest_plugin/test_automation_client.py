"""E2EAutomationClient の便利メソッド単体テスト（ADR-0002 §2）。

`AutomationClient.call()` をモックに差し替えて、各便利メソッドが
- 期待した command 名
- 期待した params
- 正しい instance（kwarg）
で `call` を呼ぶことを検証する。

`wait_for_*` は `snapshot_ui` を poll するので、`call` を side_effect で
スクリプト的に振る舞わせて条件成立／タイムアウトの双方を検証する。

外部プロセス（Hub / QGIS）には一切依存しない pure-Python テスト。
pytest.ini の `-p no:qgis` / `-p no:qt` 設定下で動く想定。
"""

from __future__ import annotations

import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_qgis_puppeteer.automation_client import (
    ConfirmationRequiredError,
    E2EAutomationClient,
    ModalBlockedError,
    NonSerializableResultError,
    QgisUnusedDialogHandlerWarning,
    RequestError,
    WidgetOperationError,
    WorkerCodeError,
    _find_in_snapshot,
    _raise_for_execute_result,
)
from qgis_puppeteer.client import RegistrationRejectedError
from qgis_puppeteer.protocol import Error, ErrorCode, InstanceInfo, RejectedRegistration

# ============================================================
# fixtures
# ============================================================


def _make_client(
    call_results: list[Any] | None = None,
) -> tuple[E2EAutomationClient, MagicMock]:
    """connect() 済みを装った E2EAutomationClient を返す。

    内部 `_client.call` はそのまま `AsyncMock` に置換し、`_loop` は
    `run_until_complete` がコルーチンを同期実行する MagicMock に差し替える。
    こうすると `call(...)` -> `loop.run_until_complete(client.call(...))` の
    呼び出しチェーンが、テスト側で受け取れる側に流れる。
    """
    e2e = E2EAutomationClient(hub_file="unused-hub.json")

    inner = MagicMock(name="AutomationClient")
    if call_results is None:
        inner.call = AsyncMock(return_value={"ok": True})
    else:
        inner.call = AsyncMock(side_effect=call_results)
    inner.list_instances = AsyncMock(return_value=[])
    inner.list_rejected = AsyncMock(return_value=[])
    inner.close = AsyncMock(return_value=None)

    loop = MagicMock(name="EventLoop")

    def _run_until_complete(coro: Any) -> Any:
        # AsyncMock を await した結果を同期的に取り出す。
        # `coro.send(None)` は AsyncMock のコルーチンに対して `StopIteration`
        # を上げ、その value に AsyncMock の return_value（or side_effect）が
        # 乗ってくる。pytest 側で例外を期待するテストでは `StopIteration` の
        # value 経由ではなく side_effect の例外がそのまま送出される。
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value
        # 通常の AsyncMock は 1 step で終わるので、ここに来るのは設計エラー
        raise RuntimeError("AsyncMock coroutine did not complete in one step")

    loop.run_until_complete = MagicMock(side_effect=_run_until_complete)

    # private 属性に直接ねじ込む（テスト用の許容差し替え）
    e2e._client = inner
    e2e._loop = loop
    return e2e, inner


# ============================================================
# use_instance（sticky な default instance）
# ============================================================


class TestUseInstance:
    """``use_instance`` で設定した default が ``call(...)`` に伝播するか。"""

    def test_default_is_none(self) -> None:
        e2e = E2EAutomationClient(hub_file="unused-hub.json")
        assert e2e.get_default_instance() is None

    def test_use_instance_sets_default(self) -> None:
        e2e = E2EAutomationClient(hub_file="unused-hub.json")
        e2e.use_instance("worker-A")
        assert e2e.get_default_instance() == "worker-A"

    def test_use_instance_clears_default(self) -> None:
        e2e = E2EAutomationClient(hub_file="unused-hub.json")
        e2e.use_instance("worker-A")
        e2e.use_instance(None)
        assert e2e.get_default_instance() is None

    def test_default_instance_is_used_when_no_explicit_instance(self) -> None:
        """``use_instance`` 後、``call`` に instance を渡さなければ sticky が効く。"""
        e2e, inner = _make_client()
        e2e.use_instance("worker-A")
        e2e.execute_python("x = 1")
        inner.call.assert_awaited_once_with(
            "qgis_execute_python", {"code": "x = 1"}, instance="worker-A"
        )

    def test_explicit_instance_overrides_sticky(self) -> None:
        """per-call ``instance=`` が sticky default より優先される。"""
        e2e, inner = _make_client()
        e2e.use_instance("worker-A")
        e2e.execute_python("x = 1", instance="worker-B")
        inner.call.assert_awaited_once_with(
            "qgis_execute_python", {"code": "x = 1"}, instance="worker-B"
        )

    def test_no_routing_when_neither_set(self) -> None:
        """sticky 未設定 + per-call 未指定 → instance=None で Hub default routing。"""
        e2e, inner = _make_client()
        e2e.execute_python("x = 1")
        inner.call.assert_awaited_once_with("qgis_execute_python", {"code": "x = 1"}, instance=None)


# ============================================================
# 各メソッドが正しい command/params で call() を呼ぶ
# ============================================================


class TestCommandWiring:
    """便利メソッド -> AutomationClient.call(command, params, instance) の写像確認。"""

    def test_execute_python(self) -> None:
        e2e, inner = _make_client()
        e2e.execute_python("print('x')", instance="i1")
        inner.call.assert_awaited_once_with(
            "qgis_execute_python", {"code": "print('x')"}, instance="i1"
        )

    def test_snapshot_ui_defaults(self) -> None:
        e2e, inner = _make_client()
        e2e.snapshot_ui()
        inner.call.assert_awaited_once_with(
            "qgis_snapshot_ui",
            {
                "max_depth": 8,
                "include_invisible": False,
                "include_main_window": False,
            },
            instance=None,
        )

    def test_snapshot_ui_overrides(self) -> None:
        e2e, inner = _make_client()
        e2e.snapshot_ui(
            max_depth=3,
            include_invisible=True,
            include_main_window=True,
            instance="main",
        )
        inner.call.assert_awaited_once_with(
            "qgis_snapshot_ui",
            {
                "max_depth": 3,
                "include_invisible": True,
                "include_main_window": True,
            },
            instance="main",
        )

    def test_click_widget(self) -> None:
        e2e, inner = _make_client()
        sel = {"class": "QPushButton", "text": "OK"}
        e2e.click_widget(sel)
        inner.call.assert_awaited_once_with("qgis_click_widget", {"selector": sel}, instance=None)

    def test_value_operations_call_the_command_of_the_same_name(self) -> None:
        """ADR-0007 D1: クライアントのメソッドと Worker の RPC は同じ名前。"""
        e2e, inner = _make_client([{"success": True}] * 5)
        sel = {"object_name": "lineEditFoo"}
        e2e.fill(sel, "hello", instance="x")
        e2e.select(sel, 2)
        e2e.check(sel, cell={"row": 1})
        e2e.uncheck(sel)
        e2e.set_value(sel, "x", verify=False)
        sent = [(c.args[0], c.args[1]) for c in inner.call.await_args_list]
        assert sent == [
            ("qgis_fill", {"selector": sel, "value": "hello"}),
            ("qgis_select", {"selector": sel, "value": 2}),
            ("qgis_check", {"selector": sel, "cell": {"row": 1}}),
            ("qgis_uncheck", {"selector": sel}),
            ("qgis_set_value", {"selector": sel, "value": "x", "verify": False}),
        ]
        assert inner.call.await_args_list[0].kwargs == {"instance": "x"}

    def test_fill_sends_commit_only_when_false_and_blur_sends_the_selector(self) -> None:
        e2e, inner = _make_client([{"success": True}, {"success": True}, {"left": True}])
        sel = {"object_name": "n"}
        e2e.fill(sel, "a")
        e2e.fill(sel, "a", commit=False)
        e2e.blur(sel)
        sent = [(c.args[0], c.args[1]) for c in inner.call.await_args_list]
        assert sent == [
            ("qgis_fill", {"selector": sel, "value": "a"}),
            ("qgis_fill", {"selector": sel, "value": "a", "commit": False}),
            ("qgis_blur", {"selector": sel}),
        ]

    def test_check_actionability_sends_the_operation_only_when_given(self) -> None:
        e2e, inner = _make_client([{"actionable": True}] * 2)
        e2e.check_actionability({"object_name": "n"})
        e2e.check_actionability({"object_name": "n"}, operation="set_value")
        sent = [c.args[1] for c in inner.call.await_args_list]
        assert sent == [
            {"selector": {"object_name": "n"}},
            {"selector": {"object_name": "n"}, "operation": "set_value"},
        ]

    def test_a_failed_widget_operation_raises(self) -> None:
        """#23: success: false を黙って返さず、WidgetOperationError にする。"""
        failure = {
            "success": False,
            "error": "value_not_applied",
            "requested": 150,
            "value_after": 99,
            "widget": {"class": "QSpinBox", "object_name": "n"},
        }
        e2e, _inner = _make_client([failure, {"success": False, "error": "widget_disabled"}])
        with pytest.raises(WidgetOperationError) as info:
            e2e.set_value({"object_name": "n"}, 150)
        assert info.value.error == "value_not_applied"
        assert info.value.widget == {"class": "QSpinBox", "object_name": "n"}
        assert info.value.result["value_after"] == 99
        assert "value_not_applied" in str(info.value)
        with pytest.raises(WidgetOperationError, match="widget_disabled"):
            e2e.click_widget({"object_name": "b"})

    def test_canvas_sends_mouse_and_key_params(self) -> None:
        """#26: Canvas の道具は既定の引数を送らず、指定したものだけ送る。"""
        e2e, inner = _make_client([{"success": True}] * 8)
        canvas = e2e.canvas()
        canvas.click((1.0, 2.0))
        canvas.right_click((1.0, 2.0), wait=False)
        canvas.dblclick((1, 2), modifiers=["shift"])
        canvas.drag([(0, 0), (5, 5)], steps=2)
        canvas.wheel((1, 2), -2)
        canvas.press_key("Escape")
        canvas.press_key("Space", action="press")
        canvas.type_text("90")
        sent = [(c.args[0], c.args[1]) for c in inner.call.await_args_list]
        assert sent == [
            ("qgis_canvas_mouse", {"action": "click", "point": [1.0, 2.0]}),
            (
                "qgis_canvas_mouse",
                {"action": "click", "point": [1.0, 2.0], "button": "right", "wait": False},
            ),
            ("qgis_canvas_mouse", {"action": "double", "point": [1, 2], "modifiers": ["shift"]}),
            ("qgis_canvas_mouse", {"action": "drag", "points": [[0, 0], [5, 5]], "steps": 2}),
            ("qgis_canvas_mouse", {"action": "wheel", "point": [1, 2], "delta": -2}),
            ("qgis_press_key", {"key": "Escape"}),
            ("qgis_press_key", {"key": "Space", "action": "press"}),
            ("qgis_press_key", {"text": "90", "target": "focus"}),
        ]

    def test_canvas_passes_its_selector_and_crs(self) -> None:
        e2e, inner = _make_client([{"success": True}, {"success": True}])
        mini = e2e.canvas({"object_name": "mini"}, crs="EPSG:4326")
        mini.click((139.7, 35.6))
        mini.press_key("Escape")
        sent = [c.args[1] for c in inner.call.await_args_list]
        assert sent == [
            {
                "action": "click",
                "point": [139.7, 35.6],
                "crs": "EPSG:4326",
                "canvas": {"object_name": "mini"},
            },
            {"key": "Escape", "canvas": {"object_name": "mini"}},
        ]

    def test_canvas_takes_pixels_without_its_crs(self) -> None:
        e2e, inner = _make_client([{"success": True}])
        e2e.canvas(crs="EPSG:4326").click((10, 20), pixel=True)
        assert inner.call.await_args_list[0].args[1] == {
            "action": "click",
            "point": [10, 20],
            "pixel": True,
        }

    def test_read_rows_joins_the_pages(self) -> None:
        """#36: Worker は 1 回に 1000 行まで。続きを読んでつなぐ。"""
        page = {"success": True, "columns": ["a"], "row_count": 2500}
        e2e, inner = _make_client(
            [
                {**page, "rows": [[i] for i in range(1000)], "start": 0},
                {**page, "rows": [[i] for i in range(1000, 2000)], "start": 1000},
                {**page, "rows": [[i] for i in range(2000, 2500)], "start": 2000},
            ]
        )
        result = e2e.read_rows({"object_name": "t"}, role="user")
        assert [r[0] for r in result["rows"]] == list(range(2500))
        assert result["columns"] == ["a"]
        assert result["row_count"] == 2500
        starts = [c.args[1]["start"] for c in inner.call.await_args_list]
        assert starts == [0, 1000, 2000]
        assert inner.call.await_args_list[0].args[1]["role"] == "user"

    def test_read_rows_stops_at_max_rows(self) -> None:
        page = {"success": True, "row_count": 5000, "start": 10}
        e2e, inner = _make_client([{**page, "rows": [[1]] * 30}])
        result = e2e.read_rows({"object_name": "t"}, start=10, max_rows=30, path=["道路"])
        assert len(result["rows"]) == 30
        assert inner.call.await_args_list[0].args[1] == {
            "selector": {"object_name": "t"},
            "start": 10,
            "role": "display",
            "max_rows": 30,
            "path": ["道路"],
        }

    def test_close_widget_passes_the_selector_and_raises_on_failure(self) -> None:
        """#34"""
        e2e, inner = _make_client([{"success": True, "closed": True}])
        assert e2e.close_widget({"title": "属性"}, wait=False)["closed"] is True
        assert inner.call.await_args_list[0].args[:2] == (
            "qgis_close_widget",
            {"selector": {"title": "属性"}, "wait": False},
        )
        e2e, _ = _make_client([{"success": False, "error": "widget_not_closable"}])
        with pytest.raises(WidgetOperationError, match="widget_not_closable"):
            e2e.close_widget({"title": "QGIS"})

    def test_a_failed_canvas_operation_raises(self) -> None:
        e2e, _inner = _make_client([{"success": False, "error": "point_outside_canvas"}])
        with pytest.raises(WidgetOperationError, match="point_outside_canvas"):
            e2e.canvas().click((1e9, 0))

    def test_kind_and_cell_are_sent_only_when_given(self) -> None:
        """#24: 既定の呼び出しの形は変えず、kind が左以外・cell があるときだけ足す。"""
        e2e, inner = _make_client([{"success": True}] * 3)
        sel = {"object_name": "t"}
        e2e.click_widget(sel)
        e2e.click_widget(sel, kind="double", cell={"text": "beta", "column": "名前"})
        e2e.click_widget(sel, kind="right", cell=2, wait=False)
        sent = [c.args[1] for c in inner.call.await_args_list]
        assert sent == [
            {"selector": sel},
            {"selector": sel, "kind": "double", "cell": {"text": "beta", "column": "名前"}},
            {"selector": sel, "kind": "right", "cell": 2, "wait": False},
        ]

    def test_verify_false_is_sent_only_when_given(self) -> None:
        e2e, inner = _make_client([{"success": True}, {"success": True}])
        e2e.fill({"object_name": "n"}, 1, verify=False)
        e2e.fill({"object_name": "n"}, 1)
        sent = [c.args[1] for c in inner.call.await_args_list]
        assert sent == [
            {"selector": {"object_name": "n"}, "value": 1, "verify": False},
            {"selector": {"object_name": "n"}, "value": 1},
        ]

    def test_wait_false_is_sent_only_when_given(self) -> None:
        """#21: 既定の呼び出しの形は変えず、``wait=False`` のときだけ足す。"""
        e2e, inner = _make_client()
        sel = {"object_name": "b"}
        e2e.click_widget(sel, wait=False)
        e2e.select(sel, 1, wait=False)
        e2e.select_features("layerA", "id = 1", wait=False)
        e2e.set_canvas_extent(1.0, 2.0, 3.0, 4.0, wait=False)
        sent = [(c.args[0], c.args[1]) for c in inner.call.await_args_list]
        assert sent == [
            ("qgis_click_widget", {"selector": sel, "wait": False}),
            ("qgis_select", {"selector": sel, "value": 1, "wait": False}),
            (
                "qgis_select_features",
                {"layer_name": "layerA", "expression": "id = 1", "wait": False},
            ),
            (
                "qgis_set_canvas_extent",
                {"xmin": 1.0, "ymin": 2.0, "xmax": 3.0, "ymax": 4.0, "wait": False},
            ),
        ]

    def test_screenshot_no_args(self) -> None:
        e2e, inner = _make_client()
        e2e.screenshot()
        inner.call.assert_awaited_once_with("qgis_screenshot", {"overwrite": True}, instance=None)

    def test_render_map_sends_only_given_params_and_the_flags(self) -> None:
        e2e, inner = _make_client()
        e2e.render_map(extent=(0, 1, 2, 3), width=320, height=240, layers=["L1"])
        inner.call.assert_awaited_once_with(
            "qgis_render_map",
            {
                "antialiasing": True,
                "draw_labels": True,
                "draw_selection": True,
                "overwrite": True,
                "extent": [0, 1, 2, 3],
                "width": 320,
                "height": 240,
                "layers": ["L1"],
            },
            instance=None,
        )

    def test_screenshot_full_args(self) -> None:
        e2e, inner = _make_client()
        e2e.screenshot(output_path="C:/tmp/x.png", width=800, height=600)
        inner.call.assert_awaited_once_with(
            "qgis_screenshot",
            {"overwrite": True, "output_path": "C:/tmp/x.png", "width": 800, "height": 600},
            instance=None,
        )

    def test_get_canvas_extent(self) -> None:
        e2e, inner = _make_client()
        e2e.get_canvas_extent()
        inner.call.assert_awaited_once_with("qgis_get_canvas_extent", {}, instance=None)

    def test_set_canvas_extent(self) -> None:
        e2e, inner = _make_client()
        e2e.set_canvas_extent(1.0, 2.0, 3.0, 4.0, instance="i")
        inner.call.assert_awaited_once_with(
            "qgis_set_canvas_extent",
            {"xmin": 1.0, "ymin": 2.0, "xmax": 3.0, "ymax": 4.0},
            instance="i",
        )

    def test_get_selected_features_default_limit(self) -> None:
        e2e, inner = _make_client()
        e2e.get_selected_features("layerA")
        inner.call.assert_awaited_once_with(
            "qgis_get_selected_features",
            {"layer_name": "layerA", "limit": 100},
            instance=None,
        )

    def test_get_selected_features_explicit_limit(self) -> None:
        e2e, inner = _make_client()
        e2e.get_selected_features("layerA", limit=10)
        inner.call.assert_awaited_once_with(
            "qgis_get_selected_features",
            {"layer_name": "layerA", "limit": 10},
            instance=None,
        )

    def test_select_features(self) -> None:
        e2e, inner = _make_client()
        e2e.select_features("layerA", "id = 1")
        inner.call.assert_awaited_once_with(
            "qgis_select_features",
            {"layer_name": "layerA", "expression": "id = 1"},
            instance=None,
        )

    def test_get_layer_info(self) -> None:
        e2e, inner = _make_client()
        e2e.get_layer_info("layerA")
        inner.call.assert_awaited_once_with(
            "qgis_get_layer_info", {"layer_name": "layerA"}, instance=None
        )


# ============================================================
# wait_for_modal / wait_for_modal_closed
# ============================================================


class TestWaitForReady:
    """`wait_for_ready`: 一覧に載るだけでなく、往復が返って初めて ready。"""

    @staticmethod
    def _info(
        instance_id: str = "w-1",
        *,
        label: str = "A",
        state: str = "active",
        project: str | None = None,
        launch_token: str | None = None,
    ) -> InstanceInfo:
        return InstanceInfo(
            instance_id=instance_id,
            label=label,
            pid=1,
            project=project,
            launch_token=launch_token,
            state=state,
        )

    def test_waits_for_active_then_probes_a_round_trip(self) -> None:
        e2e, inner = _make_client()
        inner.list_instances = AsyncMock(
            side_effect=[
                [],
                [self._info(state="unresponsive")],
                [self._info()],
            ]
        )
        assert e2e.wait_for_ready(timeout_s=5.0, poll_interval_s=0.01) == "w-1"
        # unresponsive の間は probe を撃たない（ソケットに溜めない）
        assert inner.call.await_count == 1
        assert inner.call.await_args.args[0] == "qgis_get_canvas_extent"
        assert inner.call.await_args.kwargs["instance"] == "w-1"

    def test_selector_picks_the_matching_instance(self) -> None:
        e2e, inner = _make_client()
        inner.list_instances = AsyncMock(
            return_value=[
                self._info("w-other", label="B", launch_token="lt-other"),
                self._info("w-mine", label="A", launch_token="lt-mine"),
            ]
        )
        assert e2e.wait_for_ready("lt-mine", timeout_s=5.0, poll_interval_s=0.01) == "w-mine"
        assert inner.call.await_args.kwargs["instance"] == "w-mine"

    def test_rejected_registration_fails_without_waiting(self) -> None:
        """#13: Hub が断った Worker は来ないので、待ち時間を待たずに理由付きで失敗する。"""
        e2e, inner = _make_client()
        inner.list_instances = AsyncMock(return_value=[])
        inner.list_rejected = AsyncMock(
            return_value=[
                RejectedRegistration(
                    launch_token="lt-mine",
                    pid=4321,
                    label="x" * 200,
                    code="label_conflict",
                    message="Invalid label: too_long",
                )
            ]
        )
        started = time.monotonic()
        with pytest.raises(RegistrationRejectedError) as excinfo:
            e2e.wait_for_ready("lt-mine", timeout_s=30.0, poll_interval_s=0.01)
        assert time.monotonic() - started < 2.0
        assert excinfo.value.rejection.pid == 4321
        assert "too_long" in str(excinfo.value)

    def test_on_poll_can_stop_the_wait(self) -> None:
        """起こしたプロセスが失敗して終わったときなどに、timeout_s を待たずに打ち切れる。"""
        e2e, inner = _make_client()
        inner.list_instances = AsyncMock(return_value=[])
        polls: list[int] = []

        def on_poll() -> None:
            polls.append(1)
            if len(polls) == 3:
                raise RuntimeError("launcher exited")

        started = time.monotonic()
        with pytest.raises(RuntimeError, match="launcher exited"):
            e2e.wait_for_ready("lt-mine", timeout_s=30.0, poll_interval_s=0.01, on_poll=on_poll)
        assert time.monotonic() - started < 2.0
        assert len(polls) == 3

    def test_on_poll_is_not_called_once_ready(self) -> None:
        e2e, inner = _make_client()
        inner.list_instances = AsyncMock(return_value=[self._info()])
        polls: list[int] = []
        assert e2e.wait_for_ready(timeout_s=5.0, on_poll=lambda: polls.append(1)) == "w-1"
        assert polls == []

    def test_someone_elses_rejection_is_ignored(self) -> None:
        e2e, inner = _make_client()
        inner.list_instances = AsyncMock(
            side_effect=[[], [self._info("w-mine", launch_token="lt-mine")]]
        )
        inner.list_rejected = AsyncMock(
            return_value=[
                RejectedRegistration(
                    launch_token="lt-other", pid=1, label="@x", code="label_conflict", message=""
                )
            ]
        )
        assert e2e.wait_for_ready("lt-mine", timeout_s=5.0, poll_interval_s=0.01) == "w-mine"

    def test_require_project_waits_for_the_load_to_finish(self) -> None:
        """ready（GUI が空いた）と「プロジェクトが読めた」は別。"""
        e2e, inner = _make_client()
        inner.list_instances = AsyncMock(
            side_effect=[
                [self._info(project=None)],
                [self._info(project=None)],
                [self._info(project="D:/work/city.qgz")],
            ]
        )
        got = e2e.wait_for_ready(timeout_s=5.0, poll_interval_s=0.01, require_project=True)
        assert got == "w-1"
        # project が無い間は probe すら撃たない
        assert inner.call.await_count == 1

    def test_business_error_from_the_probe_still_counts_as_ready(self) -> None:
        """Worker が応答した以上、コマンドが何を返そうと経路は通っている。"""
        e2e, inner = _make_client()
        inner.list_instances = AsyncMock(return_value=[self._info()])
        inner.call = AsyncMock(
            side_effect=RequestError(
                Error(code=ErrorCode.INVALID_COMMAND, message="unknown command")
            )
        )
        assert e2e.wait_for_ready(timeout_s=5.0, poll_interval_s=0.01) == "w-1"

    def test_timeout_reports_what_it_saw(self) -> None:
        e2e, inner = _make_client()
        inner.list_instances = AsyncMock(return_value=[self._info(state="unresponsive")])
        with pytest.raises(TimeoutError) as ei:
            e2e.wait_for_ready(timeout_s=0.2, poll_interval_s=0.05)
        assert "unresponsive" in str(ei.value)
        assert inner.call.await_count == 0


class TestWaitForModal:
    def test_returns_when_modal_appears(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # 1 回目: modal なし、2 回目: タイトル合致 modal が出現
        snapshots = [
            {"active_modal": None, "visible_dialogs": [], "active_window": None},
            {
                "active_modal": {
                    "class": "QDialog",
                    "object_name": "",
                    "title": "Confirm Save",
                    "visible": True,
                },
                "visible_dialogs": [],
                "active_window": None,
            },
        ]
        e2e, _ = _make_client(call_results=snapshots)
        # sleep をスキップしてテスト高速化
        monkeypatch.setattr(time, "sleep", lambda *_: None)

        result = e2e.wait_for_modal("Confirm", timeout_s=1.0, poll_interval_s=0.01)
        assert result["title"] == "Confirm Save"

    def test_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # 常に modal なし
        e2e, inner = _make_client()
        inner.call = AsyncMock(
            return_value={
                "active_modal": None,
                "visible_dialogs": [],
                "active_window": None,
            }
        )
        monkeypatch.setattr(time, "sleep", lambda *_: None)

        with pytest.raises(TimeoutError):
            e2e.wait_for_modal("Nope", timeout_s=0.05, poll_interval_s=0.01)

    def test_title_substring_match(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # 部分一致で hit すること
        e2e, inner = _make_client()
        inner.call = AsyncMock(
            return_value={
                "active_modal": {
                    "title": "Save Project As...",
                    "class": "QDialog",
                    "object_name": "",
                    "visible": True,
                },
                "visible_dialogs": [],
                "active_window": None,
            }
        )
        monkeypatch.setattr(time, "sleep", lambda *_: None)

        result = e2e.wait_for_modal("Save Project", timeout_s=1.0)
        assert "Save Project" in result["title"]


class TestWaitForPopup:
    """#27: ポップアップが出るまで / 閉じるまで待つ（wait_for_modal と同じ形）。"""

    @staticmethod
    def _snap(popup: dict[str, Any] | None) -> dict[str, Any]:
        return {"active_modal": None, "active_popup": popup, "visible_dialogs": []}

    def test_returns_the_popup_once_it_appears(self, monkeypatch: pytest.MonkeyPatch) -> None:
        menu = {"class": "QMenu", "title": "Layer", "menu_items": [{"text": "Copy"}]}
        e2e, inner = _make_client(call_results=[self._snap(None), self._snap(menu)])
        monkeypatch.setattr(time, "sleep", lambda *_: None)

        assert e2e.wait_for_popup(timeout_s=1.0) == menu
        # include_main_window は要らない（ポップアップは独立した root）
        assert inner.call.await_args_list[0].args[1]["include_main_window"] is False

    def test_title_contains_ignores_mnemonics(self, monkeypatch: pytest.MonkeyPatch) -> None:
        menu = {"class": "QMenu", "title": "Add &Layer"}
        e2e, _ = _make_client(call_results=[self._snap(menu)])
        monkeypatch.setattr(time, "sleep", lambda *_: None)

        assert e2e.wait_for_popup("Add Layer", timeout_s=1.0)["title"] == "Add &Layer"

    def test_title_contains_waits_for_the_right_menu(self, monkeypatch: pytest.MonkeyPatch) -> None:
        other = {"class": "QMenu", "title": "Edit"}
        menu = {"class": "QMenu", "title": "Layer actions"}
        e2e, _ = _make_client(call_results=[self._snap(other), self._snap(menu)])
        monkeypatch.setattr(time, "sleep", lambda *_: None)

        assert e2e.wait_for_popup("Layer", timeout_s=1.0)["title"] == "Layer actions"

    def test_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        e2e, inner = _make_client()
        inner.call = AsyncMock(return_value=self._snap(None))
        monkeypatch.setattr(time, "sleep", lambda *_: None)

        with pytest.raises(TimeoutError, match="No popup with title containing 'X'"):
            e2e.wait_for_popup("X", timeout_s=0.05, poll_interval_s=0.01)

    def test_closed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        menu = {"class": "QMenu", "title": "Layer"}
        e2e, inner = _make_client(call_results=[self._snap(menu), self._snap(None)])
        monkeypatch.setattr(time, "sleep", lambda *_: None)
        e2e.wait_for_popup_closed(timeout_s=1.0, poll_interval_s=0.01)

        inner.call = AsyncMock(return_value=self._snap(menu))
        with pytest.raises(TimeoutError, match="did not close"):
            e2e.wait_for_popup_closed(timeout_s=0.05, poll_interval_s=0.01)


class TestWaitForModalClosed:
    def test_returns_when_modal_disappears(self, monkeypatch: pytest.MonkeyPatch) -> None:
        snapshots = [
            {
                "active_modal": {"title": "X", "class": "QDialog", "object_name": ""},
                "visible_dialogs": [],
                "active_window": None,
            },
            {"active_modal": None, "visible_dialogs": [], "active_window": None},
        ]
        e2e, _ = _make_client(call_results=snapshots)
        monkeypatch.setattr(time, "sleep", lambda *_: None)

        # 例外なく返ること
        e2e.wait_for_modal_closed(timeout_s=1.0, poll_interval_s=0.01)

    def test_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        e2e, inner = _make_client()
        inner.call = AsyncMock(
            return_value={
                "active_modal": {
                    "title": "stuck",
                    "class": "QDialog",
                    "object_name": "",
                },
                "visible_dialogs": [],
                "active_window": None,
            }
        )
        monkeypatch.setattr(time, "sleep", lambda *_: None)

        with pytest.raises(TimeoutError):
            e2e.wait_for_modal_closed(timeout_s=0.05, poll_interval_s=0.01)


# ============================================================
# wait_for_widget
# ============================================================


class TestWaitForWidget:
    def _snapshot_with_button(self, *, visible: bool) -> dict[str, Any]:
        return {
            "active_modal": {
                "class": "QDialog",
                "object_name": "dlg",
                "title": "Test",
                "visible": True,
                "children": [
                    {
                        "class": "QPushButton",
                        "object_name": "btnOk",
                        "text": "OK",
                        "visible": visible,
                    }
                ],
            },
            "visible_dialogs": [],
            "active_window": None,
        }

    def test_returns_visible_widget(self, monkeypatch: pytest.MonkeyPatch) -> None:
        snapshots = [
            # 1 回目: button 不在
            {
                "active_modal": {
                    "class": "QDialog",
                    "object_name": "dlg",
                    "visible": True,
                    "children": [],
                },
                "visible_dialogs": [],
                "active_window": None,
            },
            # 2 回目: button 出現
            self._snapshot_with_button(visible=True),
        ]
        e2e, _ = _make_client(call_results=snapshots)
        monkeypatch.setattr(time, "sleep", lambda *_: None)

        result = e2e.wait_for_widget(
            {"class": "QPushButton", "object_name": "btnOk"},
            timeout_s=1.0,
            poll_interval_s=0.01,
        )
        assert result["object_name"] == "btnOk"

    def test_returns_when_widget_hidden(self, monkeypatch: pytest.MonkeyPatch) -> None:
        snapshots = [
            self._snapshot_with_button(visible=True),
            self._snapshot_with_button(visible=False),
        ]
        e2e, _ = _make_client(call_results=snapshots)
        monkeypatch.setattr(time, "sleep", lambda *_: None)

        result = e2e.wait_for_widget(
            {"class": "QPushButton", "object_name": "btnOk"},
            visible=False,
            timeout_s=1.0,
            poll_interval_s=0.01,
        )
        # visible=False 時は dict が返る（空 or 該当 node）
        assert isinstance(result, dict)

    def test_timeout_when_never_appears(self, monkeypatch: pytest.MonkeyPatch) -> None:
        e2e, inner = _make_client()
        inner.call = AsyncMock(
            return_value={
                "active_modal": None,
                "visible_dialogs": [],
                "active_window": None,
            }
        )
        monkeypatch.setattr(time, "sleep", lambda *_: None)

        with pytest.raises(TimeoutError):
            e2e.wait_for_widget(
                {"class": "QPushButton"},
                timeout_s=0.05,
                poll_interval_s=0.01,
            )


# ============================================================
# _find_in_snapshot helper
# ============================================================


class TestFindInSnapshot:
    def test_finds_in_active_modal_children(self) -> None:
        snap = {
            "active_modal": {
                "class": "QDialog",
                "object_name": "dlg",
                "children": [
                    {"class": "QLabel", "object_name": "lbl", "text": "Hi"},
                    {"class": "QPushButton", "object_name": "ok", "text": "OK"},
                ],
            },
            "visible_dialogs": [],
            "active_window": None,
        }
        node = _find_in_snapshot(snap, {"class": "QPushButton"})
        assert node is not None
        assert node["object_name"] == "ok"

    def test_finds_a_menu_item_of_the_active_popup(self) -> None:
        """#22: 開いているメニューの項目（menu_items）も、`&` 抜きの文言で探す。"""
        snap = {
            "active_modal": None,
            "active_popup": {
                "class": "QMenu",
                "object_name": "layerMenu",
                "menu_items": [
                    {"class": "QAction", "separator": True},
                    {
                        "class": "QAction",
                        "object_name": "",
                        "text": "&Copy",
                        "enabled": True,
                        "menu_item": True,
                    },
                ],
            },
            "visible_dialogs": [],
            "active_window": None,
        }
        node = _find_in_snapshot(snap, {"class": "QAction", "text": "Copy"})
        assert node is not None
        assert node["enabled"] is True

    def test_returns_none_when_no_match(self) -> None:
        snap = {
            "active_modal": None,
            "visible_dialogs": [],
            "active_window": None,
        }
        assert _find_in_snapshot(snap, {"class": "QPushButton"}) is None

    def test_skips_truncated_subtree(self) -> None:
        snap = {
            "active_modal": {
                "class": "QDialog",
                "object_name": "dlg",
                "children": [{"_truncated": True, "remaining": "?"}],
            },
            "visible_dialogs": [],
            "active_window": None,
        }
        # _truncated ノードは selector keys を持たないので素のマッチでは
        # 当たらない（class None != "QPushButton"）。クラッシュしないことの確認。
        assert _find_in_snapshot(snap, {"class": "QPushButton"}) is None

    def test_searches_main_window(self) -> None:
        snap = {
            "active_modal": None,
            "visible_dialogs": [],
            "active_window": None,
            "main_window": {
                "class": "QgisApp",
                "object_name": "QgisApp",
                "children": [
                    {"class": "QToolButton", "object_name": "tb", "text": "Tool"},
                ],
            },
        }
        node = _find_in_snapshot(snap, {"object_name": "tb"})
        assert node is not None
        assert node["class"] == "QToolButton"


class TestFindInSnapshotLabelPlaceholder:
    """ADR-0002 Roadmap "getByLabel / getByPlaceholder" の snapshot 側パリティ。

    live tree 側 `_find_widget` でも同じ key を扱えるが、こちらは snapshot ノード
    に `label` / `placeholder` フィールドが populate されていることが前提
    （Worker 側 ``_describe_widget`` が ``QLabel.buddy()`` 経由で付与する）。
    """

    def test_match_by_label(self) -> None:
        # snapshot に `label` が populate されているケース（Worker が buddy 経由で
        # 付与した想定）
        snap = {
            "active_modal": {
                "class": "QDialog",
                "children": [
                    {
                        "class": "QLineEdit",
                        "object_name": "",
                        "label": "Username",
                    },
                    {
                        "class": "QLineEdit",
                        "object_name": "",
                        "label": "Password",
                    },
                ],
            },
            "visible_dialogs": [],
            "active_window": None,
        }
        node = _find_in_snapshot(snap, {"label": "Password"})
        assert node is not None
        assert node["label"] == "Password"

    def test_match_by_placeholder(self) -> None:
        snap = {
            "active_modal": {
                "class": "QDialog",
                "children": [
                    {
                        "class": "QLineEdit",
                        "object_name": "name",
                        "placeholder": "Enter your name",
                    },
                    {
                        "class": "QLineEdit",
                        "object_name": "email",
                        "placeholder": "user@example.com",
                    },
                ],
            },
            "visible_dialogs": [],
            "active_window": None,
        }
        node = _find_in_snapshot(snap, {"placeholder": "user@example.com"})
        assert node is not None
        assert node["object_name"] == "email"

    def test_label_combines_with_class(self) -> None:
        snap = {
            "active_modal": {
                "class": "QDialog",
                "children": [
                    {"class": "QLabel", "label": "Username", "text": "Username"},
                    {
                        "class": "QLineEdit",
                        "object_name": "",
                        "label": "Username",
                    },
                ],
            },
            "visible_dialogs": [],
            "active_window": None,
        }
        # AND セマンティクスで input だけ取れる
        node = _find_in_snapshot(snap, {"label": "Username", "class": "QLineEdit"})
        assert node is not None
        assert node["class"] == "QLineEdit"


class TestFindInSnapshotChain:
    """ADR-0002 Roadmap "Locator chain": ``_scope_chain`` の snapshot 側パリティ。

    `_find_in_snapshot` が selector の ``_scope_chain`` キーを順に解決し、
    最深 node の subtree に leaf を適用することを検証する。
    """

    def _nested_snapshot(self) -> dict[str, Any]:
        return {
            "active_modal": {
                "class": "QDialog",
                "object_name": "wizard",
                "children": [
                    {
                        "class": "QGroupBox",
                        "object_name": "step1",
                        "children": [
                            {
                                "class": "QLineEdit",
                                "object_name": "name",
                                "text": "alice",
                            },
                        ],
                    },
                    {
                        "class": "QGroupBox",
                        "object_name": "step2",
                        "children": [
                            {
                                "class": "QLineEdit",
                                "object_name": "name",
                                "text": "bob",
                            },
                        ],
                    },
                ],
            },
            "visible_dialogs": [],
            "active_window": None,
        }

    def test_chain_resolves_step_then_leaf(self) -> None:
        # step1 配下の name input を取る
        result = _find_in_snapshot(
            self._nested_snapshot(),
            {
                "object_name": "name",
                "_scope_chain": [{"object_name": "step1"}],
            },
        )
        assert result is not None
        assert result["text"] == "alice"

        # step2 配下の name input を取る
        result = _find_in_snapshot(
            self._nested_snapshot(),
            {
                "object_name": "name",
                "_scope_chain": [{"object_name": "step2"}],
            },
        )
        assert result is not None
        assert result["text"] == "bob"

    def test_chain_step_not_found_returns_none(self) -> None:
        result = _find_in_snapshot(
            self._nested_snapshot(),
            {
                "object_name": "name",
                "_scope_chain": [{"object_name": "nonexistent"}],
            },
        )
        assert result is None

    def test_chain_leaf_not_found_returns_none(self) -> None:
        result = _find_in_snapshot(
            self._nested_snapshot(),
            {
                "object_name": "absent_field",
                "_scope_chain": [{"object_name": "step1"}],
            },
        )
        assert result is None

    def test_deep_chain(self) -> None:
        # wizard > step1 > name を 2 段ネストで取る
        result = _find_in_snapshot(
            self._nested_snapshot(),
            {
                "object_name": "name",
                "_scope_chain": [
                    {"object_name": "wizard"},
                    {"object_name": "step1"},
                ],
            },
        )
        assert result is not None
        assert result["text"] == "alice"

    def test_chain_isolates_strict_mode(self) -> None:
        """chain 経由なら同名 widget が複数 subtree にあっても OK
        （各 subtree で 1 件ずつなので ambiguous にならない）。"""
        # snapshot には name input が 2 つあるが、step1 配下では 1 つだけ
        result = _find_in_snapshot(
            self._nested_snapshot(),
            {
                "object_name": "name",
                "_scope_chain": [{"object_name": "step1"}],
            },
        )
        assert result is not None
        assert result["text"] == "alice"


class TestFindInSnapshotStrictMode:
    """ADR-0002 §8.1 strict mode の snapshot 側パリティ。

    live tree 側 `_find_widget` と同じ semantics で `index` 未指定 + 複数マッチ
    を扱う（snapshot 側は None を返す = 「見つからなかった」扱い、live tree 側は
    diagnostics 付きで selector_ambiguous）。共通ロジックは
    `qgis_puppeteer.selector_match.resolve_with_index`。
    """

    def _multi_match_snapshot(self) -> dict[str, Any]:
        return {
            "active_modal": {
                "class": "QDialog",
                "object_name": "dlg",
                "children": [
                    {"class": "QPushButton", "object_name": "ok", "text": "OK"},
                    {
                        "class": "QPushButton",
                        "object_name": "cancel",
                        "text": "Cancel",
                    },
                    {"class": "QPushButton", "object_name": "apply", "text": "Apply"},
                ],
            },
            "visible_dialogs": [],
            "active_window": None,
        }

    def test_multi_match_without_index_returns_none(self) -> None:
        # strict mode: 複数マッチ + index 未指定 → None
        result = _find_in_snapshot(self._multi_match_snapshot(), {"class": "QPushButton"})
        assert result is None

    def test_multi_match_with_explicit_index_picks_nth(self) -> None:
        # index=1 → 2 番目の QPushButton (cancel) が返る
        result = _find_in_snapshot(
            self._multi_match_snapshot(),
            {"class": "QPushButton", "index": 1},
        )
        assert result is not None
        assert result["object_name"] == "cancel"

    def test_multi_match_with_index_zero_opts_out_of_strict(self) -> None:
        # index=0 を明示すれば旧挙動互換（先頭採用）
        result = _find_in_snapshot(
            self._multi_match_snapshot(),
            {"class": "QPushButton", "index": 0},
        )
        assert result is not None
        assert result["object_name"] == "ok"

    def test_single_match_works_without_index(self) -> None:
        # 1 件しかなければ index 未指定でも返る
        snap = {
            "active_modal": {
                "class": "QDialog",
                "children": [
                    {"class": "QPushButton", "object_name": "ok", "text": "OK"},
                    {"class": "QLabel", "text": "hello"},
                ],
            },
            "visible_dialogs": [],
            "active_window": None,
        }
        result = _find_in_snapshot(snap, {"class": "QPushButton"})
        assert result is not None
        assert result["object_name"] == "ok"

    def test_index_out_of_range_returns_none(self) -> None:
        result = _find_in_snapshot(
            self._multi_match_snapshot(),
            {"class": "QPushButton", "index": 99},
        )
        assert result is None


# ============================================================
# wait_for_project_loaded（モーダル検知付き）
# ============================================================


class TestWaitForProjectLoaded:
    """`wait_for_project_loaded` は `snapshot_ui` → `list_layers` を順に poll。

    - 非空 layers が返れば成功
    - `active_modal` が見つかれば `ModalBlockedError`
    - どちらも満たさず timeout なら `TimeoutError`
    """

    def test_returns_when_layers_appear(self) -> None:
        # 1 周目: snapshot(modal なし) → list_layers(空)、2 周目で layers 非空
        e2e, inner = _make_client(
            call_results=[
                {"active_modal": None, "main_window": {}},
                {"layers": [], "count": 0},
                {"active_modal": None, "main_window": {}},
                {"layers": [{"name": "buildings"}], "count": 1},
            ]
        )
        result = e2e.wait_for_project_loaded(timeout_s=2.0, poll_interval_s=0.01)
        assert result["count"] == 1
        # snapshot と list_layers それぞれ 2 回ずつ = 計 4 回 call
        assert inner.call.call_count == 4

    def test_raises_modal_blocked_when_modal_detected(self) -> None:
        e2e, _inner = _make_client(
            call_results=[
                {
                    "active_modal": {
                        "class": "LoginDialog",
                        "title": "ログイン",
                        "object_name": "login_dialog",
                    },
                }
            ]
        )
        with pytest.raises(ModalBlockedError) as excinfo:
            e2e.wait_for_project_loaded(timeout_s=2.0, poll_interval_s=0.01)
        assert excinfo.value.modal["title"] == "ログイン"
        assert "ログイン" in str(excinfo.value)

    def test_timeout_when_layers_stay_empty(self) -> None:
        # snapshot(modal なし) → list_layers(空) を繰り返し返す。
        # 実時間で timeout_s に達するまで poll が続く想定なので call 結果を多めに用意。
        call_results: list[Any] = [
            {"active_modal": None, "main_window": {}},
            {"layers": [], "count": 0},
        ] * 100
        e2e, _inner = _make_client(call_results=call_results)
        with pytest.raises(TimeoutError) as excinfo:
            e2e.wait_for_project_loaded(timeout_s=0.2, poll_interval_s=0.05)
        assert "Project did not finish loading" in str(excinfo.value)


# ============================================================
# B5a: action recorder の wire-up（call() が record する）
# ============================================================


class TestActionRecorderWireup:
    """``set_recorder()`` 後の ``call(...)`` で recorder が timeline を蓄積するか。"""

    def _attach(self, e2e: E2EAutomationClient) -> Any:
        from pytest_qgis_puppeteer._action_recorder import ActionRecorder

        rec = ActionRecorder()
        e2e.set_recorder(rec)
        return rec

    def test_get_recorder_initially_none(self) -> None:
        e2e = E2EAutomationClient(hub_file="unused-hub.json")
        assert e2e.get_recorder() is None

    def test_set_and_get_recorder(self) -> None:
        e2e = E2EAutomationClient(hub_file="unused-hub.json")
        rec = self._attach(e2e)
        assert e2e.get_recorder() is rec

    def test_call_records_success(self) -> None:
        e2e, inner = _make_client(call_results=[{"layers": ["a"], "count": 1}])
        rec = self._attach(e2e)
        result = e2e.list_layers()
        assert result == {"layers": ["a"], "count": 1}
        actions = rec.actions()
        assert len(actions) == 1
        assert actions[0].command == "qgis_list_layers"
        assert actions[0].error is None
        assert actions[0].result == {"layers": ["a"], "count": 1}
        assert actions[0].duration_ms >= 0.0

    def test_call_records_error(self) -> None:
        e2e, inner = _make_client(call_results=[RuntimeError("boom")])
        rec = self._attach(e2e)
        with pytest.raises(RuntimeError, match="boom"):
            e2e.list_layers()
        actions = rec.actions()
        assert len(actions) == 1
        assert actions[0].error == {"type": "RuntimeError", "message": "boom"}
        # error 時は result は None
        assert actions[0].result is None

    def test_step_path_attached_to_record(self) -> None:
        e2e, _inner = _make_client(call_results=[{"ok": True}, {"ok": True}])
        rec = self._attach(e2e)
        with e2e.step("ログイン"):
            e2e.click_widget({"object_name": "ok"})
        e2e.click_widget({"object_name": "outside"})
        actions = rec.actions()
        assert actions[0].step_path == ("ログイン",)
        assert actions[1].step_path == ()

    def test_unrecorded_calls_are_left_out(self) -> None:
        """#11: QGIS を閉じるなど、テストの操作ではない呼び出しは記録しない。"""
        e2e, _inner = _make_client(call_results=[{"ok": True}, {"ok": True}, {"ok": True}])
        rec = self._attach(e2e)
        e2e.click_widget({"object_name": "before"})
        with e2e.unrecorded():
            e2e.click_widget({"object_name": "hidden"})
        e2e.click_widget({"object_name": "after"})
        names = [a.params["selector"]["object_name"] for a in rec.actions()]
        assert names == ["before", "after"]
        assert e2e.get_recorder() is rec

    def test_step_without_recorder_is_noop(self) -> None:
        """recorder 未 attach でも ``step()`` 自体は失敗しない（test 側の書きやすさ）。"""
        e2e, _inner = _make_client(call_results=[{"ok": True}])
        # recorder を attach しない
        with e2e.step("anything"):
            e2e.click_widget({"object_name": "x"})
        # 例外が出ないこと、recorder は None のままを確認
        assert e2e.get_recorder() is None

    def test_set_recorder_none_disables_recording(self) -> None:
        e2e, _inner = _make_client(call_results=[{"ok": True}, {"ok": True}])
        rec = self._attach(e2e)
        e2e.list_layers()
        e2e.set_recorder(None)
        e2e.list_layers()
        # 1 件だけ記録されている（detach 後の call は記録されない）
        assert len(rec.actions()) == 1

    def test_instance_recorded_from_use_instance(self) -> None:
        e2e, _inner = _make_client(call_results=[{"ok": True}])
        rec = self._attach(e2e)
        e2e.use_instance("worker-A")
        e2e.list_layers()
        assert rec.actions()[0].instance == "worker-A"

    def test_per_call_instance_overrides_default(self) -> None:
        e2e, _inner = _make_client(call_results=[{"ok": True}])
        rec = self._attach(e2e)
        e2e.use_instance("default-A")
        e2e.list_layers(instance="override-B")
        assert rec.actions()[0].instance == "override-B"


# ============================================================
# B5b: per-action screenshot capture
# ============================================================


class TestPerActionScreenshotCapture:
    """``recorder.screenshot_dir`` 設定下で各 ``call(...)`` 後に screenshot を撮り、
    ``ActionRecord.screenshot_path`` を bundle 相対 path で記録する（ADR-0002 §13.1）。

    実 screenshot ファイルの作成は Worker 側 handler の責務なので、ここでは
    ``screenshot_path`` の値と ``inner.call`` の呼び出し回数だけ検証する。
    """

    def test_screenshot_captured_per_action(self, tmp_path: Any) -> None:
        from pytest_qgis_puppeteer._action_recorder import ActionRecorder

        # 2 件: list_layers の結果 + 内部 screenshot の結果
        e2e, inner = _make_client(call_results=[{"layers": [], "count": 0}, {"saved": True}])
        rec = ActionRecorder()
        rec.set_screenshot_dir(tmp_path / "_pending")
        e2e.set_recorder(rec)

        e2e.list_layers()
        actions = rec.actions()
        # 1 件だけ記録（screenshot capture は再帰防止 flag で recorder.record() しない）
        assert len(actions) == 1
        assert actions[0].command == "qgis_list_layers"
        # screenshot_path は "screenshots/0000.png" の bundle 相対
        assert actions[0].screenshot_path == "screenshots/0000.png"
        # inner.call は 2 回呼ばれた（list_layers + 内部 screenshot）
        assert inner.call.call_count == 2

    def test_no_capture_when_screenshot_dir_unset(self) -> None:
        from pytest_qgis_puppeteer._action_recorder import ActionRecorder

        e2e, inner = _make_client(call_results=[{"layers": [], "count": 0}])
        rec = ActionRecorder()
        # screenshot_dir 未設定
        e2e.set_recorder(rec)
        e2e.list_layers()
        actions = rec.actions()
        assert len(actions) == 1
        assert actions[0].screenshot_path is None
        # inner.call は 1 回だけ（capture が起きないので）
        assert inner.call.call_count == 1

    def test_explicit_screenshot_call_skips_per_action_capture(self, tmp_path: Any) -> None:
        """``qgis_screenshot`` の call そのものでは per-action capture をスキップ。"""
        from pytest_qgis_puppeteer._action_recorder import ActionRecorder

        e2e, inner = _make_client(call_results=[{"saved": True}])
        rec = ActionRecorder()
        rec.set_screenshot_dir(tmp_path / "_pending")
        e2e.set_recorder(rec)

        e2e.screenshot(output_path=str(tmp_path / "user.png"))
        actions = rec.actions()
        # 1 件のみ（per-action は skip）
        assert len(actions) == 1
        assert actions[0].command == "qgis_screenshot"
        # screenshot_path は None（user 自身の screenshot は per-action 対象外）
        assert actions[0].screenshot_path is None
        # inner.call も 1 回（再帰なし）
        assert inner.call.call_count == 1

    def test_capture_failure_does_not_break_call(self, tmp_path: Any) -> None:
        """screenshot 内部 call が失敗しても test 本体の結果は通常通り通る。"""
        from pytest_qgis_puppeteer._action_recorder import ActionRecorder

        # 1 件目: list_layers OK / 2 件目: 内部 screenshot で例外
        e2e, _inner = _make_client(
            call_results=[{"layers": [], "count": 0}, RuntimeError("ss fail")]
        )
        rec = ActionRecorder()
        rec.set_screenshot_dir(tmp_path / "_pending")
        e2e.set_recorder(rec)

        # screenshot 失敗はマスクされる（test 本体は通る）
        result = e2e.list_layers()
        assert result == {"layers": [], "count": 0}
        actions = rec.actions()
        assert len(actions) == 1
        # capture 失敗で screenshot_path=None
        assert actions[0].screenshot_path is None

    def test_error_path_still_records_screenshot_path(self, tmp_path: Any) -> None:
        """call 自体が例外を投げた時も screenshot capture は試行され、
        record の screenshot_path に反映される（失敗時の絵も残る）。"""
        from pytest_qgis_puppeteer._action_recorder import ActionRecorder

        e2e, _inner = _make_client(call_results=[RuntimeError("call fail"), {"saved": True}])
        rec = ActionRecorder()
        rec.set_screenshot_dir(tmp_path / "_pending")
        e2e.set_recorder(rec)

        with pytest.raises(RuntimeError, match="call fail"):
            e2e.list_layers()
        actions = rec.actions()
        assert len(actions) == 1
        assert actions[0].error == {"type": "RuntimeError", "message": "call fail"}
        # error path でも screenshot_path は記録される
        assert actions[0].screenshot_path == "screenshots/0000.png"

    def test_set_screenshot_dir_none_disables_mid_session(self, tmp_path: Any) -> None:
        """途中で ``set_screenshot_dir(None)`` すると以降の record は path=None。"""
        from pytest_qgis_puppeteer._action_recorder import ActionRecorder

        # 1 回目: list_layers OK + screenshot OK / 2 回目: list_layers OK のみ
        e2e, _inner = _make_client(call_results=[{"ok": True}, {"saved": True}, {"ok": True}])
        rec = ActionRecorder()
        rec.set_screenshot_dir(tmp_path / "_pending")
        e2e.set_recorder(rec)

        e2e.list_layers()
        rec.set_screenshot_dir(None)
        e2e.list_layers()
        actions = rec.actions()
        assert len(actions) == 2
        assert actions[0].screenshot_path == "screenshots/0000.png"
        assert actions[1].screenshot_path is None

    def test_pending_dir_is_created(self, tmp_path: Any) -> None:
        """capture 時に pending dir が無ければ作る（plugin 側で作っているはずだが保険）。"""
        from pytest_qgis_puppeteer._action_recorder import ActionRecorder

        e2e, _inner = _make_client(call_results=[{"ok": True}, {"saved": True}])
        rec = ActionRecorder()
        pending = tmp_path / "_pending" / "deeply" / "nested"
        rec.set_screenshot_dir(pending)
        e2e.set_recorder(rec)
        e2e.list_layers()
        # 親ディレクトリは作られる（screenshot 自体はファイル作成は Worker 責務）
        assert pending.exists()


# ============================================================
# execute_python — 値モード（fail-fast、明示 _result）
# ============================================================


class TestExecutePythonValueMode:
    """``execute_python`` は値を返し、失敗は必ず例外にする（silent-wrong 排除）。"""

    _ERR_RESULT = {
        "success": False,
        "error": 'relation "foo" does not exist',
        "traceback": "Traceback ...\npsycopg2.errors.UndefinedTable: ...",
        "stdout": "before\n",
        "stderr": "",
        "permission_level": "whitelist",
        "risk_level": "low",
    }

    def test_returns_captured_value_typed(self) -> None:
        ok = {"success": True, "result_set": True, "result": 0, "result_serializable": True}
        e2e, _inner = _make_client(call_results=[ok])
        assert e2e.execute_python("_result = len(layers)") == 0

    def test_returns_container_value(self) -> None:
        ok = {"success": True, "result_set": True, "result": [1, 2, 3], "result_serializable": True}
        e2e, _inner = _make_client(call_results=[ok])
        assert e2e.execute_python("_result = [1, 2, 3]") == [1, 2, 3]

    def test_no_result_set_returns_none(self) -> None:
        # 副作用専用呼び出し（_result 未代入）は None。
        ok = {"success": True, "result_set": False, "result": None, "result_serializable": True}
        e2e, _inner = _make_client(call_results=[ok])
        assert e2e.execute_python("QgsProject.instance().clear()") is None

    def test_code_exception_raises_worker_code_error(self) -> None:
        e2e, _inner = _make_client(call_results=[dict(self._ERR_RESULT)])
        with pytest.raises(WorkerCodeError) as ei:
            e2e.execute_python("open_dialog()")
        assert "does not exist" in str(ei.value)
        assert ei.value.worker_traceback is not None
        assert "UndefinedTable" in ei.value.worker_traceback
        assert ei.value.stdout == "before\n"

    def test_non_serializable_raises(self) -> None:
        # 直列化不可な _result は repr に化けさせず loud に raise。
        res = {
            "success": True,
            "result_set": True,
            "result": None,
            "result_serializable": False,
            "result_type": "QgsVectorLayer",
            "result_repr": "<QgsVectorLayer: 'roads'>",
        }
        e2e, _inner = _make_client(call_results=[res])
        with pytest.raises(NonSerializableResultError) as ei:
            e2e.execute_python("_result = layer")
        assert ei.value.result_type == "QgsVectorLayer"
        assert "roads" in (ei.value.result_repr or "")

    def test_requires_confirmation_raises(self) -> None:
        confirm = {"success": False, "requires_confirmation": True, "risk_level": "high"}
        e2e, _inner = _make_client(call_results=[confirm])
        with pytest.raises(ConfirmationRequiredError) as ei:
            e2e.execute_python("import os")
        assert ei.value.risk_level == "high"


class TestExecutePythonDetailed:
    """``execute_python_detailed`` は ExecResult を返し、コード失敗で raise しない。"""

    def test_success_exposes_value_and_streams(self) -> None:
        ok = {
            "success": True,
            "result_set": True,
            "result": 5,
            "result_serializable": True,
            "stdout": "hi\n",
            "stderr": "",
        }
        e2e, _inner = _make_client(call_results=[ok])
        r = e2e.execute_python_detailed("_result = 5")
        assert r.success is True
        assert r.value == 5
        assert r.result_set is True
        assert r.stdout == "hi\n"

    def test_code_failure_does_not_raise(self) -> None:
        err = {"success": False, "error": "boom", "traceback": "tb", "stdout": "", "stderr": ""}
        e2e, _inner = _make_client(call_results=[err])
        r = e2e.execute_python_detailed("1/0")  # 例外を投げない
        assert r.success is False
        assert r.error == "boom"
        assert r.traceback == "tb"

    def test_non_serializable_inspectable_without_raise(self) -> None:
        res = {
            "success": True,
            "result_set": True,
            "result": None,
            "result_serializable": False,
            "result_type": "QgsGeometry",
            "result_repr": "<geom>",
        }
        e2e, _inner = _make_client(call_results=[res])
        r = e2e.execute_python_detailed("_result = geom")
        assert r.result_serializable is False
        assert r.result_type == "QgsGeometry"
        assert r.result_repr == "<geom>"
        assert r.value is None


class TestRaiseForExecuteResultHelper:
    """``_raise_for_execute_result`` の純粋ロジック（dict 判定）。"""

    def test_non_dict_is_noop(self) -> None:
        _raise_for_execute_result(None)
        _raise_for_execute_result("ok")
        _raise_for_execute_result(42)

    def test_success_true_is_noop(self) -> None:
        _raise_for_execute_result({"success": True})

    def test_missing_success_key_is_noop(self) -> None:
        _raise_for_execute_result({"ok": True})

    def test_confirmation_precedence_over_worker_error(self) -> None:
        with pytest.raises(ConfirmationRequiredError):
            _raise_for_execute_result(
                {"success": False, "requires_confirmation": True, "traceback": "x"}
            )

    def test_success_false_raises_worker_code_error(self) -> None:
        with pytest.raises(WorkerCodeError):
            _raise_for_execute_result({"success": False, "error": "boom"})


# ============================================================
# QgsMessageLog（#5）
# ============================================================


class TestRecentMessages:
    def test_get_sends_only_given_filters_and_returns_the_list(self) -> None:
        msgs = [{"seq": 4, "level": "critical", "message": "boom"}]
        e2e, inner = _make_client(call_results=[{"messages": msgs, "last_seq": 4}])
        assert e2e.get_recent_messages(min_level="critical", after_seq=3) == msgs
        inner.call.assert_awaited_once_with(
            "qgis_get_recent_messages",
            {"min_level": "critical", "after_seq": 3},
            instance=None,
        )

    def test_worker_rejection_is_a_value_error(self) -> None:
        e2e, _ = _make_client(call_results=[{"success": False, "error": "min_level must be"}])
        with pytest.raises(ValueError, match="min_level must be"):
            e2e.get_recent_messages(min_level="error")

    def test_clear(self) -> None:
        e2e, inner = _make_client()
        e2e.clear_recent_messages()
        inner.call.assert_awaited_once_with("qgis_clear_recent_messages", {}, instance=None)


class TestDialogHandlers:
    """#40: 確認に答える handler のクライアントの口"""

    _OK = {"success": True, "registered_count": 1}

    def test_register_sends_the_defaults_and_names_the_handler(self) -> None:
        e2e, inner = _make_client([self._OK, self._OK])
        first = e2e.register_dialog_handler({"class": "QMessageBox"}, button="Yes")
        second = e2e.register_dialog_handler({"title": "保存"}, action="reject", once=False)
        assert first != second
        sent = [c.args[:2] for c in inner.call.await_args_list]
        assert sent == [
            (
                "qgis_register_dialog_handler",
                {
                    "name": first,
                    "predicate": {"class": "QMessageBox"},
                    "action": "button",
                    "once": True,
                    "button": "Yes",
                },
            ),
            (
                "qgis_register_dialog_handler",
                {"name": second, "predicate": {"title": "保存"}, "action": "reject", "once": False},
            ),
        ]

    def test_a_refused_registration_raises(self) -> None:
        e2e, _ = _make_client([{"success": False, "error": "invalid_argument", "message": "x"}])
        with pytest.raises(ValueError, match="invalid_argument"):
            e2e.register_dialog_handler({"class": "QMessageBox"})  # button が無い

    def test_release_unregisters_and_returns_unused_once_handlers(self) -> None:
        e2e, inner = _make_client(
            [
                self._OK,  # register a (once)
                self._OK,  # register b (once)
                self._OK,  # register c (once=False)
                self._OK,  # register d (persist)
                {"success": False},  # unregister a: もう無い（答えて外れた）
                {"success": True},  # unregister b: 残っていた → 使われなかった
                {"success": True},  # unregister c: once でないので知らせない
            ]
        )
        e2e.register_dialog_handler({"class": "A"}, button="Yes", name="a")
        e2e.register_dialog_handler({"class": "B"}, button="No", name="b")
        e2e.register_dialog_handler({"class": "C"}, button="Ok", name="c", once=False)
        e2e.register_dialog_handler({"class": "D"}, button="Ok", name="d", persist=True)
        unused = e2e._release_dialog_handlers()
        assert [entry.name for entry in unused] == ["b"]
        unregistered = [
            c.args[1]["name"]
            for c in inner.call.await_args_list
            if c.args[0] == "qgis_unregister_dialog_handler"
        ]
        assert unregistered == ["a", "b", "c"]  # persist の d は外さない
        assert e2e._release_dialog_handlers() == []  # 2 度は外さない

    def test_an_explicit_unregister_is_not_released_again(self) -> None:
        e2e, inner = _make_client([self._OK, {"success": True}])
        name = e2e.register_dialog_handler({"class": "A"}, button="Yes")
        assert e2e.unregister_dialog_handler(name) is True
        assert e2e._release_dialog_handlers() == []
        assert inner.call.await_count == 2

    def test_release_survives_a_qgis_that_is_gone(self) -> None:
        e2e, _ = _make_client([self._OK, RuntimeError("connection lost")])
        e2e.register_dialog_handler({"class": "A"}, button="Yes")
        assert e2e._release_dialog_handlers() == []

    def test_the_with_block_unregisters_and_warns_when_unused(self) -> None:
        e2e, inner = _make_client([self._OK, {"success": True}, self._OK, {"success": False}])
        with (
            pytest.warns(QgisUnusedDialogHandlerWarning, match="the with block"),
            e2e.dialog_handler({"class": "QMessageBox"}, button="Yes") as name,
        ):
            assert name.startswith("pytest-dialog-handler-")
        # 答えて外れていれば知らせない
        with e2e.dialog_handler({"class": "QMessageBox"}, button="Yes"):
            pass
        assert e2e._release_dialog_handlers() == []
        assert inner.call.await_args_list[1].args[0] == "qgis_unregister_dialog_handler"

    def test_handlers_are_kept_per_instance(self) -> None:
        e2e, inner = _make_client([self._OK, {"success": True}])
        e2e.use_instance("fresh-1")
        e2e.register_dialog_handler({"class": "A"}, button="Yes", name="a")
        e2e.use_instance(None)
        e2e._release_dialog_handlers()
        assert inner.call.await_args_list[1].kwargs["instance"] == "fresh-1"

    def test_list_dialog_handlers(self) -> None:
        handlers = [{"name": "a", "predicate": {}, "action": "close", "once": True, "button": None}]
        e2e, _ = _make_client([{"handlers": handlers}])
        assert e2e.list_dialog_handlers() == handlers


class TestReleaseDialogHandlersAtTheEndOfATest:
    """#40: qgis fixture の後片付けで外し、使われなかった once を警告にする"""

    class _Item:
        def __init__(self, *, failed: bool) -> None:
            from pytest_qgis_puppeteer._plugin.state import CALL_FAILED_KEY

            self.nodeid = "test_x.py::test_save"
            self.stash = pytest.Stash()
            self.stash[CALL_FAILED_KEY] = failed

    def _client(self) -> E2EAutomationClient:
        ok = {"success": True}
        e2e, _ = _make_client([ok, ok, {"success": True}, {"success": False}])
        e2e.register_dialog_handler({"class": "QMessageBox"}, button="No", name="unused")
        e2e.register_dialog_handler({"class": "QMessageBox"}, button="Yes", name="used")
        return e2e

    def test_an_unused_once_handler_warns_with_the_test_name(self) -> None:
        from pytest_qgis_puppeteer._plugin.checks import release_dialog_handlers

        with pytest.warns(QgisUnusedDialogHandlerWarning) as record:
            release_dialog_handlers(self._Item(failed=False), self._client())  # type: ignore[arg-type]
        assert len(record) == 1
        message = str(record[0].message)
        assert message.startswith("test_x.py::test_save: dialog handler 'unused'")
        assert "button='No'" in message

    def test_a_failed_test_does_not_warn(self, recwarn: pytest.WarningsRecorder) -> None:
        from pytest_qgis_puppeteer._plugin.checks import release_dialog_handlers

        release_dialog_handlers(self._Item(failed=True), self._client())  # type: ignore[arg-type]
        assert not [w for w in recwarn if w.category is QgisUnusedDialogHandlerWarning]
