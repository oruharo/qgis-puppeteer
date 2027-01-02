"""QgisPuppeteerPlugin — `qgis_puppeteer.Worker` の QGIS ラッパ。

プラグインロード時に `Worker` を生成し Hub へ逆向き接続する。QGIS 終了時は
`aboutToQuit` + close 待機で `bye` フレームを確実に送る（graceful close）。

## 依存
- `qgis_puppeteer` 本体。このモジュール自身がその中（`qgis_puppeteer/qgis_plugin/`）
  にあるので、QGIS がプラグインフォルダの親を sys.path に入れた時点で解決する
- PyQt（QGIS 付属。QGIS 3 は PyQt5、QGIS 4 は PyQt6）

## 設定（環境変数、全て任意）
- `QPUPPETEER_HUB_FILE`     Hub ファイル（アドレスと token）。設定すると **外部所有者モード**
  になり、Hub は起こさずにその Hub ファイルの Hub につなぐ。
  無ければ既定の Hub ファイルを使い、生きた Hub がいなければ起こす
- `QPUPPETEER_WORKER_LABEL` Worker のラベル（未指定なら Hub が自動採番）
- `QPUPPETEER_HUB_LOG_FILE`  起こした Hub の stdout/stderr 出力先
  （デフォルト Hub ファイルの隣の `hub.spawn.log`）
- `QPUPPETEER_HUB_PYTHON`   Hub を起こす Python（デフォルト QGIS 同梱の bat）
"""

from __future__ import annotations

import contextlib
import functools
import importlib
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

# `Worker` は PyQt 依存のため top-level `qgis_puppeteer` からは export されない。
# サブモジュール経由で import する（プラグイン実行時は QGIS 付属の PyQt が利用可）。
from qgis.PyQt.QtCore import (
    QCoreApplication,
    QEventLoop,
    Qt,
    QTimer,
)
from qgis.PyQt.QtWidgets import QAction, QApplication

from qgis_puppeteer.hub_file import resolve_hub_file_path
from qgis_puppeteer.masking import mask_secrets
from qgis_puppeteer.qgis_tools import queued
from qgis_puppeteer.worker import Worker

from . import mcp_launcher
from .plugin_helpers import (
    CLOSE_UNWANTED_QGIS_EXIT_MS,
    ENV_HUB_PYTHON,
    ENV_QT_DIALOGS,
    _build_hub_spawn_command,
    _build_hub_spawn_env,
    _is_external_hub,
    _resolve_hub_log_file,
    _resolve_hub_python,
    discover_extensions,
    should_close_after_register_failure,
    wants_qt_dialogs,
)

logger = logging.getLogger(__name__)

# プラグインメニューの中の、このプラグインの欄の名前
MENU_NAME = "QGIS Puppeteer"

# 状態を持つ道具（``qgis_tools`` の中のモジュール）。外すときに、この順で ``release()`` を呼ぶ。
# 押したままのキーと待っている撮影を先に、記録をやめるのは最後（片付けの失敗も記録に残る）
STATEFUL_TOOLS = (
    "screenshot_tools",
    "canvas_tools",
    "dialog_handler_tools",
    "signal_spy",
    "message_recorder",
    "exception_recorder",
)

# ==============================================================
# 環境変数キー
# ==============================================================

# ENV_HUB_LOG_FILE / ENV_HUB_PYTHON は plugin_helpers 側（PyQt5 非依存層）。
ENV_WORKER_LABEL = "QPUPPETEER_WORKER_LABEL"
# 公式 launch helper が注入する相関トークン。
ENV_LAUNCH_HANDLE = "QPUPPETEER_LAUNCH_TOKEN"
# active 同 label 衝突ポリシーの env スイッチ。
ENV_WORKER_TAKEOVER = "QPUPPETEER_WORKER_TAKEOVER"
ENV_WORKER_LABEL_SUFFIX = "QPUPPETEER_WORKER_LABEL_SUFFIX"


def _resolve_conflict_policy() -> str | None:
    """env から active 同 label 衝突ポリシーを決める。

    優先度: takeover > suffix > reject(None)。両方立っていれば takeover を採る
    （より確実に label を奪取したい開発ループ意図とみなす）。値は ``"1"`` /
    ``"true"`` / ``"yes"`` を真とする緩い判定。
    """

    def _truthy(name: str) -> bool:
        return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}

    if _truthy(ENV_WORKER_TAKEOVER):
        return "takeover"
    if _truthy(ENV_WORKER_LABEL_SUFFIX):
        return "suffix"
    return None


# ==============================================================
# プラグイン本体
# ==============================================================


class QgisPuppeteerPlugin:
    """QGIS プラグインのライフサイクルを `Worker` に橋渡しする。

    QGIS が `initGui` を呼ぶと Hub に接続、`unload` を呼ぶと bye で明示切断。
    QGIS 終了時は `QgsApplication.aboutToQuit` で graceful close を走らせる。
    """

    def __init__(self, iface: Any) -> None:
        self.iface = iface
        self._worker: Worker | None = None
        self._instance_id: str | None = None
        # 登録できた、ほかのプラグインのコマンド（プラグイン名、コマンド名）
        self._extension_commands: set[tuple[str, str]] = set()
        self._keeps_launcher: bool = False
        self._about_to_quit_hooked: bool = False
        self._project_signal_hooked: bool = False
        self._menu_actions: list[Any] = []

    # ------------------------------------------------------------
    # QGIS ライフサイクル hook
    # ------------------------------------------------------------

    def initGui(self) -> None:
        """QGIS にロードされた直後に呼ばれる：Worker を起動して Hub に接続。

        Hub auto-spawn は、適切な Python interpreter が見つかった場合のみ有効化する。
        sys.executable が QGIS 本体バイナリだとそれを起動してしまうため（新しい
        QGIS プロセスが立ち上がる）、`_resolve_hub_python()` で明示的に検出する。

        外部所有者モード：`QPUPPETEER_HUB_FILE` が設定されている場合は
        Hub 所有者が外部にあるので、auto-spawn を完全に抑制して接続のみ試行する
        （pytest が起こした QGIS など）。
        """
        if wants_qt_dialogs(os.environ):
            # ファイルダイアログなどを OS のものではなく Qt のものにする。
            # ダイアログを作るときに見られるので、起動後に立てても効く
            QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, True)
            logger.info("%s is set: using Qt dialogs instead of native ones", ENV_QT_DIALOGS)

        hub_file = resolve_hub_file_path()
        label = os.environ.get(ENV_WORKER_LABEL) or None
        launch_token = os.environ.get(ENV_LAUNCH_HANDLE) or None
        conflict_policy = _resolve_conflict_policy()
        external_owner = _is_external_hub(os.environ)

        # subprocess の stdout/stderr を常にファイルに残す（DEVNULL にはしない）。
        # `hub.py` 側の Python logger が回り始める前のエラー（import 失敗、Qt fatal 等）は
        # ここでしか拾えない。デフォルトは Hub ファイルの隣の `hub.spawn.log`。
        log_file = _resolve_hub_log_file(hub_file)
        logger.info("Hub file: %s", hub_file)

        if external_owner:
            # 外部所有者モード：Hub は pytest / 外部プロセスが所有しているため
            # Worker は spawn せず接続のみ試行する。
            logger.info("External owner mode (Hub file %s); auto-spawn disabled", hub_file)
            hub_spawn_command = None
            hub_spawn_env = None
        else:
            # Hub auto-spawn 用のパラメータ。Python interpreter が見つからなければ
            # auto-spawn を諦めて接続のみ試みる（Worker 側は auto-reconnect で待つ）。
            hub_python = _resolve_hub_python()
            if hub_python is None:
                logger.warning(
                    "No suitable Python launcher for Hub auto-spawn (sys.executable=%r). "
                    "Expected python-qgis-ltr.bat or python-qgis.bat in OSGEO4W_ROOT/bin. "
                    "Override with %s=<path>. "
                    "Hub auto-spawn disabled; Worker will connect if Hub is already running.",
                    sys.executable,
                    ENV_HUB_PYTHON,
                )
                self._show_message(
                    "QGIS Puppeteer: cannot start the Hub, because QGIS's Python was not found. "
                    f"Set {ENV_HUB_PYTHON} to the full path of QGIS's Python (on Windows, "
                    "python-qgis.bat or python-qgis-ltr.bat), and restart QGIS",
                    warning=True,
                    until_closed=True,
                )
                hub_spawn_command = None
                hub_spawn_env = None
            else:
                logger.info("Hub auto-spawn python: %s (log %s)", hub_python, log_file)
                hub_spawn_command = _build_hub_spawn_command(hub_python, hub_file)
                hub_spawn_env = _build_hub_spawn_env()

        self._extension_commands.clear()
        self._worker = Worker(
            hub_file=hub_file,
            label=label,
            launch_token=launch_token,
            conflict_policy=conflict_policy,
            project=self._current_project_path(),
            hub_spawn_command=hub_spawn_command,
            hub_spawn_env=hub_spawn_env,
            hub_log_file=log_file,
            hold_requests=queued.is_held,
        )

        # QGIS 操作 handler 群を登録（iface 付きで wrap）。
        # import 失敗時は空 dict が返るので、通信層は動くが個別ツールは
        # INVALID_COMMAND を返す状態になる（診断しやすい）。
        self._register_handlers()

        # 診断用にシグナルをログに流す
        self._worker.registered.connect(self._on_registered)
        self._worker.unregistered.connect(self._on_unregistered)
        self._worker.register_failed.connect(self._on_register_failed)
        self._worker.hub_startup_failed.connect(self._on_hub_startup_failed)

        self._hook_about_to_quit()
        self._hook_project_signal()
        self._worker.connect_to_hub()

        # 想定外モーダルへの auto-respond 用 polling timer。registry が空でも tick は
        # cheap（QApplication.activeModalWidget() + dict lookup のみ）なので常時動かす。
        self._start_dialog_handler_polling()

        # Claude の設定に書く固定の起動ファイル。持ち主が別にいる QGIS
        # （pytest が起こしたものなど）は、ふだん使う Claude のつなぎ先を変えない。
        # ここでは使えないときに直すだけで、新しい版へ向け直すのは登録できてから
        self._keeps_launcher = not external_owner
        if self._keeps_launcher:
            mcp_launcher.refresh_launcher(take_over=False)
        self._add_menu()

    # ------------------------------------------------------------
    # 内部：メニュー（Claude と pytest の設定のコピー）
    # ------------------------------------------------------------

    def _add_menu(self) -> None:
        if self.iface is None:
            return
        for text, copy in (
            (
                "Copy Claude Desktop configuration",
                functools.partial(self._copy_claude_setup, mcp_launcher.desktop_config),
            ),
            (
                "Copy Claude Code command",
                functools.partial(self._copy_claude_setup, mcp_launcher.claude_code_command),
            ),
            ("Copy pytest setup command", self._copy_python_setup),
        ):
            action = QAction(text, self.iface.mainWindow())
            action.triggered.connect(copy)
            self.iface.addPluginToMenu(MENU_NAME, action)
            self._menu_actions.append(action)

    def _remove_menu(self) -> None:
        for action in self._menu_actions:
            self.iface.removePluginMenu(MENU_NAME, action)
            action.deleteLater()
        self._menu_actions.clear()

    def _copy_claude_setup(self, build: Callable[[Path], str], _checked: bool = False) -> None:
        path = mcp_launcher.launcher_path()
        if not path.is_file():
            self._show_message(f"The MCP launcher {path} does not exist; see the log", warning=True)
            return
        self._copy(build(path))

    def _copy_python_setup(self, _checked: bool = False) -> None:
        self._copy(mcp_launcher.python_setup_command(Path(__file__).resolve().parent.parent))

    def _copy(self, text: str) -> None:
        QApplication.clipboard().setText(text)
        self._show_message("Copied to the clipboard")

    def _register_handlers(self) -> None:
        """Core `qgis_*` を登録後、ほかのプラグインのハンドラを discover する。

        拡張ハンドラは「各プラグインの `puppeteer_api` モジュールを qgis_puppeteer が
        pull する」方式で収集する。相手のプラグインは qgis_puppeteer を import しなくてよい。

        discover は以下の 2 段階で実行することで、プラグインロード順に起因する
        取り逃がしを防ぐ:

        1. 現在の event loop tick の末尾（`QTimer.singleShot(0, ...)`）に 1 回。
           この時点で QGIS は他プラグインの `initGui` をすでに呼び終えている。
        2. `iface.initializationCompleted` シグナル発火時に再度。
           QGIS 完全起動後に動的ロードされたプラグインや、`initGui` 内で
           `puppeteer_api` を遅延 import しているプラグインを拾い直す。

        2 回目は、まだ登録していないコマンドだけを足す。
        """
        if self._worker is None:
            return

        # Core：遅延 import で qgis_tools の import 失敗を握る
        from .handlers import build_handlers

        core_handlers = build_handlers(self.iface)
        for command, handler in core_handlers.items():
            # Core ハンドラは `qgis_*` のみ。ほかのハンドラとは別 API 経由で登録。
            self._worker.register_core_handler(command, handler)
        logger.info("Registered %d core QGIS handlers", len(core_handlers))

        # テスト用のハンドラ (`test.*`): QPUPPETEER_ALLOW_TEST_HANDLERS=1 が
        # 立っていれば signal_spy / wait_for_signal を register。env が無ければ
        # 何も登録しない。
        import os as _os

        if _os.environ.get("QPUPPETEER_ALLOW_TEST_HANDLERS") == "1":
            from .handlers import build_test_handlers

            test_handlers = build_test_handlers(self.iface)
            for command, handler in test_handlers.items():
                try:
                    self._worker.register_handler(command, handler)
                except Exception:  # noqa: BLE001 - 二重登録 / 環境差で fail しても plugin 全体を落とさない
                    logger.warning("Could not register test handler %s", command, exc_info=True)
            if test_handlers:
                logger.info(
                    "Registered %d test.* handlers (ALLOW_TEST_HANDLERS=1)",
                    len(test_handlers),
                )

        # 他プラグインの puppeteer_api.py を discover（遅延実行）
        self._schedule_extension_discovery()

    def _schedule_extension_discovery(self) -> None:
        """Extension discover をイベントループ 1 tick 後 + 完全初期化時の両方で走らせる。

        プラグインを読み込む順番に左右されないようにするため。
        """
        # 段階 1: 現在 tick の末尾（= 他プラグイン initGui 完了後）
        QTimer.singleShot(0, self._discover_extension_handlers)

        # 段階 2: QGIS 完全初期化時（後発プラグインや遅延 import プラグイン）。
        # テスト環境や非 GUI QGIS では iface が None のことがあるのでガードする。
        if self.iface is None:
            return
        try:
            init_completed = getattr(self.iface, "initializationCompleted", None)
            if init_completed is None:
                return
            # 既に初期化完了後にロードされるケース（プラグインマネージャから後追加）
            # でも確実に走らせるため、connect 直後に手動で 1 回呼ぶ必要はない。
            # singleShot(0) が QGIS のイベントループに乗った時点でまず 1 回走る。
            init_completed.connect(self._discover_extension_handlers)
        except (AttributeError, TypeError):  # pragma: no cover - 環境差の保険
            logger.debug("initializationCompleted signal unavailable", exc_info=True)

    def _discover_extension_handlers(self) -> None:
        """他の QGIS プラグインから puppeteer_api.build_handlers を pull して登録する。

        起動の間に 2 回呼ばれる。2 回目は、まだ登録していないコマンドだけを足す。
        """
        if self._worker is None:
            return
        try:
            from qgis.utils import (  # type: ignore[import-not-found]
                plugins as qgis_plugins,
            )
        except ImportError:
            logger.debug("qgis.utils.plugins unavailable; skipping extension discovery")
            return

        registered = discover_extensions(
            plugin_names=qgis_plugins,
            iface=self.iface,
            register=self._worker.register_handler,
            known=self._extension_commands,
        )
        self._extension_commands.update(registered)
        if registered:
            logger.info(
                "Discovered %d extension handler(s): %s",
                len(registered),
                [f"{cmd} ({plug})" for plug, cmd in registered],
            )

    def unload(self) -> None:
        """QGIS がプラグインをアンロードする直前に呼ばれる：明示切断。

        `aboutToQuit` での graceful close と両方走ることがあるが、
        `Worker.disconnect_from_hub` は冪等に動く（closing フラグで保護）。
        """
        # 新しい命令が来なくなってから、道具を片付ける
        self._stop_dialog_handler_polling()
        self._remove_menu()
        self._close_worker()
        self._release_tools()

    @staticmethod
    def _release_tools() -> None:
        """状態を持つ道具を全部片付ける。1 つの失敗で、残りをやめない。"""
        for name in STATEFUL_TOOLS:
            try:
                importlib.import_module(f"qgis_puppeteer.qgis_tools.{name}").release()
            except Exception:  # noqa: BLE001 - QGIS が終わるところでは、もう使えないものもある
                logger.warning("Could not release %s", name, exc_info=True)

    # ------------------------------------------------------------
    # 内部：Dialog handler polling
    # ------------------------------------------------------------

    def _start_dialog_handler_polling(self) -> None:
        """ダイアログに自動で答えるための polling timer を開始。unload で止める。

        ``qgis_register_dialog_handler`` が登録した predicate にマッチするモーダルが
        現れたら、tick が action を発火する。
        """
        try:
            from qgis_puppeteer.qgis_tools import (  # type: ignore[import-not-found]
                dialog_handler_tools,
            )
        except ImportError:
            logger.debug("dialog_handler_tools not available; polling disabled")
            return

        self._dialog_timer = QTimer()
        # Locator の auto-wait と同じ間隔。人間が「処理されてない」と感じない程度の
        # レスポンス。
        self._dialog_timer.setInterval(250)
        self._dialog_timer.timeout.connect(dialog_handler_tools.tick)
        self._dialog_timer.start()
        logger.debug("Dialog handler polling started (interval=250ms)")

    def _stop_dialog_handler_polling(self) -> None:
        """Polling timer を止める。"""
        timer = getattr(self, "_dialog_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except Exception:  # noqa: BLE001
                logger.debug("Failed to stop dialog timer", exc_info=True)
            self._dialog_timer = None

    # ------------------------------------------------------------
    # 内部：初期化ヘルパ
    # ------------------------------------------------------------

    def _hook_project_signal(self) -> None:
        """プロジェクトの読み込み・クリア・名前変更を Worker の project に反映する。

        register は initGui 時の 1 回きりなので、ランチャー経由で起動して
        あとからプロジェクトを開く流れでは、これが無いと Hub 上の ``project``
        が永久に None のまま（プロジェクト名の selector も効かない）。

        繋ぐシグナルは 3 つ:

        - ``iface.projectRead``: 読み込み **完了後** に発火。``QgsProject.readProject``
          はレイヤ生成前に飛ぶので、こちらを使う
        - ``QgsProject.cleared``: 閉じた / 新規プロジェクト → None に戻す
        - ``QgsProject.fileNameChanged``: Save As で名前が変わる経路。
          **プロジェクトを開いたときには発火しない**（実機で確認済み）ので、
          これだけでは足りない
        """
        if self._project_signal_hooked:
            return
        try:
            from qgis.core import (  # type: ignore[import-not-found]
                QgsProject,
            )
        except ImportError:  # pragma: no cover - QGIS 外
            return
        self.iface.projectRead.connect(self._on_project_file_changed)
        project = QgsProject.instance()
        project.cleared.connect(self._on_project_file_changed)
        project.fileNameChanged.connect(self._on_project_file_changed)
        self._project_signal_hooked = True

    def _unhook_project_signal(self) -> None:
        if not self._project_signal_hooked:
            return
        try:
            from qgis.core import (  # type: ignore[import-not-found]
                QgsProject,
            )

            self.iface.projectRead.disconnect(self._on_project_file_changed)
            project = QgsProject.instance()
            project.cleared.disconnect(self._on_project_file_changed)
            project.fileNameChanged.disconnect(self._on_project_file_changed)
        except Exception:  # pragma: no cover - 既に切れている等
            logger.debug("project signal disconnect failed", exc_info=True)
        self._project_signal_hooked = False

    def _on_project_file_changed(self, *_args: object) -> None:
        if self._worker is None:
            return
        self._worker.update_project(self._current_project_path())

    def _current_project_path(self) -> str | None:
        """現在開いている QGIS プロジェクトの場所（ファイルのパスか、データベースの URI）。

        データベースに保存したプロジェクトの ``fileName()`` は、接続のパスワードを含む URI
        になる（``QgsPostgresProjectStorage::encodeUri``）。ここで返したものは Hub の一覧・
        ログ・診断に出るので、先に伏せる。
        """
        try:
            from qgis.core import (  # type: ignore[import-not-found]
                QgsProject,
            )
        except ImportError:
            return None
        path = QgsProject.instance().fileName()
        return mask_secrets(str(path)) if path else None

    def _hook_about_to_quit(self) -> None:
        """`QgsApplication.aboutToQuit` に graceful close を接続する。"""
        if self._about_to_quit_hooked:
            return
        try:
            from qgis.core import (  # type: ignore[import-not-found]
                QgsApplication,
            )

            app = QgsApplication.instance()
            if app is None:
                return
            app.aboutToQuit.connect(self._graceful_close)
            self._about_to_quit_hooked = True
        except Exception:  # pragma: no cover - ランタイム環境差
            logger.debug("Could not hook aboutToQuit", exc_info=True)

    # ------------------------------------------------------------
    # 内部：close 処理
    # ------------------------------------------------------------

    def _close_worker(self) -> None:
        """Worker を明示切断してインスタンス参照を解放する。"""
        if self._worker is None:
            return
        self._unhook_project_signal()
        try:
            self._worker.disconnect_from_hub(send_bye=True)
        except Exception:  # pragma: no cover - 防御的
            logger.debug("Error during disconnect_from_hub", exc_info=True)
        self._worker = None

    def _graceful_close(self) -> None:
        """QGIS 終了時：bye を送り、close 完了を短時間だけ待つ。

        bye が届けば、Hub は登録を覚えておかずにすぐ消す。
        `unregistered` シグナル（= close 完了）か 500ms タイムアウトのいずれかで抜ける。
        """
        if self._worker is None:
            return
        worker = self._worker  # loop.quit 接続用に参照を保持
        loop = QEventLoop()
        gone: list[bool] = []

        def _quit_on_unregistered() -> None:
            gone.append(True)
            loop.quit()

        worker.unregistered.connect(_quit_on_unregistered)
        try:
            worker.disconnect_from_hub(send_bye=True, let_hub_close=True)
            if not gone:
                QTimer.singleShot(500, loop.quit)
                loop.exec()
            if not gone:  # Hub が閉じてくれなかった
                worker.disconnect_from_hub(send_bye=False)
        finally:
            # pragma: no cover — 既に切断済み
            with contextlib.suppress(TypeError, RuntimeError):
                worker.unregistered.disconnect(_quit_on_unregistered)
            self._worker = None

    # ------------------------------------------------------------
    # 内部：Qt シグナルハンドラ（ログ用）
    # ------------------------------------------------------------

    def _on_registered(self, instance_id: str) -> None:
        # 起動ファイルの向け直しは、最初の登録のときだけ（つなぎ直しのたびにはしない）
        if self._instance_id is None and self._keeps_launcher:
            mcp_launcher.refresh_launcher()
        self._instance_id = instance_id
        logger.info("QGIS Puppeteer registered as %s", instance_id)
        self._show_message(f"QGIS Puppeteer: {instance_id}")

    def _on_unregistered(self) -> None:
        logger.info("QGIS Puppeteer disconnected from Hub")

    def _on_register_failed(self, reason: str) -> None:
        logger.warning("QGIS Puppeteer register failed: %s", reason)
        # Worker はもうつなぎ直さない。利用者が直すまで使えないので、閉じるまで残す
        self._show_message(
            f"QGIS Puppeteer: register failed ({reason})", warning=True, until_closed=True
        )
        if should_close_after_register_failure(self._instance_id, os.environ):
            self._close_unwanted_qgis(reason)

    def _close_unwanted_qgis(self, reason: str) -> None:
        """テストのために起こされたのに、登録を断られた QGIS を閉じる。

        起こした側はもう待っていないか、断られたことを知っている。誰にも
        使われない QGIS を残さない。閉じる手順は pytest の後片付けと同じ
        （モーダルを閉じてからメインウィンドウ）。それでも閉じなければ、
        ``CLOSE_UNWANTED_QGIS_EXIT_MS`` 後に自分を強制終了する。どちらも、
        なぜ消えたかを後から追えるよう QgsMessageLog と stderr に残す。
        """
        token = os.environ.get(ENV_LAUNCH_HANDLE, "")
        _note_exit(
            f"QGIS Puppeteer: this QGIS was started for a test (launch_token={token}) "
            f"but the Hub refused to register it ({reason}); closing it"
        )
        try:
            from qgis_puppeteer.qgis_tools.app_tools import close_qgis

            close_qgis(self.iface)
        except Exception:  # noqa: BLE001 - 閉じられなくても下の強制終了がある
            logger.exception("close_qgis failed")
        QTimer.singleShot(CLOSE_UNWANTED_QGIS_EXIT_MS, lambda: _force_exit(reason))

    def _on_hub_startup_failed(self, detail: str) -> None:
        logger.warning("QGIS Puppeteer Hub startup failed: %s", detail)
        self._show_message(f"QGIS Puppeteer: Hub startup failed ({detail})", warning=True)

    def _show_message(
        self, text: str, *, warning: bool = False, until_closed: bool = False
    ) -> None:
        """QGIS のメッセージバーに通知する（iface が利用可能な場合のみ）。

        5 秒で消える。``until_closed`` なら、利用者が閉じるまで残す。
        """
        try:
            from qgis.core import Qgis  # type: ignore[import-not-found]

            level = Qgis.MessageLevel.Warning if warning else Qgis.MessageLevel.Info
            mbar = getattr(self.iface, "messageBar", None)
            if mbar is None:
                return
            duration = 0 if until_closed else 5  # 0 は「消えない」
            mbar().pushMessage("QGIS Puppeteer", text, level=level, duration=duration)
        except Exception:  # pragma: no cover - ランタイム環境差
            logger.debug("Could not show message bar", exc_info=True)


def _note_exit(text: str) -> None:
    """QGIS が自分で閉じる理由を、QgsMessageLog と stderr に残す。"""
    try:
        from qgis.core import Qgis, QgsMessageLog  # type: ignore[import-not-found]

        QgsMessageLog.logMessage(text, "QGIS Puppeteer", Qgis.MessageLevel.Critical)
    except Exception:  # pragma: no cover - ランタイム環境差
        logger.debug("Could not write to QgsMessageLog", exc_info=True)
    with contextlib.suppress(Exception):
        sys.stderr.write(text + "\n")
        sys.stderr.flush()


def _force_exit(reason: str) -> None:
    """閉じきれなかった QGIS を強制終了する。待っている者はもういない。"""
    _note_exit(
        f"QGIS Puppeteer: this QGIS did not close within "
        f"{CLOSE_UNWANTED_QGIS_EXIT_MS // 1000}s after its registration was refused "
        f"({reason}); exiting"
    )
    os._exit(1)
