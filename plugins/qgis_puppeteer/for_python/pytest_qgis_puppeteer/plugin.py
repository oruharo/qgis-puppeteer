"""pytest-qgis-puppeteer の pytest plugin。

pytest session が **Hub subprocess を所有** し、QGIS を `qgis_bin` で指定された
実行ファイル経由で spawn する構成。QGIS 内の QGIS Puppeteer プラグインは
`QPUPPETEER_HUB_FILE` env（pytest の Hub の Hub ファイル）を見て、自前で Hub を
spawn せずその Hub につなぐ。テストの QGIS が、ふだん使う QGIS と混ざらない。

## 設定の優先順位

CLI 引数 > 環境変数 > pyproject.toml の `[tool.pytest.ini_options]`

| 設定項目 | ini key | env | CLI |
|---|---|---|---|
| QGIS 実行ファイル | `qgis_bin` | `QPUPPETEER_QGIS_BIN` | `--qgis-bin` |
| QGIS 起動引数 | `qgis_args` | `QPUPPETEER_QGIS_ARGS` | `--qgis-args` |
| 起動コマンド全体 | `qgis_command` | `QPUPPETEER_QGIS_COMMAND` | `--qgis-command` |
| Hub spawn 用 Python | `qgis_python` | `QPUPPETEER_QGIS_PYTHON` | `--qgis-python` |
| Worker register 待機タイムアウト (秒) | `qgis_startup_timeout` | — | — |

`qgis_command` を指定すると `qgis_bin + qgis_args` の代わりに使われる。ホスト
独自の launcher (例: ホスト固有の env / DB 接続情報を立てる .bat) 経由で QGIS
を起動する場合に利用する。`qgis_python` を未指定にすると
`qgis_puppeteer.qgis_env.find_qgis_python_launcher()` で自動検出を試みる
（`qgis_bin` の隣、次に `OSGEO4W_ROOT/bin`）。

## fixture 依存順

```
qgis_hub_file → qgis_hub_process → qgis_client → qgis_process → qgis_hub_ready
                                                               │
                                                            function: qgis
```

`qgis_client` は Client 接続として Hub に残り続け、Hub の idle shutdown
発火を抑止する（Worker 起動が遅延しても Hub が落ちない保険）。

## dev モード

`QPUPPETEER_E2E_USE_RUNNING_QGIS=1`（`true` なども可）で既存 QGIS / Hub に接続して
spawn を全 skip する。書き始めや UI 操作系のデバッグ用途を想定（信頼モードが付かないので
`execute_python` を多用するテストは confirm ゲートで弾かれ、
`ConfirmationRequiredError` で落ちる）。
"""

# pytest は、このモジュールにある hook と fixture を使う。中身は _plugin/ にある
from pytest_qgis_puppeteer._plugin.checks import (
    QgisCheckSkippedWarning,
    QgisExceptionOutsideTestWarning,
)
from pytest_qgis_puppeteer._plugin.fixtures_client import (
    _per_test_action_recorder,
    _qgis_routing,
    pytest_fixture_post_finalizer,
    pytest_fixture_setup,
    qgis_action_recorder,
    qgis_client,
)
from pytest_qgis_puppeteer._plugin.fixtures_hub import qgis_hub_file, qgis_hub_process
from pytest_qgis_puppeteer._plugin.fixtures_qgis import (
    qgis,
    qgis_hub_ready,
    qgis_process,
    qgis_startup_messages,
)
from pytest_qgis_puppeteer._plugin.hooks import (
    pytest_addhooks,
    pytest_collection_modifyitems,
    pytest_configure,
    pytest_runtest_call,
    pytest_runtest_makereport,
    pytest_runtest_setup,
    pytest_runtest_teardown,
    pytest_sessionfinish,
    pytest_sessionstart,
    pytest_terminal_summary,
    pytest_testnodedown,
    pytest_unconfigure,
)
from pytest_qgis_puppeteer._plugin.leftover import _qgis_leftover_check
from pytest_qgis_puppeteer._plugin.options import pytest_addoption
from pytest_qgis_puppeteer._plugin.version_check import QgisPluginMismatchWarning

__all__ = [
    "QgisCheckSkippedWarning",
    "QgisExceptionOutsideTestWarning",
    "QgisPluginMismatchWarning",
    "_per_test_action_recorder",
    "_qgis_leftover_check",
    "_qgis_routing",
    "qgis_action_recorder",
    "qgis_client",
    "qgis_hub_file",
    "qgis_hub_process",
    "qgis_hub_ready",
    "pytest_addhooks",
    "pytest_addoption",
    "pytest_collection_modifyitems",
    "pytest_configure",
    "pytest_fixture_post_finalizer",
    "pytest_fixture_setup",
    "pytest_runtest_call",
    "pytest_runtest_makereport",
    "pytest_runtest_setup",
    "pytest_runtest_teardown",
    "pytest_sessionfinish",
    "pytest_sessionstart",
    "pytest_terminal_summary",
    "pytest_testnodedown",
    "pytest_unconfigure",
    "qgis",
    "qgis_process",
    "qgis_startup_messages",
]
