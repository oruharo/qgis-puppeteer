"""Worker handler アダプタ：`qgis_puppeteer.qgis_tools.*` を Worker 用に wrap。

## 設計

`qgis_puppeteer.Worker` の Handler シグネチャは `(params: dict) -> Any` の
同期関数。一方、`qgis_puppeteer/qgis_tools/*.py` に実装されたツール関数は
各々個別の positional / keyword 引数を取る。両者をつなぐ薄いアダプタ群を
ここに集約する。

## なぜ別モジュールに分けたか

- `plugin.py` は Qt / iface ライフサイクルに集中させたい
- アダプタ単体でユニットテスト可能にしたい（PyQt5 / QGIS 不要のフェイク対象）
- 新ツール追加時の編集箇所を 1 ファイルに留めたい

## 依存

- 実行時：`qgis_puppeteer.qgis_tools` が import 可能である前提（QGIS 環境）
- `build_handlers()` は import 失敗を握って空 dict を返す設計（通信レイヤーだけ
  立ち上げたい headless test や、qgis 非依存環境で useful）
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable
from typing import Any

from qgis_puppeteer._version import __version__

# Handler の型エイリアス（`qgis_puppeteer.worker_state.Handler` と同じ）。
# 循環依存を避けるためここでは自前定義。
Handler = Callable[[dict[str, Any]], Any]

logger = logging.getLogger(__name__)

# 各コマンドが受け付ける引数。ここに無い引数が来たら、実行せずに断る
# （`_refuse_unknown_params`）。引数を足すときは、ここにも足す。
PARAMETERS: dict[str, frozenset[str]] = {
    command: frozenset(names.split())
    for command, names in {
        "qgis_list_layers": "",
        "qgis_get_layer_info": "layer_name",
        "qgis_select_features": "layer_name expression wait",
        "qgis_get_selected_features": "layer_name limit",
        "qgis_execute_python": "code",
        "qgis_execute_with_permission": "code permission",
        "qgis_get_whitelist": "",
        "qgis_clear_session_permissions": "",
        "qgis_screenshot": "output_path width height overwrite",
        "qgis_render_map": (
            "output_path extent crs width height dpi layers background_color "
            "antialiasing draw_labels draw_selection overwrite"
        ),
        "qgis_get_canvas_extent": "",
        "qgis_set_canvas_extent": "xmin ymin xmax ymax wait",
        "qgis_get_leftover_state": "items",
        "qgis_canvas_mouse": (
            "action point points button modifiers crs pixel steps delta canvas wait"
        ),
        "qgis_press_key": "key text action modifiers target canvas wait",
        "qgis_snapshot_ui": "max_depth include_invisible include_main_window",
        "qgis_click_widget": "selector wait kind cell",
        "qgis_fill": "selector value wait verify commit",
        "qgis_blur": "selector",
        "qgis_select": "selector value wait verify",
        "qgis_check": "selector wait verify cell",
        "qgis_uncheck": "selector wait verify cell",
        "qgis_set_value": "selector value wait verify cell",
        "qgis_read_rows": "selector start max_rows role cell path",
        "qgis_close_widget": "selector wait",
        "qgis_check_actionability": "selector operation",
        "qgis_register_dialog_handler": "name predicate action once button",
        "qgis_unregister_dialog_handler": "name",
        "qgis_list_dialog_handlers": "",
        "qgis_clear_dialog_handlers": "",
        "qgis_get_recent_exceptions": "limit",
        "qgis_clear_recent_exceptions": "",
        "qgis_get_recent_messages": "min_level tags sources after_seq limit",
        "qgis_clear_recent_messages": "",
        "test.signal_spy_start": "selector signal max_emissions",
        "test.signal_spy_get_emissions": "spy_id since_index",
        "test.signal_spy_count": "spy_id",
        "test.signal_spy_stop": "spy_id",
        "test.wait_for_signal": "selector signal timeout_ms",
    }.items()
}


def _refuse_unknown_params(command: str, handler: Handler) -> Handler:
    """知らない引数が来たら、実行せずに例外にする handler を返す。

    呼ぶ側のほうが新しい版だと、この版に無い引数が来うる。無視して実行すると、
    頼まれたのと違う動きをしたのに「成功」と返してしまう。
    """
    known = PARAMETERS[command]

    def checked(params: dict[str, Any]) -> Any:
        unknown = sorted(set(params or ()) - known)
        if unknown:
            raise ValueError(
                f"{command} does not know the parameter(s) {', '.join(unknown)}; nothing was "
                f"done. The plugin in this QGIS is qgis-puppeteer {__version__}. If the caller "
                "is newer, install the same version in this QGIS"
            )
        return handler(params)

    return checked


# ==============================================================
# アダプタ構築：各ツール関数を `(params: dict) -> Any` に整形
# ==============================================================


def build_handlers(iface: Any | None = None) -> dict[str, Handler]:
    """ADR-0001 §5 の 14 ツールに対応する handler 群を返す。

    `qgis_puppeteer.qgis_tools.*` の import に失敗した場合は空 dict を返す。
    呼び出し側は戻り値をそのまま `Worker.register_handler(...)` に渡す想定。

    :param iface: QGIS の `QgisInterface`（GUI モード時）。headless なら None。
    :return: command 名 → Handler のマッピング。
    """
    try:
        from qgis_puppeteer.qgis_tools import (  # type: ignore[import-not-found]
            canvas_tools,
            dialog_handler_tools,
            exception_recorder,
            layer_tools,
            leftover_tools,
            message_recorder,
            python_executor,
            render_tools,
            screenshot_tools,
            ui_tools,
        )
    except ImportError as e:
        logger.warning(
            "Could not import qgis_puppeteer.qgis_tools: %s. "
            "Handlers will not be registered; Worker will respond with "
            "INVALID_COMMAND to QGIS tool calls.",
            e,
        )
        return {}

    handlers: dict[str, Handler] = {}

    # ------------------------------------------------------------
    # Layer Tools
    # ------------------------------------------------------------

    handlers["qgis_list_layers"] = lambda _params: layer_tools.list_layers(iface)

    handlers["qgis_get_layer_info"] = lambda params: layer_tools.get_layer_info(
        params["layer_name"], iface
    )

    handlers["qgis_select_features"] = lambda params: layer_tools.select_features(
        params["layer_name"], params["expression"], iface, wait=params.get("wait", True)
    )

    handlers["qgis_get_selected_features"] = lambda params: layer_tools.get_selected_features(
        params["layer_name"], params.get("limit", 100), iface
    )

    # ------------------------------------------------------------
    # Python Executor（3-tier permission system）
    # ------------------------------------------------------------

    handlers["qgis_execute_python"] = lambda params: python_executor.execute_python(
        params["code"], iface
    )

    handlers["qgis_execute_with_permission"] = lambda params: (
        python_executor.execute_with_permission(params["code"], params["permission"], iface)
    )

    def _get_whitelist(_params: dict[str, Any]) -> dict[str, Any]:
        pm = python_executor.get_permission_manager()
        return {
            "whitelist": pm.get_whitelist(),
            "session_allowed": pm.get_session_allowed(),
        }

    handlers["qgis_get_whitelist"] = _get_whitelist

    def _clear_session(_params: dict[str, Any]) -> dict[str, Any]:
        pm = python_executor.get_permission_manager()
        pm.clear_session()
        return {"success": True, "message": "Session permissions cleared"}

    handlers["qgis_clear_session_permissions"] = _clear_session

    # ------------------------------------------------------------
    # Screenshot & Canvas
    # ------------------------------------------------------------

    handlers["qgis_screenshot"] = lambda params: screenshot_tools.take_screenshot(
        params.get("output_path"),
        params.get("width"),
        params.get("height"),
        iface,
        overwrite=params.get("overwrite", False),
    )

    handlers["qgis_render_map"] = lambda params: render_tools.render_map(
        params.get("output_path"),
        extent=params.get("extent"),
        crs=params.get("crs"),
        width=params.get("width"),
        height=params.get("height"),
        dpi=params.get("dpi"),
        layers=params.get("layers"),
        background_color=params.get("background_color"),
        antialiasing=params.get("antialiasing", True),
        draw_labels=params.get("draw_labels", True),
        draw_selection=params.get("draw_selection", True),
        overwrite=params.get("overwrite", False),
        iface=iface,
    )

    handlers["qgis_get_canvas_extent"] = lambda _params: screenshot_tools.get_canvas_extent(iface)

    handlers["qgis_set_canvas_extent"] = lambda params: screenshot_tools.set_canvas_extent(
        params["xmin"],
        params["ymin"],
        params["xmax"],
        params["ymax"],
        iface,
        wait=params.get("wait", True),
    )

    # テストのあとに残った状態（#28）
    handlers["qgis_get_leftover_state"] = lambda params: leftover_tools.get_leftover_state(
        params, iface
    )

    # キャンバスへのマウスとキー（#26）。引数は params のまま渡す
    handlers["qgis_canvas_mouse"] = lambda params: canvas_tools.canvas_mouse(params, iface)
    handlers["qgis_press_key"] = lambda params: canvas_tools.press_key(params, iface)

    # ------------------------------------------------------------
    # UI Tools（iface 不要：QApplication をグローバル探索）
    # ------------------------------------------------------------

    handlers["qgis_snapshot_ui"] = lambda params: ui_tools.snapshot_ui(
        max_depth=params.get("max_depth", 8),
        include_invisible=params.get("include_invisible", False),
        include_main_window=params.get("include_main_window", False),
    )

    handlers["qgis_click_widget"] = lambda params: ui_tools.click_widget(
        params["selector"],
        iface,
        wait=params.get("wait", True),
        kind=params.get("kind", "left"),
        cell=params.get("cell"),
    )

    # 値の操作は Locator のメソッドと 1 対 1（ADR-0007 D1）。Worker は呼ばれた名前で操作を知る
    handlers["qgis_fill"] = lambda params: ui_tools.fill(
        params["selector"],
        params["value"],
        iface,
        wait=params.get("wait", True),
        verify=params.get("verify", True),
        commit=params.get("commit", True),
    )
    handlers["qgis_blur"] = lambda params: ui_tools.blur(params["selector"], iface)
    handlers["qgis_select"] = lambda params: ui_tools.select(
        params["selector"],
        params["value"],
        iface,
        wait=params.get("wait", True),
        verify=params.get("verify", True),
    )
    handlers["qgis_check"] = lambda params: ui_tools.check(
        params["selector"],
        iface,
        wait=params.get("wait", True),
        verify=params.get("verify", True),
        cell=params.get("cell"),
    )
    handlers["qgis_uncheck"] = lambda params: ui_tools.uncheck(
        params["selector"],
        iface,
        wait=params.get("wait", True),
        verify=params.get("verify", True),
        cell=params.get("cell"),
    )
    handlers["qgis_set_value"] = lambda params: ui_tools.set_value(
        params["selector"],
        params["value"],
        iface,
        wait=params.get("wait", True),
        verify=params.get("verify", True),
        cell=params.get("cell"),
    )

    handlers["qgis_read_rows"] = lambda params: ui_tools.read_rows(params, iface)

    handlers["qgis_close_widget"] = lambda params: ui_tools.close_widget(
        params["selector"], iface, wait=params.get("wait", True)
    )

    handlers["qgis_check_actionability"] = lambda params: ui_tools.check_actionability(
        params["selector"], iface, operation=params.get("operation")
    )

    # ------------------------------------------------------------
    # Dialog Handlers（ADR-0002 Roadmap "Dialog handler"）
    # ------------------------------------------------------------

    handlers["qgis_register_dialog_handler"] = lambda params: (
        dialog_handler_tools.register_dialog_handler(params, iface)
    )
    handlers["qgis_unregister_dialog_handler"] = lambda params: (
        dialog_handler_tools.unregister_dialog_handler(params, iface)
    )
    handlers["qgis_list_dialog_handlers"] = lambda params: (
        dialog_handler_tools.list_dialog_handlers(params, iface)
    )
    handlers["qgis_clear_dialog_handlers"] = lambda params: (
        dialog_handler_tools.clear_dialog_handlers(params, iface)
    )

    # ------------------------------------------------------------
    # Uncaught exception recorder（ADR-0002 §17 / Roadmap "Qt 未捕捉例外"）
    # ------------------------------------------------------------
    # plugin が build_handlers() を呼んだ時点で sys.excepthook を hook する。
    # 冪等なので fresh_qgis 経由の再 init でも安全。

    exception_recorder.install_excepthook()

    def _get_recent_exceptions(params: dict[str, Any]) -> dict[str, Any]:
        limit = params.get("limit") if isinstance(params, dict) else None
        if not isinstance(limit, int):
            limit = None
        return {
            "exceptions": exception_recorder.get_recent(limit=limit),
            "max_buffer_size": exception_recorder.size_limit(),
        }

    def _clear_recent_exceptions(_params: dict[str, Any]) -> dict[str, Any]:
        exception_recorder.clear()
        return {"ok": True}

    handlers["qgis_get_recent_exceptions"] = _get_recent_exceptions
    handlers["qgis_clear_recent_exceptions"] = _clear_recent_exceptions

    # ------------------------------------------------------------
    # QgsMessageLog recorder（#5 / ロードマップ B5c）
    # ------------------------------------------------------------
    # 例外を捕まえてログに流すプラグインの失敗は excepthook を通らない。
    # 冪等なので再 init でも二重に購読しない。

    try:
        message_recorder.install()
    except Exception:  # noqa: BLE001 - 記録できなくても他の handler は使える
        logger.exception("Could not subscribe to QgsMessageLog")

    def _get_recent_messages(params: dict[str, Any]) -> dict[str, Any]:
        p = params if isinstance(params, dict) else {}
        try:
            messages = message_recorder.get_recent(
                min_level=p.get("min_level"),
                tags=_str_list(p.get("tags"), "tags"),
                sources=_str_list(p.get("sources"), "sources"),
                after_seq=_opt_int(p.get("after_seq"), "after_seq"),
                limit=_opt_int(p.get("limit"), "limit"),
            )
        except ValueError as e:
            return {"success": False, "error": str(e)}
        return {
            "messages": messages,
            "last_seq": message_recorder.last_seq(),
            "max_buffer_size": message_recorder.size_limit(),
        }

    def _clear_recent_messages(_params: dict[str, Any]) -> dict[str, Any]:
        message_recorder.clear()
        return {"ok": True, "last_seq": message_recorder.last_seq()}

    handlers["qgis_get_recent_messages"] = _get_recent_messages
    handlers["qgis_clear_recent_messages"] = _clear_recent_messages

    return {name: _refuse_unknown_params(name, h) for name, h in handlers.items()}


def _str_list(value: Any, name: str) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str) or not isinstance(value, list):
        raise ValueError(f"{name} must be a list of strings")
    return [str(v) for v in value]


def _opt_int(value: Any, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    return value


def build_test_handlers(iface: Any | None = None) -> dict[str, Handler]:
    """ADR-0002 Roadmap "Worker test handler 追加": ``test.*`` namespace handlers。

    本関数は ``QPUPPETEER_ALLOW_TEST_HANDLERS=1`` の Worker でのみ呼ばれる前提
    （plugin.py 側で env を check して dispatch）。Worker.register_handler は
    ``test.*`` プレフィックスを env なしで登録しようとすると拒否する（ADR-0001
    §12.4）。

    現状の handler セット:

    - ``test.signal_spy_start(selector, signal, max_emissions?)`` →
      ``{spy_id, matched, diagnostics}``
    - ``test.signal_spy_get_emissions(spy_id, since_index?)`` →
      ``{found, count, emissions, next_index}``
    - ``test.signal_spy_count(spy_id)`` → ``{found, count}``
    - ``test.signal_spy_stop(spy_id)`` → ``{ok}``
    - ``test.wait_for_signal(selector, signal, timeout_ms?)`` →
      ``{fired, args, timed_out}``
    """
    try:
        from qgis_puppeteer.qgis_tools import (  # type: ignore[import-not-found]
            signal_spy,
            ui_tools,
        )
    except ImportError as e:
        logger.warning(
            "Could not import qgis_tools for test handlers: %s. "
            "test.signal_spy_* / test.wait_for_signal will not be registered.",
            e,
        )
        return {}

    handlers: dict[str, Handler] = {}

    def _resolve_widget(selector: dict[str, Any]) -> tuple[Any, Any]:
        # ui_tools._find_widget は ``(widget, diag)`` を返すので互換させる
        return ui_tools._find_widget(selector)  # noqa: SLF001 - 内部 API 利用

    def _signal_spy_start(params: dict[str, Any]) -> dict[str, Any]:
        return signal_spy.start_spy(
            widget_resolver=_resolve_widget,
            selector=params["selector"],
            signal_name=params["signal"],
            max_emissions=params.get("max_emissions"),
            is_secret=ui_tools._is_secret_widget,  # noqa: SLF001 - 内部 API 利用
        )

    def _signal_spy_get_emissions(params: dict[str, Any]) -> dict[str, Any]:
        return signal_spy.get_emissions(
            int(params["spy_id"]),
            since_index=int(params.get("since_index", 0)),
        )

    def _signal_spy_count(params: dict[str, Any]) -> dict[str, Any]:
        result = signal_spy.get_emissions(int(params["spy_id"]))
        return {"found": result["found"], "count": result["count"]}

    def _signal_spy_stop(params: dict[str, Any]) -> dict[str, Any]:
        return signal_spy.stop_spy(int(params["spy_id"]))

    def _wait_for_signal(params: dict[str, Any]) -> dict[str, Any]:
        # blocking wait（local QEventLoop）。timeout_ms 既定 5000ms。
        from qgis.PyQt.QtCore import QEventLoop, QTimer  # type: ignore[import-not-found]

        widget, diag = _resolve_widget(params["selector"])
        if widget is None:
            return {
                "fired": False,
                "args": None,
                "timed_out": False,
                "matched": False,
                "diagnostics": dict(diag) if diag is not None else None,
                **signal_spy.selector_failure(diag),
            }
        signal = getattr(widget, params["signal"], None)
        if signal is None or not hasattr(signal, "connect"):
            raise ValueError(f"widget does not expose connectable signal {params['signal']!r}")
        timeout_ms = int(params.get("timeout_ms", 5000))
        captured: dict[str, Any] = {"fired": False, "args": None}
        loop = QEventLoop()

        def _on_emit(*args: Any) -> None:
            captured["fired"] = True
            try:
                try:
                    secret = ui_tools._is_secret_widget(widget)  # noqa: SLF001 - 内部 API 利用
                except RuntimeError:  # 部品がもう無い（destroyed など）。中身は伏せる
                    secret = True
                captured.update(signal_spy.emission_record(args, secret=secret))
            finally:
                loop.quit()

        signal.connect(_on_emit)
        QTimer.singleShot(timeout_ms, loop.quit)
        loop.exec()
        with contextlib.suppress(TypeError, RuntimeError):
            signal.disconnect(_on_emit)
        return {
            "fired": captured["fired"],
            "args": captured["args"],
            "timed_out": not captured["fired"],
            "matched": True,
            **({"masked": True} if captured.get("masked") else {}),
        }

    handlers["test.signal_spy_start"] = _signal_spy_start
    handlers["test.signal_spy_get_emissions"] = _signal_spy_get_emissions
    handlers["test.signal_spy_count"] = _signal_spy_count
    handlers["test.signal_spy_stop"] = _signal_spy_stop
    handlers["test.wait_for_signal"] = _wait_for_signal
    return {name: _refuse_unknown_params(name, h) for name, h in handlers.items()}
