"""QGIS の状態が壊れたときに、正しいテストを落とし、あとのテストを巻き込まない。

- 専用の QGIS の準備が失敗しても、宛先を戻す
- 未捕捉例外を照会できなかったら知らせ、QGIS が落ちていたらテストを落とす
- 準備で落ちたテストも「落ちた」に数えて、QGIS を起こし直す

QGIS も Hub も使わない。``qgis_client`` を、QGIS の一覧を持つ代役にする。
"""

from __future__ import annotations

from typing import Any

import pytest

pytest_plugins = ["pytester"]

# id ごとに "active" / "crashed"（急に切れた） / "closed"（別れの挨拶をした）を持つ代役
_CONFTEST = """
import contextlib
import types

import pytest
import pytest_qgis_puppeteer.spawn as spawn
from pytest_qgis_puppeteer._plugin.state import SessionQgis
from qgis_puppeteer.client import RequestError
from qgis_puppeteer.protocol import Error, ErrorCode


def _error(code):
    return RequestError(Error(code=ErrorCode(code), message=code))


class Client:
    def __init__(self):
        self.default = None
        self.states = {}
        self.raised = {}
        self.broken = None

    def use_instance(self, name):
        self.default = name

    def get_default_instance(self):
        return self.default

    def unrecorded(self):
        return contextlib.nullcontext()

    def get_recorder(self):
        return None

    def _release_dialog_handlers(self):
        return []

    def list_instances(self):
        return [
            types.SimpleNamespace(instance_id=n, label=n, pid=1, project=None, state="active")
            for n, state in self.states.items()
            if state == "active"
        ]

    def _route(self, instance=None):
        name = instance or self.default
        if self.broken is not None:
            raise self.broken
        if name is None:
            active = [n for n, s in self.states.items() if s == "active"]
            if len(active) > 1:
                raise _error("instance_ambiguous")
            if not active:
                raise _error("instance_disconnected")
            name = active[0]
        state = self.states.get(name, "closed")
        if state != "active":
            raise _error(
                "instance_disconnected" if state == "crashed" else "instance_not_found"
            )
        return name

    def ping(self):
        return self._route()

    def raise_in_slot(self, name, message):
        records = self.raised.setdefault(name, [])
        # 時計が粗く、続けて出たものは同じ時刻になる
        records.append({"seq": len(records) + 1, "type": "ValueError", "message": message})

    def get_recent_exceptions(self, instance=None):
        return list(self.raised.get(self._route(instance), []))

    def clear_recent_exceptions(self, instance=None):
        self.raised.pop(self._route(instance), None)

    def get_recent_messages(self, **_):
        return []

    def screenshot(self, **_):
        pass

    def snapshot_ui(self, **_):
        return {}


counter = [0]


@contextlib.contextmanager
def fake_spawn(*, automation_client, **_):
    counter[0] += 1
    name = f"lost-test-{counter[0]}"
    automation_client.states[name] = "active"
    try:
        yield types.SimpleNamespace(
            instance_id=name,
            label=name,
            pid=1,
            captured_stdout=lambda: [],
            captured_stderr=lambda: [],
        )
    finally:
        spawn._mark_stopped(name)
        # 止めるのに強制終了が要ると、Hub からは急に切れたように見える
        automation_client.states[name] = "crashed"


spawn.spawn_qgis = fake_spawn


@pytest.fixture(scope="session")
def qgis_client():
    return Client()


@pytest.fixture(scope="session")
def qgis_process(qgis_client):
    session = SessionQgis(lambda: fake_spawn(automation_client=qgis_client))
    session.start()
    yield session
    session.stop()


@pytest.fixture(scope="session")
def qgis_hub_ready(qgis_process):
    return qgis_process.worker.instance_id
"""


@pytest.fixture
def run(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> Any:
    from pytest_qgis_puppeteer import spawn

    # conftest が in-process で差し替えるので、終わりに戻す
    monkeypatch.setattr(spawn, "spawn_qgis", spawn.spawn_qgis)
    monkeypatch.setattr(spawn, "_stopped_instances", set())
    monkeypatch.delenv("QPUPPETEER_E2E_USE_RUNNING_QGIS", raising=False)

    def _run(tests: str, *, conftest: str = "", ini: str = "") -> pytest.RunResult:
        pytester.makeini(f"[pytest]\nqgis_bin = qgis\n{ini}\n")
        pytester.makeconftest(_CONFTEST + conftest)
        pytester.makepyfile("import pytest\n" + tests)
        return pytester.runpytest("-p", "no:cacheprovider", "-rA")

    return _run


def test_a_failed_fresh_qgis_setup_does_not_break_the_next_tests(run: Any) -> None:
    result = run(
        """
def test_before(qgis): qgis.ping()

@pytest.mark.fresh_qgis
def test_fresh(qgis): qgis.ping()

def test_after(qgis, qgis_client, request):
    from pytest_qgis_puppeteer._plugin.state import CONFIG_ATTR_ACTIVE_FRESH_WORKERS
    assert qgis_client.default == "lost-test-1"  # session の QGIS
    assert qgis_client.states["lost-test-2"] == "crashed"  # 止めてある
    assert getattr(request.config, CONFIG_ATTR_ACTIVE_FRESH_WORKERS) == {}
    qgis.ping()
""",
        conftest="""
def pytest_qgis_ready(config, client, instance_id, kind):
    if kind == "fresh":
        raise RuntimeError("login did not finish")
""",
    )
    result.assert_outcomes(passed=2, errors=1)


class TestUncaughtExceptionCheck:
    def test_a_check_that_could_not_run_is_reported(self, run: Any) -> None:
        result = run(
            """
def test_x(qgis): qgis.broken = ConnectionError("hub gone")
"""
        )
        result.assert_outcomes(passed=1)
        result.stdout.fnmatch_lines(
            ["*Worker uncaught exceptions*", "*check could not run: ConnectionError: hub gone"]
        )

    def test_every_qgis_is_checked_when_the_target_is_ambiguous(self, run: Any) -> None:
        result = run(
            """
def test_ok(qgis, second):
    pass

def test_session(qgis, second, qgis_process):
    qgis.raise_in_slot(qgis_process.worker.instance_id, "in the session QGIS")

def test_second(qgis, second):
    qgis.raise_in_slot(second.instance_id, "in the other QGIS")

def test_not_carried_over(qgis, second):
    pass
""",
            conftest="""
@pytest.fixture(scope="module")
def second(qgis_client):
    with fake_spawn(automation_client=qgis_client) as worker:
        yield worker
""",
        )
        result.assert_outcomes(passed=2, failed=2)
        result.stdout.fnmatch_lines(
            ["*QGIS lost-test-1*", "in the session QGIS", "*QGIS lost-test-2*", "in the other QGIS"]
        )
        result.stdout.no_fnmatch_line("*could not run*")

    def test_a_crashed_qgis_fails_the_test_that_used_it(self, run: Any) -> None:
        result = run(
            """
def test_crash(qgis, qgis_hub_ready): qgis.states[qgis_hub_ready] = "crashed"

def test_next(qgis_client): pass
"""
        )
        # 前のテストで落ちた QGIS のことで、次のテストは落とさない
        result.assert_outcomes(passed=1, failed=1)
        result.stdout.fnmatch_lines(["*QGIS was lost during the test (lost-test-1)*"])
        result.stdout.fnmatch_lines(["FAILED *::test_crash*"])

    def test_a_crash_is_seen_even_if_another_qgis_answers(self, run: Any) -> None:
        result = run(
            """
def test_crash(qgis, qgis_hub_ready):
    qgis.states["other"] = "active"
    qgis.states[qgis_hub_ready] = "crashed"
"""
        )
        result.assert_outcomes(failed=1)

    def test_a_crashed_fresh_qgis_fails_the_test(self, run: Any) -> None:
        result = run(
            """
@pytest.mark.fresh_qgis
def test_crash(qgis): qgis.states[qgis.default] = "crashed"

def test_next(qgis): qgis.ping()
"""
        )
        result.assert_outcomes(passed=1, failed=1)

    @pytest.mark.parametrize(
        "body",
        [
            "qgis_process.restart()",
            "qgis_process.stop()",
            # spawn した QGIS を宛先にしたまま終わる
            "with fake_spawn(automation_client=qgis) as w: qgis.use_instance(w.instance_id)",
            # QGIS が自分で閉じる（メニューから終了する、など）
            'qgis.states[qgis_hub_ready] = "closed"',
        ],
        ids=["restart", "stop", "spawn-ended", "closed"],
    )
    def test_closing_qgis_on_purpose_does_not_fail_the_test(self, run: Any, body: str) -> None:
        result = run(
            f"""
from conftest import fake_spawn

def test_close(qgis, qgis_process, qgis_hub_ready):
    {body}
"""
        )
        result.assert_outcomes(passed=1)

    def test_no_qgis_at_all_says_nothing(self, run: Any) -> None:
        """QGIS を使わない（中で起こして終えた）テストでは、何も照会しないし警告もしない。"""
        result = run(
            """
from conftest import fake_spawn

def test_inline(qgis_client):
    with fake_spawn(automation_client=qgis_client):
        pass
"""
        )
        result.assert_outcomes(passed=1)
        result.stdout.no_fnmatch_line("*could not run*")


class TestRestartAfterASetupFailure:
    INI = "qgis_auto_fresh_after_failure = session"

    def test_a_fixture_that_failed_after_qgis_was_ready_counts(self, run: Any) -> None:
        result = run(
            """
@pytest.fixture
def opened(qgis): raise RuntimeError("left a dialog open")

def test_1(opened): pass

def test_2(qgis, qgis_process): assert qgis_process.start_count == 2
""",
            ini=self.INI,
        )
        result.assert_outcomes(passed=1, errors=1)

    def test_a_skip_or_an_unrelated_failure_does_not_count(self, run: Any) -> None:
        result = run(
            """
@pytest.fixture
def skipped(qgis): pytest.skip("not here")

@pytest.fixture
def broken(): raise RuntimeError("no QGIS involved")

def test_0(qgis): pass

def test_1(skipped): pass

def test_2(broken, qgis): pass

def test_3(qgis, qgis_process): assert qgis_process.start_count == 1
""",
            ini=self.INI,
        )
        result.assert_outcomes(passed=2, errors=1, skipped=1)

    def test_a_qgis_that_did_not_start_does_not_count(self, run: Any) -> None:
        result = run(
            """
def test_1(qgis): pass

def test_2(request):
    from pytest_qgis_puppeteer._plugin.state import CONFIG_ATTR_RESTART_SESSION_QGIS
    assert not getattr(request.config, CONFIG_ATTR_RESTART_SESSION_QGIS, False)
""",
            conftest="""
@pytest.fixture(scope="session")
def qgis_process(qgis_client):
    raise TimeoutError("did not register")
""",
            ini=self.INI,
        )
        result.assert_outcomes(passed=1, errors=1)


def test_a_later_subtest_does_not_fail_for_an_earlier_exception(run: Any) -> None:
    pytest.importorskip("pytest", minversion="9.0")
    result = run(
        """
def test_steps(qgis, qgis_hub_ready, subtests):
    with subtests.test("bad"):
        qgis.raise_in_slot(qgis_hub_ready, "boom in slot")
    for name in ("good", "also good"):
        with subtests.test(name):
            pass
"""
    )
    summary = result.stdout.str().split("short test summary info")[1]
    assert summary.count("SUBFAILED") == 1, summary
    assert "SUBFAILED[bad]" in summary


def test_the_same_exception_again_fails_the_next_subtest_too(run: Any) -> None:
    pytest.importorskip("pytest", minversion="9.0")
    result = run(
        """
def test_steps(qgis, qgis_hub_ready, subtests):
    for name in ("one", "two"):
        with subtests.test(name):
            qgis.raise_in_slot(qgis_hub_ready, "boom in slot")
"""
    )
    summary = result.stdout.str().split("short test summary info")[1]
    assert summary.count("SUBFAILED") == 2, summary


def test_an_exception_before_the_body_is_a_warning(run: Any) -> None:
    """起動や fixture の間の例外は、落とすテストが決まらないので、警告で知らせる。"""
    result = run(
        """
@pytest.fixture
def broken(qgis, qgis_hub_ready):
    qgis.raise_in_slot(qgis_hub_ready, "boom in setup")

def test_body(qgis, broken): pass

def test_next(qgis): pass
"""
    )
    result.assert_outcomes(passed=2, warnings=1)
    result.stdout.fnmatch_lines(["*QgisExceptionOutsideTestWarning*", "*boom in setup*"])


def test_that_warning_can_be_made_a_failure(run: Any) -> None:
    result = run(
        """
@pytest.fixture
def broken(qgis, qgis_hub_ready):
    qgis.raise_in_slot(qgis_hub_ready, "boom in setup")

def test_body(qgis, broken): pass

def test_next(qgis): pass
""",
        ini="filterwarnings = error::pytest_qgis_puppeteer.plugin.QgisExceptionOutsideTestWarning",
    )
    result.assert_outcomes(passed=1, failed=1)
