"""pytest-qgis-puppeteer: pytest plugin for E2E testing QGIS via qgis-puppeteer.

Public API:
    - ``expect(locator)`` — Playwright 流の web-first assertion
    - ``Locator`` — Playwright 流の widget locator（実体は ``locator`` モジュール）
    - ``WidgetNotActionableError`` / ``SelectorAmbiguousError`` — Locator が
      上げる例外
    - ``InvalidSelectorError`` — selector の書き間違い（知らないキー、値の型、
      ``scope``、正規表現）。``ValueError`` の子
    - ``QgisCommandError`` — QGIS がコマンドに ``success: false`` で答えた
      （レイヤが無い、画像を保存できない、など）ときに上がる例外
    - ``WidgetOperationError`` — その子。click / 値の設定が失敗した（入った値が
      違うことも含む）ときに上がる
    - ``QgisLeftoverWarning`` — ``qgis_leftover_warn`` の項目で、テストのあとに
      状態が残っていたときの警告
    - ``QgisCheckSkippedWarning`` — 例外とメッセージの検査が、QGIS に聞けずにできなかった
    - ``QgisExceptionOutsideTestWarning`` — テスト本体の外（起動、fixture）で未捕捉例外が出た
    - ``QgisUnusedDialogHandlerWarning`` — ``once`` の dialog handler が、一度も
      確認に答えずに外された
    - ``E2EAutomationClient`` — 同期版 AutomationClient ラッパ
    - ``ExecResult`` — ``execute_python_detailed`` の typed 戻り値
    - ``WorkerCodeError`` / ``ConfirmationRequiredError`` /
      ``NonSerializableResultError`` — ``execute_python`` が Worker 側コード例外 /
      confirm ゲート / 非直列化 result で上げる例外

    - ``Canvas`` — ``qgis.canvas()`` が返す地図。クリック、作図、キー
    - ``SessionQgis`` — ``qgis_process`` fixture の値。QGIS を起こし直す、終わるのを待つ
    - ``ModalBlockedError`` — ``wait_for_project_loaded`` の間に、モーダルが開いて進めない
    - ``QgisNotAnsweringError`` — 前に応答しなかった QGIS に、続けて頼んだ
    - ``RequestError`` — Hub か Worker が要求を断った（時間切れ、QGIS が居ない、など）

ここの ``__all__`` にある名前だけが、変えないと約束するもの。ほかのモジュールは中のもので、
予告なく変える。

pytest plugin は ``entry_points`` 経由で auto-load されるため、テストコードから
``import pytest_qgis_puppeteer.plugin`` する必要はない。fixture は自動で利用可能。
"""

from __future__ import annotations

from qgis_puppeteer.client import (
    ConfirmationRequiredError,
    NonSerializableResultError,
    RequestError,
    WorkerCodeError,
)
from qgis_puppeteer.selector_match import InvalidSelectorError

from pytest_qgis_puppeteer._asking import SelectorAmbiguousError
from pytest_qgis_puppeteer._expect import expect
from pytest_qgis_puppeteer._leftover import QgisLeftoverWarning
from pytest_qgis_puppeteer._message_check import unexpected_messages
from pytest_qgis_puppeteer._plugin.state import SessionQgis
from pytest_qgis_puppeteer._routing import QgisNotAnsweringError
from pytest_qgis_puppeteer.automation_client import (
    E2EAutomationClient,
    ExecResult,
    ModalBlockedError,
    QgisCommandError,
    QgisUnusedDialogHandlerWarning,
    WidgetOperationError,
)
from pytest_qgis_puppeteer.canvas import Canvas
from pytest_qgis_puppeteer.locator import (
    Locator,
    WidgetNotActionableError,
)
from pytest_qgis_puppeteer.plugin import (
    QgisCheckSkippedWarning,
    QgisExceptionOutsideTestWarning,
    QgisPluginMismatchWarning,
)
from pytest_qgis_puppeteer.spawn import (
    SpawnedWorker,
    WorkerLaunchFailed,
    WorkerRegisterRejected,
    WorkerRegisterTimeout,
    spawn_qgis,
    spawn_qgis_fixture,
)

__all__ = [
    "Canvas",
    "ConfirmationRequiredError",
    "E2EAutomationClient",
    "ExecResult",
    "InvalidSelectorError",
    "Locator",
    "ModalBlockedError",
    "NonSerializableResultError",
    "QgisCheckSkippedWarning",
    "QgisExceptionOutsideTestWarning",
    "QgisCommandError",
    "QgisLeftoverWarning",
    "QgisNotAnsweringError",
    "QgisPluginMismatchWarning",
    "QgisUnusedDialogHandlerWarning",
    "RequestError",
    "SelectorAmbiguousError",
    "SessionQgis",
    "SpawnedWorker",
    "WidgetNotActionableError",
    "WidgetOperationError",
    "WorkerCodeError",
    "WorkerLaunchFailed",
    "WorkerRegisterRejected",
    "WorkerRegisterTimeout",
    "expect",
    "spawn_qgis",
    "spawn_qgis_fixture",
    "unexpected_messages",
]
