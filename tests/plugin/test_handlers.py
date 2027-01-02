"""handlers.py のアダプタ単体テスト。

`qgis_puppeteer.qgis_tools.*` をフェイクモジュールで置き換えて、各 Handler が
params dict からの引数分解 / iface の合流 / 結果の透過返却を正しく行うかを
確認する。QGIS / PyQt5 は不要。
"""

# pyright: reportAttributeAccessIssue=false
# 空の module に関数を足してフェイクにするため

from __future__ import annotations

import ast
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from qgis_puppeteer.commands import COMMANDS
from qgis_puppeteer.errors import failure

# ==============================================================
# テスト前準備：フェイク qgis_puppeteer.qgis_tools モジュールを sys.modules に注入
# ==============================================================


class _CallRecorder:
    """どう呼ばれたかを `(args, kwargs)` として記録するだけのフェイク。"""

    def __init__(self, return_value: Any = None) -> None:
        self.return_value = return_value
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((args, kwargs))
        return self.return_value


class _FakePermissionManager:
    def __init__(self) -> None:
        self.whitelist: list[str] = ["print('hi')"]
        self.session: list[str] = ["x = 1"]
        self.clear_session_called: bool = False

    def get_whitelist(self) -> list[str]:
        return list(self.whitelist)

    def get_session_allowed(self) -> list[str]:
        return list(self.session)

    def clear_session(self) -> None:
        self.clear_session_called = True
        self.session.clear()


def _install_fake_tools() -> dict[str, Any]:
    """sys.modules に `qgis_puppeteer.qgis_tools.*` の最小フェイクを流し込む。

    戻り値は各フェイクモジュール・関数への参照を持つ dict。テストから
    呼び出し記録を検証するのに使う。

    注意: `qgis_puppeteer` 本体は pure-python として実在するので、
    親パッケージは上書きせず `qgis_tools` サブパッケージだけ差し替える。

    注意: `build_handlers()` が import するモジュールは **1 つ残らず** ここに
    並べること。フェイクの親は `__path__` を持たない `ModuleType` なので、
    属性の無いモジュールは `from qgis_puppeteer.qgis_tools import x` の時点で
    ImportError になり、`build_handlers()` が丸ごと空 dict を返してしまう。
    """
    qgis_tools_pkg = types.ModuleType("qgis_puppeteer.qgis_tools")

    layer_tools = types.ModuleType("qgis_puppeteer.qgis_tools.layer_tools")
    layer_tools.list_layers = _CallRecorder({"layers": []})
    layer_tools.get_layer_info = _CallRecorder({"name": "L"})
    layer_tools.select_features = _CallRecorder({"selected_count": 3})
    layer_tools.get_selected_features = _CallRecorder({"features": []})

    fake_pm = _FakePermissionManager()
    python_executor = types.ModuleType("qgis_puppeteer.qgis_tools.python_executor")
    python_executor.execute_python = _CallRecorder({"stdout": "ok"})
    python_executor.execute_with_permission = _CallRecorder({"stdout": "ok"})
    python_executor.get_permission_manager = lambda: fake_pm

    screenshot_tools = types.ModuleType("qgis_puppeteer.qgis_tools.screenshot_tools")
    screenshot_tools.take_screenshot = _CallRecorder({"path": "/tmp/x.png"})
    screenshot_tools.get_canvas_extent = _CallRecorder({"xmin": 0.0})
    screenshot_tools.set_canvas_extent = _CallRecorder({"success": True})

    leftover_tools = types.ModuleType("qgis_puppeteer.qgis_tools.leftover_tools")
    leftover_tools.get_leftover_state = _CallRecorder({"success": True, "state": {}})

    canvas_tools = types.ModuleType("qgis_puppeteer.qgis_tools.canvas_tools")
    canvas_tools.canvas_mouse = _CallRecorder({"success": True})
    canvas_tools.press_key = _CallRecorder({"success": True})

    render_tools = types.ModuleType("qgis_puppeteer.qgis_tools.render_tools")
    render_tools.render_map = _CallRecorder({"success": True, "path": "/tmp/r.png"})

    ui = types.ModuleType("qgis_puppeteer.qgis_tools.ui")
    ui.snapshot_ui = _CallRecorder({"active_modal": None})
    ui.click_widget = _CallRecorder({"success": True})
    for name in ("fill", "select", "check", "uncheck", "set_value"):
        setattr(ui, name, _CallRecorder({"success": True}))
    ui.blur = _CallRecorder({"success": True, "left": True})
    ui.close_widget = _CallRecorder({"success": True})
    ui.read_rows = _CallRecorder({"success": True, "rows": []})
    ui.inspect_widget = _CallRecorder({"actionable": True})

    dialog_handler_tools = types.ModuleType("qgis_puppeteer.qgis_tools.dialog_handler_tools")
    dialog_handler_tools.register_dialog_handler = _CallRecorder({"success": True})
    dialog_handler_tools.unregister_dialog_handler = _CallRecorder({"success": True})
    dialog_handler_tools.list_dialog_handlers = _CallRecorder({"handlers": []})
    dialog_handler_tools.clear_dialog_handlers = _CallRecorder({"success": True})

    exception_recorder = types.ModuleType("qgis_puppeteer.qgis_tools.exception_recorder")
    exception_recorder.install_excepthook = _CallRecorder(True)
    exception_recorder.get_recent = _CallRecorder([{"type": "ValueError", "message": "boom"}])
    # 実装の既定値（200）とは別の値にして、size_limit() を呼ばず直書きしても
    # 通ってしまう偶然の一致を防ぐ
    exception_recorder.size_limit = _CallRecorder(7)
    exception_recorder.dropped = _CallRecorder(True)
    exception_recorder.clear = _CallRecorder(None)

    message_recorder = types.ModuleType("qgis_puppeteer.qgis_tools.message_recorder")
    message_recorder.install = _CallRecorder(True)
    message_recorder.read = _CallRecorder(
        types.SimpleNamespace(items=[{"seq": 3, "level": "critical"}], last_seq=3, dropped=True)
    )
    message_recorder.last_seq = _CallRecorder(3)
    message_recorder.size_limit = _CallRecorder(9)
    message_recorder.clear = _CallRecorder(None)

    # サブモジュール属性としても参照できるようにしておく（`from pkg import x` 相当）
    qgis_tools_pkg.layer_tools = layer_tools
    qgis_tools_pkg.python_executor = python_executor
    qgis_tools_pkg.screenshot_tools = screenshot_tools
    qgis_tools_pkg.render_tools = render_tools
    qgis_tools_pkg.canvas_tools = canvas_tools
    qgis_tools_pkg.leftover_tools = leftover_tools
    qgis_tools_pkg.ui = ui
    qgis_tools_pkg.dialog_handler_tools = dialog_handler_tools
    qgis_tools_pkg.exception_recorder = exception_recorder
    qgis_tools_pkg.message_recorder = message_recorder

    sys.modules["qgis_puppeteer.qgis_tools"] = qgis_tools_pkg
    sys.modules["qgis_puppeteer.qgis_tools.layer_tools"] = layer_tools
    sys.modules["qgis_puppeteer.qgis_tools.python_executor"] = python_executor
    sys.modules["qgis_puppeteer.qgis_tools.screenshot_tools"] = screenshot_tools
    sys.modules["qgis_puppeteer.qgis_tools.render_tools"] = render_tools
    sys.modules["qgis_puppeteer.qgis_tools.canvas_tools"] = canvas_tools
    sys.modules["qgis_puppeteer.qgis_tools.leftover_tools"] = leftover_tools
    sys.modules["qgis_puppeteer.qgis_tools.ui"] = ui
    sys.modules["qgis_puppeteer.qgis_tools.dialog_handler_tools"] = dialog_handler_tools
    sys.modules["qgis_puppeteer.qgis_tools.exception_recorder"] = exception_recorder
    sys.modules["qgis_puppeteer.qgis_tools.message_recorder"] = message_recorder

    return {
        "layer": layer_tools,
        "py": python_executor,
        "pm": fake_pm,
        "shot": screenshot_tools,
        "render": render_tools,
        "canvas": canvas_tools,
        "leftover": leftover_tools,
        "ui": ui,
        "dialog": dialog_handler_tools,
        "exc": exception_recorder,
        "msg": message_recorder,
    }


@pytest.fixture
def fake_tools() -> Iterator[dict[str, Any]]:
    """各テスト前にフェイクを注入し、終了後にクリーンアップする。"""
    # 本物が読み込み済みなら、終わりにそれへ戻す（同じプロセスのほかのテストが使う）
    with mock.patch.dict(sys.modules):
        yield _install_fake_tools()


def _import_build_handlers() -> Any:
    from qgis_puppeteer.qgis_plugin.handlers import build_handlers

    return build_handlers


# ==============================================================
# Layer Tools
# ==============================================================


class TestLayerHandlers:
    def test_list_layers_passes_iface(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        iface = object()
        handlers = build_handlers(iface)
        result = handlers["qgis_list_layers"]({})
        assert result == {"layers": []}
        calls = fake_tools["layer"].list_layers.calls
        assert calls == [((iface,), {})]

    def test_get_layer_info_extracts_layer_name(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        iface = object()
        handlers = build_handlers(iface)
        handlers["qgis_get_layer_info"]({"layer_name": "Rivers"})
        args, _ = fake_tools["layer"].get_layer_info.calls[0]
        assert args == ("Rivers", iface)

    def test_select_features_passes_both_args(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        handlers["qgis_select_features"]({"layer_name": "L", "expression": '"n" > 0'})
        args, kwargs = fake_tools["layer"].select_features.calls[0]
        assert args == ("L", '"n" > 0', None)
        assert kwargs == {"wait": True}

    def test_select_features_forwards_wait(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        handlers["qgis_select_features"]({"layer_name": "L", "expression": "1", "wait": False})
        _, kwargs = fake_tools["layer"].select_features.calls[0]
        assert kwargs == {"wait": False}

    def test_get_selected_features_uses_default_limit(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        handlers["qgis_get_selected_features"]({"layer_name": "L"})
        args, _ = fake_tools["layer"].get_selected_features.calls[0]
        assert args == ("L", 100, None)

    def test_get_selected_features_honors_limit_override(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        handlers["qgis_get_selected_features"]({"layer_name": "L", "limit": 5})
        args, _ = fake_tools["layer"].get_selected_features.calls[0]
        assert args == ("L", 5, None)


# ==============================================================
# Python Executor
# ==============================================================


class TestPythonHandlers:
    def test_execute_python_passes_code(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        iface = object()
        handlers = build_handlers(iface)
        handlers["qgis_execute_python"]({"code": "1+1"})
        args, _ = fake_tools["py"].execute_python.calls[0]
        assert args == ("1+1", iface)

    def test_execute_with_permission_passes_both(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        handlers["qgis_execute_with_permission"]({"code": "x=1", "permission": "once"})
        args, _ = fake_tools["py"].execute_with_permission.calls[0]
        assert args == ("x=1", "once", None)

    def test_get_whitelist_projects_permission_manager(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        result = handlers["qgis_get_whitelist"]({})
        assert result == {
            "whitelist": ["print('hi')"],
            "session_allowed": ["x = 1"],
        }

    def test_clear_session_permissions_invokes_manager(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        result = handlers["qgis_clear_session_permissions"]({})
        assert result == {
            "success": True,
            "message": "Session permissions cleared",
        }
        assert fake_tools["pm"].clear_session_called is True


# ==============================================================
# Screenshot & Canvas
# ==============================================================


class TestScreenshotHandlers:
    def test_screenshot_passes_all_optional_params(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        iface = object()
        handlers = build_handlers(iface)
        handlers["qgis_screenshot"]({"output_path": "/tmp/a.png", "width": 800, "height": 600})
        args, kwargs = fake_tools["shot"].take_screenshot.calls[0]
        assert args == ("/tmp/a.png", 800, 600, iface)
        assert kwargs == {"overwrite": False}

    def test_overwrite_reaches_both_image_tools(self, fake_tools: dict[str, Any]) -> None:
        handlers = _import_build_handlers()(None)
        for command in ("qgis_screenshot", "qgis_render_map"):
            handlers[command]({"output_path": "/tmp/a.png", "overwrite": True})
        for tool in (fake_tools["shot"].take_screenshot, fake_tools["render"].render_map):
            assert tool.calls[0][1]["overwrite"] is True

    def test_screenshot_defaults_all_to_none(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        handlers["qgis_screenshot"]({})
        args, _ = fake_tools["shot"].take_screenshot.calls[0]
        assert args == (None, None, None, None)

    def test_render_map_forwards_params_as_keywords(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        iface = object()
        handlers = build_handlers(iface)
        handlers["qgis_render_map"](
            {"output_path": "/tmp/r.png", "extent": [0, 0, 1, 1], "dpi": 300, "draw_labels": False}
        )
        args, kwargs = fake_tools["render"].render_map.calls[0]
        assert args == ("/tmp/r.png",)
        assert kwargs == {
            "extent": [0, 0, 1, 1],
            "crs": None,
            "width": None,
            "height": None,
            "dpi": 300,
            "layers": None,
            "background_color": None,
            "antialiasing": True,
            "draw_labels": False,
            "draw_selection": True,
            "overwrite": False,
            "iface": iface,
        }

    def test_get_canvas_extent_passes_only_iface(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        iface = object()
        handlers = build_handlers(iface)
        handlers["qgis_get_canvas_extent"]({})
        args, _ = fake_tools["shot"].get_canvas_extent.calls[0]
        assert args == (iface,)

    def test_set_canvas_extent_passes_four_floats(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        handlers["qgis_set_canvas_extent"]({"xmin": 1.0, "ymin": 2.0, "xmax": 3.0, "ymax": 4.0})
        args, kwargs = fake_tools["shot"].set_canvas_extent.calls[0]
        assert args == (1.0, 2.0, 3.0, 4.0, None)
        assert kwargs == {"wait": True}

    def test_set_canvas_extent_forwards_wait(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        handlers["qgis_set_canvas_extent"](
            {"xmin": 1.0, "ymin": 2.0, "xmax": 3.0, "ymax": 4.0, "wait": False}
        )
        _, kwargs = fake_tools["shot"].set_canvas_extent.calls[0]
        assert kwargs == {"wait": False}


# ==============================================================
# UI Tools
# ==============================================================


class TestUiHandlers:
    def test_snapshot_ui_defaults(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        handlers["qgis_snapshot_ui"]({})
        _, kwargs = fake_tools["ui"].snapshot_ui.calls[0]
        assert kwargs == {
            "max_depth": 8,
            "include_invisible": False,
            "include_main_window": False,
        }

    def test_snapshot_ui_explicit(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        handlers["qgis_snapshot_ui"](
            {
                "max_depth": 3,
                "include_invisible": True,
                "include_main_window": True,
            }
        )
        _, kwargs = fake_tools["ui"].snapshot_ui.calls[0]
        assert kwargs == {
            "max_depth": 3,
            "include_invisible": True,
            "include_main_window": True,
        }

    def test_leftover_state_takes_params_and_iface(self, fake_tools: dict[str, Any]) -> None:
        """#28"""
        build_handlers = _import_build_handlers()
        iface = object()
        handlers = build_handlers(iface)
        params = {"items": ["dialogs", "editing"]}
        handlers["qgis_get_leftover_state"](params)
        assert fake_tools["leftover"].get_leftover_state.calls[0] == ((params, iface), {})

    def test_canvas_mouse_and_key_take_params_and_iface(self, fake_tools: dict[str, Any]) -> None:
        """#26: 引数の検査は canvas_tools がするので、params をそのまま渡す。"""
        build_handlers = _import_build_handlers()
        iface = object()
        handlers = build_handlers(iface)
        mouse = {"action": "drag", "points": [[0, 0], [1, 1]], "wait": False}
        key = {"key": "Escape"}
        handlers["qgis_canvas_mouse"](mouse)
        handlers["qgis_press_key"](key)
        assert fake_tools["canvas"].canvas_mouse.calls[0] == ((mouse, iface), {})
        assert fake_tools["canvas"].press_key.calls[0] == ((key, iface), {})

    def test_click_widget_forwards_selector(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        iface = object()
        handlers = build_handlers(iface)
        selector = {"name": "ok_button"}
        handlers["qgis_click_widget"]({"selector": selector})
        args, kwargs = fake_tools["ui"].click_widget.calls[0]
        assert args == (selector, iface)
        assert kwargs == {"wait": True, "kind": "left", "cell": None}

    def test_click_widget_forwards_wait_kind_and_cell(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        handlers["qgis_click_widget"](
            {"selector": {"name": "b"}, "wait": False, "kind": "double", "cell": {"row": 1}}
        )
        _, kwargs = fake_tools["ui"].click_widget.calls[0]
        assert kwargs == {"wait": False, "kind": "double", "cell": {"row": 1}}

    def test_close_widget_forwards_selector_iface_and_wait(
        self, fake_tools: dict[str, Any]
    ) -> None:
        """#34"""
        build_handlers = _import_build_handlers()
        iface = object()
        handlers = build_handlers(iface)
        handlers["qgis_close_widget"]({"selector": {"title": "属性"}, "wait": False})
        args, kwargs = fake_tools["ui"].close_widget.calls[0]
        assert args == ({"title": "属性"}, iface)
        assert kwargs == {"wait": False}

    def test_read_rows_takes_params_and_iface(self, fake_tools: dict[str, Any]) -> None:
        """#36"""
        build_handlers = _import_build_handlers()
        iface = object()
        handlers = build_handlers(iface)
        params = {"selector": {"object_name": "t"}, "start": 1000, "role": "user"}
        handlers["qgis_read_rows"](params)
        assert fake_tools["ui"].read_rows.calls[0] == ((params, iface), {})

    @pytest.mark.parametrize("name", ["fill", "select", "set_value"])
    def test_a_value_operation_forwards_selector_and_value(
        self, fake_tools: dict[str, Any], name: str
    ) -> None:
        """ADR-0007 D1: 値の操作は Locator のメソッドと同じ名前のハンドラ。"""
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        selector = {"name": "input_x"}
        handlers[f"qgis_{name}"]({"selector": selector, "value": "hello"})
        args, kwargs = getattr(fake_tools["ui"], name).calls[0]
        assert args == (selector, "hello", None)
        assert kwargs["wait"] is True
        assert kwargs["verify"] is True

    def test_fill_and_select_take_no_cell(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        handlers["qgis_fill"]({"selector": {"name": "x"}, "value": 1, "wait": False})
        handlers["qgis_select"]({"selector": {"name": "x"}, "value": 1, "verify": False})
        assert fake_tools["ui"].fill.calls[0][1] == {
            "wait": False,
            "verify": True,
            "commit": True,
        }
        assert fake_tools["ui"].select.calls[0][1] == {"wait": True, "verify": False}

    def test_fill_passes_commit_and_blur_takes_only_the_selector(
        self, fake_tools: dict[str, Any]
    ) -> None:
        """ADR-0007 D4: fill(commit=False) は欄に残り、blur で離れる。"""
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        handlers["qgis_fill"]({"selector": {"name": "x"}, "value": "a", "commit": False})
        handlers["qgis_blur"]({"selector": {"name": "x"}})
        assert fake_tools["ui"].fill.calls[0][1]["commit"] is False
        assert fake_tools["ui"].blur.calls[0] == (({"name": "x"}, None), {})

    @pytest.mark.parametrize("name", ["check", "uncheck"])
    def test_check_and_uncheck_take_no_value_but_a_cell(
        self, fake_tools: dict[str, Any], name: str
    ) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        cell = {"path": ["a", "b"]}
        handlers[f"qgis_{name}"]({"selector": {"name": "x"}, "cell": cell, "wait": False})
        args, kwargs = getattr(fake_tools["ui"], name).calls[0]
        assert args == ({"name": "x"}, None)
        assert kwargs == {"wait": False, "verify": True, "cell": cell}

    def test_set_value_forwards_cell(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        cell = {"row": 2}
        handlers["qgis_set_value"]({"selector": {"name": "x"}, "value": True, "cell": cell})
        _, kwargs = fake_tools["ui"].set_value.calls[0]
        assert kwargs == {"wait": True, "verify": True, "cell": cell}

    def test_inspect_widget_forwards_selector_and_iface(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        iface = object()
        handlers = build_handlers(iface)
        selector = {"object_name": "ok_button", "scope": "modal"}
        result = handlers["qgis_inspect_widget"]({"selector": selector})
        assert result == {"actionable": True}
        args, kwargs = fake_tools["ui"].inspect_widget.calls[0]
        assert args == (selector, iface)
        assert kwargs == {"operation": None, "snapshot": False}
        params = {"selector": selector, "operation": "set_value", "snapshot": True}
        handlers["qgis_inspect_widget"](params)
        assert fake_tools["ui"].inspect_widget.calls[1][1] == {
            "operation": "set_value",
            "snapshot": True,
        }


# ==============================================================
# Uncaught exception recorder（ADR-0002 §17）
# ==============================================================


class TestExceptionRecorderHandlers:
    def test_build_handlers_installs_excepthook(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        build_handlers(None)
        assert fake_tools["exc"].install_excepthook.calls == [((), {})]

    def test_get_recent_exceptions_passes_int_limit(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        result = handlers["qgis_get_recent_exceptions"]({"limit": 5})
        _, kwargs = fake_tools["exc"].get_recent.calls[0]
        assert kwargs == {"limit": 5}
        assert result["exceptions"] == [{"type": "ValueError", "message": "boom"}]
        assert fake_tools["exc"].size_limit.calls == [((), {})]
        assert result["max_buffer_size"] == 7
        assert result["dropped"] is True

    def test_get_recent_exceptions_ignores_non_int_limit(self, fake_tools: dict[str, Any]) -> None:
        """limit が int でなければ None（＝全件）に落とす。"""
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        handlers["qgis_get_recent_exceptions"]({"limit": "10"})
        _, kwargs = fake_tools["exc"].get_recent.calls[0]
        assert kwargs == {"limit": None}

    def test_clear_recent_exceptions_calls_clear(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        assert handlers["qgis_clear_recent_exceptions"]({}) == {"ok": True}
        assert fake_tools["exc"].clear.calls == [((), {})]


# ==============================================================
# QgsMessageLog recorder（#5）
# ==============================================================


class TestMessageRecorderHandlers:
    def test_build_handlers_subscribes_to_the_message_log(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        build_handlers(None)
        assert fake_tools["msg"].install.calls == [((), {})]

    def test_subscription_failure_does_not_lose_the_other_handlers(
        self, fake_tools: dict[str, Any]
    ) -> None:
        def broken() -> None:
            raise RuntimeError("no QgsApplication")

        fake_tools["msg"].install = broken
        handlers = _import_build_handlers()(None)
        assert "qgis_list_layers" in handlers
        assert "qgis_get_recent_messages" in handlers

    def test_get_recent_messages_forwards_filters(self, fake_tools: dict[str, Any]) -> None:
        handlers = _import_build_handlers()(None)
        result = handlers["qgis_get_recent_messages"](
            {
                "min_level": "critical",
                "tags": ["MyPlugin"],
                "sources": ["message_bar"],
                "after_seq": 2,
                "limit": 10,
            }
        )
        _, kwargs = fake_tools["msg"].read.calls[0]
        assert kwargs == {
            "min_level": "critical",
            "tags": ["MyPlugin"],
            "sources": ["message_bar"],
            "after_seq": 2,
            "limit": 10,
        }
        assert result == {
            "messages": [{"seq": 3, "level": "critical"}],
            "last_seq": 3,
            "max_buffer_size": 9,
            "dropped": True,
        }

    @pytest.mark.parametrize(
        "params",
        [{"tags": "MyPlugin"}, {"sources": "log"}, {"after_seq": "2"}, {"limit": True}],
    )
    def test_malformed_filters_are_reported_not_raised(
        self, fake_tools: dict[str, Any], params: dict[str, Any]
    ) -> None:
        handlers = _import_build_handlers()(None)
        result = handlers["qgis_get_recent_messages"](params)
        assert result["success"] is False
        assert fake_tools["msg"].read.calls == []

    def test_unknown_min_level_from_the_recorder_is_reported(
        self, fake_tools: dict[str, Any]
    ) -> None:
        def reject(**_kwargs: Any) -> Any:
            raise ValueError("min_level must be one of ...")

        fake_tools["msg"].read = reject
        handlers = _import_build_handlers()(None)
        result = handlers["qgis_get_recent_messages"]({"min_level": "error"})
        assert result == failure("invalid_argument", "min_level must be one of ...")

    def test_clear_recent_messages(self, fake_tools: dict[str, Any]) -> None:
        handlers = _import_build_handlers()(None)
        assert handlers["qgis_clear_recent_messages"]({}) == {"ok": True, "last_seq": 3}
        assert fake_tools["msg"].clear.calls == [((), {})]


# ==============================================================
# 知らない引数（呼ぶ側のほうが新しい版のとき）と、足りない引数
# ==============================================================


class TestParametersAreChecked:
    def test_an_unknown_parameter_is_refused_before_anything_runs(
        self, fake_tools: dict[str, Any]
    ) -> None:
        handlers = _import_build_handlers()(None)
        result = handlers["qgis_get_layer_info"]({"layer_name": "roads", "from_the_future": 1})
        assert result["error"] == "invalid_argument"
        assert "does not know the parameter(s) from_the_future" in result["message"]
        assert fake_tools["layer"].get_layer_info.calls == []

    def test_a_missing_parameter_is_refused_before_anything_runs(
        self, fake_tools: dict[str, Any]
    ) -> None:
        """どの命令でも、表で要る引数が 1 つ欠けただけで断る。"""
        handlers = _import_build_handlers()(None)
        for name, handler in handlers.items():
            required = [p.name for p in COMMANDS[name].params if p.required]
            for left_out in required:
                result = handler({other: "x" for other in required if other != left_out})
                assert result["error"] == "invalid_argument", name
                assert f"needs the parameter(s) {left_out}" in result["message"]

    def test_every_command_lists_its_parameters(self, fake_tools: dict[str, Any]) -> None:
        core = {name for name in COMMANDS if name.startswith("qgis_")}
        assert set(_import_build_handlers()(None)) == core

    def test_the_list_matches_what_the_handlers_read(self) -> None:
        """命令の表と、コードが `params` から読む名前が同じ（足し忘れを見つける）。"""
        read = {name: {key for key, _ in found} for name, found in _read_by_handlers().items()}
        assert read == {name: {p.name for p in c.params} for name, c in COMMANDS.items()}

    def test_the_defaults_match_what_the_handlers_use(self) -> None:
        """省いたときの値が、表と Worker で同じ（表の値は、MCP のクライアントに見せている）。"""
        # 表には null と書き、実際の数は Worker が決める。operation は、無ければ click と同じ
        decided_by_the_worker = {
            ("qgis_canvas_mouse", "steps"),
            ("qgis_canvas_mouse", "delta"),
            ("qgis_read_rows", "max_rows"),
            ("qgis_inspect_widget", "operation"),
        }
        used = _read_by_handlers()
        for name, command in COMMANDS.items():
            for param in command.params:
                found = {default for key, default in used[name] if key == param.name}
                if param.required or (name, param.name) in decided_by_the_worker:
                    continue
                assert found == {repr(param.default)}, (name, param.name)


def _read_by_handlers() -> dict[str, set[tuple[str, str]]]:
    """handlers.py を読み、コマンドごとに、引数の dict から読む名前と、無いときの値を集める。

    dict を丸ごと渡しているコマンドは、渡した先の関数（qgis_tools）の中も見る。
    """
    plugin = Path(__file__).parents[2] / "plugins" / "qgis_puppeteer"
    tree = ast.parse((plugin / "qgis_plugin" / "handlers.py").read_text("utf-8"))
    functions = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}

    def names_read(node: ast.AST) -> set[tuple[str, str]]:
        names: set[tuple[str, str]] = set()
        for n in ast.walk(node):
            key: ast.expr | None = None
            default = "None"
            if isinstance(n, ast.Subscript) and ast.unparse(n.value) in ("params", "p"):
                key = n.slice
            elif (
                isinstance(n, ast.Call)
                and ast.unparse(n.func) in ("params.get", "p.get")
                and n.args
            ):
                key = n.args[0]
                default = ast.unparse(n.args[1]) if len(n.args) > 1 else default
            elif (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and any(ast.unparse(a) == "params" for a in n.args)
                and ast.unparse(n.func.value).endswith(("_tools", "ui"))
            ):
                module = plugin / "qgis_tools" / ast.unparse(n.func.value)
                sources = list(module.glob("*.py")) or [module.with_suffix(".py")]
                called = [
                    f
                    for source in sources
                    for f in ast.parse(source.read_text("utf-8")).body
                    if isinstance(f, ast.FunctionDef) and f.name == n.func.attr
                ]
                assert called, ast.unparse(n.func)
                for f in called:
                    names |= names_read(f)
            if isinstance(key, ast.Constant):
                names.add((str(key.value), default))
        return names

    found: dict[str, set[tuple[str, str]]] = {}
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Subscript)):
            continue
        if ast.unparse(n.targets[0].value) != "handlers":
            continue
        command = ast.literal_eval(n.targets[0].slice)
        body = functions[n.value.id] if isinstance(n.value, ast.Name) else n.value
        found[command] = names_read(body)
    return found


# ==============================================================
# Inventory / ImportError path
# ==============================================================


class TestHandlerInventory:
    def test_all_expected_commands_registered(self, fake_tools: dict[str, Any]) -> None:
        build_handlers = _import_build_handlers()
        handlers = build_handlers(None)
        expected = {
            # layer
            "qgis_list_layers",
            "qgis_get_layer_info",
            "qgis_select_features",
            "qgis_get_selected_features",
            # python
            "qgis_execute_python",
            "qgis_execute_with_permission",
            "qgis_get_whitelist",
            "qgis_clear_session_permissions",
            # screenshot / canvas
            "qgis_screenshot",
            "qgis_render_map",
            "qgis_get_canvas_extent",
            "qgis_set_canvas_extent",
            "qgis_canvas_mouse",
            "qgis_press_key",
            "qgis_get_leftover_state",
            # ui
            "qgis_snapshot_ui",
            "qgis_click_widget",
            "qgis_fill",
            "qgis_select",
            "qgis_check",
            "qgis_uncheck",
            "qgis_set_value",
            "qgis_blur",
            "qgis_close_widget",
            "qgis_read_rows",
            "qgis_inspect_widget",
            # dialog handler
            "qgis_register_dialog_handler",
            "qgis_unregister_dialog_handler",
            "qgis_list_dialog_handlers",
            "qgis_clear_dialog_handlers",
            # uncaught exception recorder
            "qgis_get_recent_exceptions",
            "qgis_clear_recent_exceptions",
            # QgsMessageLog recorder
            "qgis_get_recent_messages",
            "qgis_clear_recent_messages",
        }
        assert set(handlers.keys()) == expected


def test_build_handlers_returns_empty_on_import_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """qgis_puppeteer.qgis_tools が import 不可の場合、空 dict を返す。

    QGIS 非依存環境（`qgis_puppeteer` 単体テスト等）や未インストール環境
    を想定。実モジュールが解決可能でも確実に失敗させるため
    `builtins.__import__` をフックして ImportError を注入する。
    """
    # 実モジュールを sys.modules から外す（次の import 試行を確実に走らせる）
    for mod_name in [
        "qgis_puppeteer.qgis_tools.layer_tools",
        "qgis_puppeteer.qgis_tools.python_executor",
        "qgis_puppeteer.qgis_tools.screenshot_tools",
        "qgis_puppeteer.qgis_tools.ui",
        "qgis_puppeteer.qgis_tools",
    ]:
        monkeypatch.delitem(sys.modules, mod_name, raising=False)

    import builtins

    real_import = builtins.__import__

    def _blocked_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith("qgis_puppeteer.qgis_tools"):
            raise ImportError(f"blocked by test: {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _blocked_import)

    build_handlers = _import_build_handlers()
    handlers = build_handlers(None)
    assert handlers == {}
