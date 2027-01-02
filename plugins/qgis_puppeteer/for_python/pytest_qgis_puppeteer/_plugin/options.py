"""pytest のオプションと設定を登録する。"""

from __future__ import annotations

import pytest

from pytest_qgis_puppeteer._plugin.state import (
    DEFAULT_DIAG_DIR,
    DEFAULT_WORKER_REGISTER_TIMEOUT_S,
    ENV_QGIS_BIN,
    ENV_QGIS_COMMAND,
    ENV_QGIS_PYTHON,
)


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("qgis-puppeteer", "qgis-puppeteer E2E options")
    group.addoption(
        "--qgis-bin",
        dest="qgis_bin",
        default=None,
        help="Path to QGIS executable (e.g. qgis-bin.exe). "
        f"Falls back to ${ENV_QGIS_BIN} or [tool.pytest.ini_options] qgis_bin.",
    )
    group.addoption(
        "--qgis-python",
        dest="qgis_python",
        default=None,
        help="Path to QGIS-bundled Python launcher (used to spawn the Hub subprocess "
        "with PyQt available). E.g. python-qgis-ltr.bat / python-qgis.bat. "
        f"Falls back to ${ENV_QGIS_PYTHON} or qgis_python ini.",
    )
    group.addoption(
        "--qgis-args",
        dest="qgis_args",
        default=None,
        help="Extra arguments for QGIS executable (shell-style quoting).",
    )
    group.addoption(
        "--qgis-command",
        dest="qgis_command",
        default=None,
        help="Full QGIS launch command (shell-style). When set, it is used instead "
        "of --qgis-bin / --qgis-args, which are then ignored. Use this when QGIS must "
        "be started via a "
        "host-specific wrapper (e.g. a launcher.bat that sets up app-specific "
        "env vars or DB connection info before launching QGIS). "
        f"Falls back to ${ENV_QGIS_COMMAND} or [tool.pytest.ini_options] qgis_command.",
    )
    group.addoption(
        "--qgis-hub-address",
        dest="qgis_hub_address",
        default=None,
        help="Dev mode only: connect to the running Hub at this host:port instead of "
        "the addresses listed in its Hub file (the token and the TLS fingerprint "
        "still come from the file). Use it when the Hub is reached through an "
        "address it does not know, e.g. a port forwarded by a VM's NAT.",
    )
    # ADR-0003 Phase 1 / 2: Test Environments の active env 選択
    group.addoption(
        "--qgis-env",
        dest="qgis_env",
        default=None,
        help="Select environment(s) from qgis_environments.toml. "
        "Tests with @pytest.mark.qgis_env('<name>') matching the selection run; "
        "others are deselected. Forms: '--qgis-env=NAME' (single env), "
        "'--qgis-env=A,B' (multiple envs run sequentially), "
        "'--qgis-env=all' (all envs). For multi/all forms each env runs in "
        "its own pytest session and the exit codes are aggregated.",
    )
    # ADR-0003 Phase 4: --qgis-list-envs / --qgis-env-strict
    group.addoption(
        "--qgis-list-envs",
        dest="qgis_list_envs",
        action="store_true",
        default=False,
        help="List all environments declared in qgis_environments.toml and exit. "
        "Useful for debugging --qgis-env=NAME selection or for shell completion.",
    )
    group.addoption(
        "--qgis-env-strict",
        dest="qgis_env_strict",
        action="store_true",
        default=False,
        help="In meta-parent mode, treat 'no tests collected' (pytest exit 5) for "
        "any env as a real failure (aggregated exit 1) instead of absorbing it. "
        "Use when CI must guarantee that the named envs actually contain tests.",
    )

    parser.addini("qgis_bin", "Path to QGIS executable.", default="")
    parser.addini(
        "qgis_python",
        "Path to QGIS-bundled Python launcher (for Hub subprocess spawn).",
        default="",
    )
    parser.addini(
        "qgis_args",
        "Extra arguments for QGIS executable.",
        type="args",
        default=[],
    )
    parser.addini(
        "qgis_command",
        "Full QGIS launch command. When set, qgis_bin/qgis_args are ignored.",
        type="args",
        default=[],
    )
    parser.addini(
        "qgis_startup_timeout",
        "Worker register wait timeout (seconds).",
        default=str(DEFAULT_WORKER_REGISTER_TIMEOUT_S),
    )
    parser.addini(
        "qgis_diag_dir",
        "Output directory for diagnostic bundles on failure.",
        default=DEFAULT_DIAG_DIR,
    )
    # B5b (ADR-0002 §13.1): action 完了後に per-action screenshot を撮るかどうか。
    # 既定 ON。RTT が action ごとに +1 回（10〜140ms）増える点だけ留意。
    # 重い test suite で off にしたい場合は false を指定する。
    parser.addini(
        "qgis_diag_capture_screenshots",
        "Capture per-action screenshots into the diagnostic bundle on test failure. "
        "Set 'false' to disable (default: 'true').",
        default="true",
    )
    # ADR-0002 §10.7 / §17.5: 失敗連鎖防止の自動 fresh_qgis。前テストの call フェーズが
    # failed なら、次テスト setup 時に ``fresh_qgis`` marker を動的付与して QGIS を
    # 再起動する。1 件の失敗で QGIS 状態が壊れて以降全滅する事故への保険。
    # ``session`` なら次の 1 本ではなく session の QGIS そのものを起こし直す（#11）。
    # 既定 OFF（QGIS の起動は ~10s のコスト）。
    parser.addini(
        "qgis_auto_fresh_after_failure",
        "After a test failure, 'true' runs the next test on a fresh QGIS "
        "(@pytest.mark.fresh_qgis); 'session' restarts the session QGIS before the "
        "next test that uses `qgis`. Default: 'false'.",
        default="false",
    )
    # ADR-0002 §17 / Roadmap "Qt 未捕捉例外 → fail 連動": Worker 内の sys.excepthook
    # に積まれた未捕捉例外を test 終了時に検査し、1 件でも有れば test を fail に
    # 落とす。Qt slot 内の例外 (C++ → Python boundary で握り潰される) も pytest が
    # 反映できるようになる「silent failure 根絶」スイッチ。
    # 既定 ON（テストが緑なら本当に緑、を保証する基本機能）。
    parser.addini(
        "qgis_fail_on_uncaught_exception",
        "Fail the test if the Worker recorded any uncaught exceptions during the "
        "call phase. Catches Qt slot exceptions that would "
        "otherwise be swallowed. Default: 'true'.",
        default="true",
    )
    # #5 / ロードマップ B5c: QgsMessageLog に流れたメッセージで落とす（opt-in）。
    # 例外を捕まえてログに流すプラグインの失敗は excepthook を通らないので、
    # 上の uncaught exception の仕組みでは拾えない。
    parser.addini(
        "qgis_fail_on_message_level",
        "Fail the test if the Worker logged a QgsMessageLog message at this level "
        "or above during the call phase: info, warning or critical. Includes "
        "message bar messages. Default: '' (off).",
        default="",
    )
    # #28: テストのあとに残った状態（閉じ忘れの窓、編集中のレイヤなど）を見つける。
    # 項目は _leftover.ITEMS から。既定はどれも見ない（opt-in）。
    parser.addini(
        "qgis_leftover_fail",
        "State a test must not leave behind; found after teardown, it errors the "
        "test. Items: dialogs popup editing editing_modified map_tool selection "
        "layer_tree layers active_layer project_dirty message_bar. Default: none.",
        type="args",
        default=[],
    )
    parser.addini(
        "qgis_leftover_warn",
        "Like qgis_leftover_fail, but only warns (QgisLeftoverWarning). Default: none.",
        type="args",
        default=[],
    )
    parser.addini(
        "qgis_message_allowlist",
        "Messages ignored by qgis_fail_on_message_level, one per line: a regex "
        "searched in the message, or '<tag>::<regex>'. Lines starting with # are "
        "comments.",
        type="linelist",
        default=[],
    )
