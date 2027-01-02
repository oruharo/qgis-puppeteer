"""``qgis`` の宛先はテストごとに決まり、ほかのテストに残らない。

session の QGIS、``spawn_qgis``、``spawn_qgis_fixture(yield_client=True / False)``、
``fresh_qgis``、起こし直し、``pytest_qgis_ready`` を組み合わせる。QGIS も Hub も使わない
（``test_lost_qgis`` の代役。``ping()`` は、届いた QGIS の instance_id を返す）。
"""

from __future__ import annotations

from typing import Any

import pytest

from .test_lost_qgis import run  # noqa: F401 - fixture

pytest_plugins = ["pytester"]

_MODULE_QGIS = """
from pytest_qgis_puppeteer.spawn import spawn_qgis_fixture

other_client = spawn_qgis_fixture(scope="module", qgis_bin="qgis", yield_client=True)
other_worker = spawn_qgis_fixture(scope="module", qgis_bin="qgis", yield_client=False)
"""


def _passes(run: Any, tests: str, count: int, **kwargs: Any) -> Any:  # noqa: F811
    result = run(tests, **kwargs)
    result.assert_outcomes(passed=count)
    return result


class TestUseInstanceInsideATest:
    @pytest.mark.parametrize("end", ["pass", "raise ValueError"])
    def test_it_does_not_reach_the_next_test(self, run: Any, end: str) -> None:  # noqa: F811
        result = run(
            f"""
from conftest import fake_spawn

def test_switch(qgis, qgis_process):
    with fake_spawn(automation_client=qgis) as w:
        qgis.use_instance(w.instance_id)
        assert qgis.ping() == w.instance_id
        {end}

def test_next(qgis, qgis_process):
    assert qgis.ping() == qgis_process.worker.instance_id

def test_client_only(automation_client):
    assert automation_client.default is None
"""
        )
        failed = int(end != "pass")
        result.assert_outcomes(passed=3 - failed, failed=failed)

    def test_it_is_undone_before_the_fixtures_are_cleaned_up(
        self,
        run: Any,  # noqa: F811
    ) -> None:
        _passes(
            run,
            """
from conftest import fake_spawn

@pytest.fixture
def opened(qgis, qgis_process):
    yield
    assert qgis.ping() == qgis_process.worker.instance_id

def test_switch(qgis, opened):
    with fake_spawn(automation_client=qgis) as w:
        qgis.use_instance(w.instance_id)
""",
            1,
        )

    def test_without_the_qgis_fixture(self, run: Any) -> None:  # noqa: F811
        _passes(
            run,
            """
from conftest import fake_spawn

def test_switch(automation_client):
    with fake_spawn(automation_client=automation_client) as w:
        automation_client.use_instance(w.instance_id)

def test_next(automation_client):
    assert automation_client.default is None
""",
            2,
        )


class TestModuleScopedQgis:
    def test_only_the_tests_that_ask_for_it_go_there(self, run: Any) -> None:  # noqa: F811
        _passes(
            run,
            """
def test_before(qgis, hub_ready): assert qgis.ping() == hub_ready

def test_other(other_client): assert other_client.ping() == "lost-test-2"

def test_session(qgis, hub_ready): assert qgis.ping() == hub_ready

def test_both_fixtures(qgis, other_client): assert qgis.ping() == "lost-test-2"

@pytest.mark.usefixtures("other_client")
def test_usefixtures(qgis): assert qgis.ping() == "lost-test-2"

def test_session_again(qgis, hub_ready): assert qgis.ping() == hub_ready

def test_client_only(automation_client): assert automation_client.default is None
""",
            7,
            conftest=_MODULE_QGIS,
        )

    def test_when_it_starts_before_the_session_qgis(self, run: Any) -> None:  # noqa: F811
        """準備のフックと起動の間のメッセージも、session の QGIS のものになる。"""
        _passes(
            run,
            """
import conftest

def test_other(other_client): assert other_client.ping() == "lost-test-1"

def test_session(qgis, hub_ready):
    assert hub_ready == "lost-test-2"
    assert qgis.ping() == hub_ready
    assert conftest.READY == [("lost-test-2", "lost-test-2", "session")]

def test_both(qgis, other_client): assert qgis.ping() == "lost-test-1"
""",
            3,
            conftest=_MODULE_QGIS
            + """
READY = []

def pytest_qgis_ready(config, client, instance_id, kind):
    READY.append((instance_id, client.ping(), kind))
""",
        )

    def test_a_worker_fixture_leaves_the_target_alone(self, run: Any) -> None:  # noqa: F811
        _passes(
            run,
            """
def test_session(qgis, other_worker, hub_ready): assert qgis.ping() == hub_ready

def test_switch(qgis, other_worker):
    qgis.use_instance(other_worker.instance_id)
    assert qgis.ping() == other_worker.instance_id

def test_next(qgis, hub_ready): assert qgis.ping() == hub_ready
""",
            3,
            conftest=_MODULE_QGIS,
        )

    def test_a_fixture_that_never_restores(self, run: Any, pytester: Any) -> None:  # noqa: F811
        """``use_instance`` したきりの fixture も、片付いたら前の宛先に戻る。"""
        pytester.makepyfile(
            test_later="def test_later(automation_client): assert automation_client.default is None"
        )
        _passes(
            run,
            """
@pytest.fixture(scope="module")
def routed(automation_client, other_worker):
    automation_client.use_instance(other_worker.instance_id)
    return automation_client

def test_routed(routed, qgis): assert qgis.ping() == "lost-test-2"

def test_session(qgis, hub_ready): assert qgis.ping() == hub_ready
""",
            3,
            conftest=_MODULE_QGIS,
        )

    def test_two_of_them(self, run: Any) -> None:  # noqa: F811
        _passes(
            run,
            """
def test_a(other_client): assert other_client.ping() == "lost-test-1"

def test_b(second_client): assert second_client.ping() == "lost-test-2"

def test_a_again(other_client): assert other_client.ping() == "lost-test-1"

def test_session(qgis, hub_ready): assert qgis.ping() == hub_ready == "lost-test-3"

def test_b_again(second_client, qgis): assert qgis.ping() == "lost-test-2"
""",
            5,
            conftest=_MODULE_QGIS
            + 'second_client = spawn_qgis_fixture(qgis_bin="qgis", yield_client=True)\n',
        )

    def test_with_a_fresh_qgis(self, run: Any) -> None:  # noqa: F811
        _passes(
            run,
            """
def test_other(other_client, qgis): assert qgis.ping() == "lost-test-2"

@pytest.mark.fresh_qgis
def test_fresh(other_client, qgis): assert qgis.ping() == "lost-test-3"

def test_other_again(other_client): assert other_client.ping() == "lost-test-2"

def test_session(qgis, hub_ready): assert qgis.ping() == hub_ready
""",
            4,
            conftest=_MODULE_QGIS,
        )


class TestRestart:
    def test_in_the_middle_of_a_test(self, run: Any) -> None:  # noqa: F811
        _passes(
            run,
            """
@pytest.fixture
def opened(qgis, qgis_process):
    yield
    assert qgis.ping() == "lost-test-2"

def test_restart(qgis, opened, qgis_process):
    qgis_process.restart()
    assert qgis.ping() == "lost-test-2"

def test_next(qgis): assert qgis.ping() == "lost-test-2"

def test_client_only(automation_client): assert automation_client.default is None
""",
            3,
        )

    def test_stopped_and_started_separately(self, run: Any) -> None:  # noqa: F811
        _passes(
            run,
            """
def test_restart(qgis, qgis_process):
    qgis_process.stop()
    qgis_process.start()
    assert qgis.ping() == "lost-test-2"
""",
            1,
        )

    def test_another_target_is_kept(self, run: Any) -> None:  # noqa: F811
        _passes(
            run,
            """
def test_restart(qgis, other_client, qgis_process):
    qgis_process.restart()
    assert qgis.ping() == "lost-test-2"

def test_marked_next(qgis, qgis_process):
    assert qgis.ping() == qgis_process.worker.instance_id == "lost-test-3"
""",
            2,
            conftest=_MODULE_QGIS,
        )

    def test_after_a_failure(self, run: Any) -> None:  # noqa: F811
        result = run(
            """
from conftest import fake_spawn

def test_fails(qgis):
    with fake_spawn(automation_client=qgis) as w:
        qgis.use_instance(w.instance_id)
        raise ValueError

def test_next(qgis, qgis_process):
    assert qgis_process.start_count == 2
    assert qgis.ping() == qgis_process.worker.instance_id
""",
            ini="qgis_auto_fresh_after_failure = session",
        )
        result.assert_outcomes(passed=1, failed=1)


def test_a_failed_ready_hook_restores_the_target(run: Any) -> None:  # noqa: F811
    result = run(
        """
def test_session(qgis): pass

def test_client_only(automation_client): assert automation_client.default is None
""",
        conftest="""
def pytest_qgis_ready(config, client, instance_id, kind):
    client.use_instance("somewhere else")
    raise RuntimeError("login did not finish")
""",
    )
    result.assert_outcomes(passed=1, errors=1)
