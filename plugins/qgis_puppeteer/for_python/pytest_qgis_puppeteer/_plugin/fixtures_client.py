"""Hub につなぐクライアントと、操作の記録の fixture。"""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Generator, Iterator
from pathlib import Path
from typing import Any

import pytest

from pytest_qgis_puppeteer._action_recorder import ActionRecorder
from pytest_qgis_puppeteer._plugin.bundle import (
    pending_screenshot_dir,
    resolve_diag_capture_screenshots,
)
from pytest_qgis_puppeteer._plugin.settings import hub_address
from pytest_qgis_puppeteer._plugin.state import CONFIG_ATTR_ROUTES
from pytest_qgis_puppeteer._routing import Routes, get_default, usable
from pytest_qgis_puppeteer.automation_client import E2EAutomationClient

logger = logging.getLogger(__name__)


@pytest.fixture(scope="session")
def qgis_client(
    pytestconfig: pytest.Config,
    qgis_hub_process: subprocess.Popen[bytes] | None,
    qgis_hub_file: Path,
    qgis_action_recorder: ActionRecorder,
) -> Iterator[E2EAutomationClient]:
    del qgis_hub_process
    client = E2EAutomationClient(hub_file=qgis_hub_file, address=hub_address(pytestconfig))
    client.connect()
    # ADR-0002 §13 / B5a: 各 ``call(...)`` を timeline に記録し、test 失敗時の
    # diagnostic bundle に ``actions.jsonl`` として吐き出す。test 単位の clear は
    # ``_per_test_action_recorder`` (autouse) で行う。
    client.set_recorder(qgis_action_recorder)
    try:
        yield client
    finally:
        client.close()


@pytest.fixture(scope="session")
def qgis_action_recorder() -> ActionRecorder:
    """E2E test の Worker call timeline を蓄積する recorder。

    session 1 つに 1 instance。autouse の function-scope fixture
    （``_per_test_action_recorder``）が test ごとに ``clear()`` を呼ぶため、
    test 内で見える actions はその test 内で発火したものだけ。
    """
    return ActionRecorder()


@pytest.fixture(autouse=True)
def _per_test_action_recorder(
    request: pytest.FixtureRequest,
    qgis_action_recorder: ActionRecorder,
    pytestconfig: pytest.Config,
) -> Iterator[None]:
    """各 test の冒頭で recorder を ``clear()`` する autouse fixture。

    session-scope の recorder を test 単位の timeline として使うための仕掛け。
    ``qgis_client`` が要求されない test では recorder は使われないので、
    clear のコスト（list を空にする O(n)）だけ。

    B5b: ini の ``qgis_diag_capture_screenshots`` が true（既定）なら、test 単位の
    pending screenshot dir を作って recorder.set_screenshot_dir(...) する。失敗時は
    ``dump_diagnostic_bundle`` が pending dir を bundle/screenshots/ に rename する。
    成功時は teardown で pending dir を削除する。

    diagnostic bundle dump（``dump_diagnostic_bundle``）は本 fixture とは独立に、
    ``pytest_runtest_makereport`` フックから recorder を直接参照して書き出す。
    """
    qgis_action_recorder.clear()
    # step stack も念のため reset（前 test が step 中に SystemExit 等で死んだ保険）
    qgis_action_recorder.reset_step_stack()

    # B5b: per-action screenshot capture
    pending_dir: Path | None = None
    if resolve_diag_capture_screenshots(pytestconfig):
        pending_dir = pending_screenshot_dir(pytestconfig, request.node)
        try:
            pending_dir.mkdir(parents=True, exist_ok=True)
            qgis_action_recorder.set_screenshot_dir(pending_dir)
        except OSError:
            logger.warning("Could not create pending screenshot dir %s", pending_dir, exc_info=True)
            pending_dir = None
            qgis_action_recorder.set_screenshot_dir(None)

    try:
        yield
    finally:
        # capture を解除（fixture teardown 後の call が pending に書き残さないように）
        qgis_action_recorder.set_screenshot_dir(None)
        # 成功時のみ pending dir を削除。失敗時は ``dump_diagnostic_bundle`` が
        # 既に bundle/screenshots/ へ rename しているので存在しない。
        if pending_dir is not None and pending_dir.exists():
            import shutil

            shutil.rmtree(pending_dir, ignore_errors=True)


def routes_of(config: pytest.Config) -> Routes:
    """fixture が ``use_instance`` で決めた宛先の記録。"""
    routes = getattr(config, CONFIG_ATTR_ROUTES, None)
    if routes is None:
        routes = Routes()
        setattr(config, CONFIG_ATTR_ROUTES, routes)
    return routes


@pytest.hookimpl(hookwrapper=True)
def pytest_fixture_setup(
    fixturedef: Any, request: pytest.FixtureRequest
) -> Generator[None, Any, None]:
    """``use_instance`` で宛先を変えた fixture を覚える（`_qgis_routing`）。"""
    routes = routes_of(request.config)
    name = fixturedef.argname
    if name == "qgis_client":
        outcome = yield
        if outcome.excinfo is None:
            routes.set_client(fixturedef, outcome.get_result())
        return
    before = get_default(routes.client)
    yield
    # qgis は自分で戻す
    if routes.client is not None and name not in ("qgis", "_qgis_routing"):
        routes.note_setup(fixturedef, name, before)


def pytest_fixture_post_finalizer(fixturedef: Any, request: pytest.FixtureRequest) -> None:
    routes = getattr(request.config, CONFIG_ATTR_ROUTES, None)
    if routes is not None:
        routes.note_finished(fixturedef)


@pytest.fixture(autouse=True)
def _qgis_routing(request: pytest.FixtureRequest) -> Iterator[None]:
    """テストごとに、``qgis_client`` の宛先を決めて、終わりに戻す。

    module や session の fixture（``spawn_qgis_fixture(yield_client=True)`` など）が
    ``use_instance`` で決めた宛先は、その fixture を引数に書いたテストにだけ効かせる。
    テストの中で ``use_instance`` した宛先も、次のテストに残さない。
    """
    routes = routes_of(request.config)
    client = routes.client if "qgis_client" in request.fixturenames else None
    if client is None:
        yield
        return
    before = get_default(client)
    client.use_instance(routes.for_test(request.fixturenames))
    try:
        yield
    finally:
        client.use_instance(usable(before))
