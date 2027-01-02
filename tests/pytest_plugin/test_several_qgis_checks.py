"""QGIS が 2 つ以上あるとき・応答しないときの、テストの前後の検査と診断バンドル。

- 未捕捉例外、メッセージ、残った状態、バンドルは、つながっている QGIS を全部見る
- 確かめられなかったことは、通ったテストでも pytest の既定の出力に出る
- 1 度応答しなかった QGIS には、そのテストでは繰り返し聞かない
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from pytest_qgis_puppeteer import _routing
from pytest_qgis_puppeteer._routing import QgisNotAnsweringError, Silent, quick_calls
from pytest_qgis_puppeteer.automation_client import E2EAutomationClient
from qgis_puppeteer.client import AutomationClient, RequestError
from qgis_puppeteer.protocol import Error, ErrorCode

from .test_lost_qgis import run  # noqa: F401 - fixture

pytest_plugins = ["pytester"]

# 代役に、QGIS ごとのメッセージ・残った状態・応答の有無を足す
_SECOND = """
import copy

Client.messages = {}
Client.windows = {}
Client.hung = set()
Client.asked = []


def _get_messages(self, *, min_level=None, instance=None):
    return list(self.messages.get(self._route(instance), []))


def _clear_messages(self, *, instance=None):
    self.messages.pop(self._route(instance), None)


def _call(self, command, params, *, instance=None):
    assert command == "qgis_get_leftover_state"
    windows = self.windows.setdefault(self._route(instance), [])
    return {"success": True, "state": {"dialogs": copy.deepcopy(windows)}}


def _list(self):
    return [
        types.SimpleNamespace(
            instance_id=n, label=n, pid=1, project=None,
            state="unresponsive" if n in self.hung else "active",
        )
        for n, state in self.states.items()
        if state == "active"
    ]


_old_route = Client._route


def _route(self, instance=None):
    name = _old_route(self, instance)
    self.asked.append(name)
    if name in self.hung:
        raise _error("instance_timeout")
    return name


Client.get_recent_messages = _get_messages
Client.clear_recent_messages = _clear_messages
Client.call = _call
Client.list_instances = _list
Client._route = _route


@pytest.fixture(scope="module")
def second(automation_client):
    with fake_spawn(automation_client=automation_client) as worker:
        yield worker
"""

_LOG = '{"seq": 1, "level": "critical", "message": "from the %s", "source": "log"}'
_WINDOW = '{"class": "QDialog", "object_name": "", "title": "left by the %s", "modal": False}'


@pytest.mark.parametrize("where", ["hub_ready", "second.instance_id"])
class TestEveryQgisIsChecked:
    def test_messages(self, run: Any, where: str) -> None:  # noqa: F811
        result = run(
            f"""
def test_ok(qgis, second): pass

def test_logs(qgis, second, hub_ready): qgis.messages[{where}] = [{_LOG % "plugin"}]

def test_not_carried_over(qgis, second): pass
""",
            conftest=_SECOND,
            ini="qgis_fail_on_message_level = critical",
        )
        result.assert_outcomes(passed=2, failed=1)
        name = "lost-test-1" if where == "hub_ready" else "lost-test-2"
        result.stdout.fnmatch_lines([f"*(QGIS {name})*from the plugin"])
        result.stdout.no_fnmatch_line("*could not run*")

    def test_leftovers(self, run: Any, where: str) -> None:  # noqa: F811
        result = run(
            f"""
def test_ok(qgis, second): pass

def test_leaves(qgis, second, hub_ready): qgis.windows[{where}].append({_WINDOW % "test"})

def test_next(qgis, second): pass
""",
            conftest=_SECOND,
            ini="qgis_leftover_fail = dialogs",
        )
        result.assert_outcomes(passed=3, errors=1)
        name = "lost-test-1" if where == "hub_ready" else "lost-test-2"
        result.stdout.fnmatch_lines([f"*left by the test*(QGIS {name})"])

    def test_the_bundle_has_every_qgis(
        self,
        run: Any,  # noqa: F811
        where: str,
        pytester: pytest.Pytester,
    ) -> None:
        run(
            f"""
def test_logs(qgis, second, hub_ready):
    qgis.messages[{where}] = [{_LOG % "plugin"}]
    raise ValueError
""",
            conftest=_SECOND,
        )
        [bundle] = (pytester.path / "outputs" / "diagnostics").glob("test_*")
        folder = bundle if where == "hub_ready" else bundle / "qgis-lost-test-2"
        other = bundle / "qgis-lost-test-2" if where == "hub_ready" else bundle
        assert "from the plugin" in (folder / "qgis_messages.jsonl").read_text(encoding="utf-8")
        assert (other / "qgis_messages.jsonl").read_text(encoding="utf-8") == ""
        assert (other / "snapshot_ui.json").exists()


def test_a_fresh_qgis_test_does_not_answer_for_the_session_qgis(run: Any) -> None:  # noqa: F811
    result = run(
        f"""
def test_first(qgis): pass

@pytest.mark.fresh_qgis
def test_fresh(qgis, hub_ready): qgis.messages[hub_ready] = [{_LOG % "session"}]
""",
        conftest=_SECOND,
        ini="qgis_fail_on_message_level = critical",
    )
    result.assert_outcomes(passed=2)


_BUSY = """
# Hub の印は遅れて外れる: 応答できるのに unresponsive と出る
Client.busy = set()
_listed = Client.list_instances


def _list_busy(self):
    found = _listed(self)
    for info in found:
        if info.instance_id in self.busy:
            info.state = "unresponsive"
    return found


Client.list_instances = _list_busy
"""


class TestLateUnresponsiveMark:
    """長く塞ぐ操作が済んだ直後。QGIS は応答するが、Hub の一覧はまだ unresponsive。"""

    def test_the_only_qgis(self, run: Any) -> None:  # noqa: F811
        result = run(
            """
def test_long(qgis, hub_ready):
    qgis.busy.add(hub_ready)
    qgis.raise_in_slot(hub_ready, "boom in slot")
""",
            conftest=_SECOND + _BUSY,
        )
        result.assert_outcomes(failed=1)
        result.stdout.fnmatch_lines(["*boom in slot*"])

    def test_without_a_target(self, run: Any) -> None:  # noqa: F811
        result = run(
            """
def test_long(automation_client, hub_ready):
    automation_client.busy.add(hub_ready)
    automation_client.raise_in_slot(hub_ready, "boom in slot")
""",
            conftest=_SECOND + _BUSY,
        )
        result.assert_outcomes(failed=1)

    def test_the_target_of_two(self, run: Any) -> None:  # noqa: F811
        result = run(
            """
def test_long(qgis, second, hub_ready):
    qgis.busy.add(hub_ready)
    qgis.raise_in_slot(hub_ready, "boom in slot")
""",
            conftest=_SECOND + _BUSY,
        )
        result.assert_outcomes(failed=1)

    def test_another_one_that_answered_the_test(self, run: Any) -> None:  # noqa: F811
        result = run(
            """
from pytest_qgis_puppeteer._action_recorder import ActionRecorder

def test_long(qgis, second, monkeypatch):
    recorder = ActionRecorder()
    recorder.record(command="x", params={}, result={}, instance=second.instance_id)
    monkeypatch.setattr(type(qgis), "get_recorder", lambda self: recorder)
    qgis.busy.add(second.instance_id)
    qgis.raise_in_slot(second.instance_id, "boom in slot")
""",
            conftest=_SECOND + _BUSY,
        )
        result.assert_outcomes(failed=1)


class TestNotChecked:
    INI = "qgis_fail_on_message_level = critical\nqgis_leftover_fail = dialogs"

    def _run(self, pytester: pytest.Pytester, run: Any, *args: str) -> Any:  # noqa: F811
        """``-rA`` なしの既定の表示で流す。"""
        original = pytester.runpytest
        pytester.runpytest = lambda *_a, **k: original(  # type: ignore[method-assign]
            "-p", "no:cacheprovider", *args, **k
        )
        return run(
            """
def test_first(qgis, second): pass

def test_hangs(qgis, second): qgis.hung.add(second.instance_id)

def test_next(qgis, second): pass
""",
            conftest=_SECOND,
            ini=self.INI,
        )

    def test_it_is_said_in_the_default_output(
        self,
        pytester: pytest.Pytester,
        run: Any,  # noqa: F811
    ) -> None:
        result = self._run(pytester, run)
        assert result.ret == 0
        result.stdout.fnmatch_lines_random(
            [
                "*QgisCheckSkippedWarning: qgis_fail_on_uncaught_exception is on but the check "
                "could not run: QGIS lost-test-2 is not responding",
                "*QgisCheckSkippedWarning: qgis_fail_on_message_level is on but*",
                "*QgisLeftoverWarning: qgis_leftover: could not read*",
            ]
        )

    def test_with_warnings_as_errors_the_test_fails(
        self,
        pytester: pytest.Pytester,
        run: Any,  # noqa: F811
    ) -> None:
        category = "pytest_qgis_puppeteer.plugin.QgisCheckSkippedWarning"
        result = self._run(pytester, run, "-W", f"error::{category}")
        assert "INTERNALERROR" not in result.stdout.str()
        assert result.parseoutcomes()["failed"] == 2


class TestHungQgis:
    """本物の client で、QGIS への問い合わせの数と待つ時間を見る。"""

    class _Inner(AutomationClient):
        def __init__(self) -> None:
            super().__init__(hub_file="x")
            self._ws: Any = object()
            self.sent: list[tuple[str, int | None]] = []
            self.error: Exception | None = RequestError(
                Error(code=ErrorCode.INSTANCE_TIMEOUT, message="no reply")
            )

        async def call(self, command: str, params: Any = None, **options: Any) -> Any:
            self.sent.append((command, options.get("timeout_ms")))
            if self.error is not None:
                raise self.error
            return {"success": True, "exceptions": []}

    @pytest.fixture
    def client(self) -> Any:
        client = E2EAutomationClient(hub_file="x")
        client._client = self._Inner()
        client._loop = asyncio.new_event_loop()
        yield client
        client._loop.close()

    def test_it_is_asked_once_and_not_for_long(self, client: Any) -> None:
        silent = Silent()
        with quick_calls(client, silent):
            with pytest.raises(RequestError):
                client.clear_recent_exceptions()
            with pytest.raises(QgisNotAnsweringError):
                client.screenshot(output_path="x.png")
            with pytest.raises(QgisNotAnsweringError):
                client.get_recent_messages()
        assert client._client.sent == [
            ("qgis_clear_recent_exceptions", int(_routing.FIRST_QUERY_TIMEOUT_S * 1000))
        ]

    def test_another_qgis_is_still_asked(self, client: Any) -> None:
        """長く待つのは 1 つのテストで合わせて 30 秒まで。"""
        with quick_calls(client, Silent()):
            for name in ("a", "b", "a"):
                with pytest.raises((RequestError, QgisNotAnsweringError)):
                    client.get_recent_exceptions(instance=name)
        assert [timeout_ms for _, timeout_ms in client._client.sent] == [30000, 10000]

    def test_the_next_test_does_not_wait_long_again(self, client: Any) -> None:
        silent = Silent()
        silent.add(None)
        for expected in (10000, 30000):  # 1 度応答したら、また長く待てる
            silent = Silent(silent)
            client._client.error = None
            with quick_calls(client, silent):
                client.get_recent_exceptions()
            assert client._client.sent[-1][1] == expected

    def test_a_slow_image_is_not_a_hung_qgis(self, client: Any) -> None:
        """撮影は描き終わりを 10 秒待つ。それより長く待ち、時間切れでも続きを聞く。"""
        silent = Silent()
        silent.waited(30.0)
        with quick_calls(client, silent):
            with pytest.raises(RequestError):
                client.screenshot(output_path="x.png")
            client._client.error = None
            client.get_recent_messages()
        assert client._client.sent == [
            ("qgis_screenshot", 30000),
            ("qgis_get_recent_messages", 10000),
        ]

    def test_something_important_is_sent_anyway(self, client: Any) -> None:
        silent = Silent()
        silent.add(None)
        with quick_calls(client, silent, insist=True), pytest.raises(RequestError):
            client.clear_recent_exceptions()
        assert client._client.sent[0][1] == int(_routing.INSIST_TIMEOUT_S * 1000)

    def test_afterwards_the_client_is_as_before(self, client: Any) -> None:
        with quick_calls(client, Silent()):
            pass
        client._client.error = None
        client.get_recent_exceptions()
        assert client._client.sent == [("qgis_get_recent_exceptions", None)]
        assert "call" not in vars(client)

    def test_an_error_answer_is_an_answer(self, client: Any) -> None:
        client._client.error = RequestError(
            Error(code=ErrorCode.INVALID_COMMAND, message="old plugin")
        )
        with quick_calls(client, Silent()):
            for _ in range(2):
                with pytest.raises(RequestError):
                    client.get_recent_exceptions()
        assert len(client._client.sent) == 2


_REAL_CLIENT = """
import asyncio

import pytest
from pytest_qgis_puppeteer.automation_client import E2EAutomationClient
from qgis_puppeteer.client import AutomationClient, RequestError
from qgis_puppeteer.protocol import Error, ErrorCode

SENT = []
STATE = {"hung": False, "listed": "active"}


class Inner(AutomationClient):
    def __init__(self):
        super().__init__(hub_file="x")
        self._ws = object()

    async def list_instances(self):
        import types

        return [
            types.SimpleNamespace(
                instance_id="w-1", label="w", pid=1, project=None, state=STATE["listed"]
            )
        ]

    async def call(self, command, params=None, **options):
        SENT.append((command, options.get("timeout_ms")))
        if STATE["hung"]:
            raise RequestError(Error(code=ErrorCode.INSTANCE_TIMEOUT, message="no reply"))
        return {"success": True, "state": {"dialogs": []}}


@pytest.fixture(scope="session")
def automation_client(action_recorder):
    client = E2EAutomationClient(hub_file="x")
    client._client = Inner()
    client._loop = asyncio.new_event_loop()
    client.set_recorder(action_recorder)
    yield client
    client._loop.close()


def pytest_sessionfinish():
    import json, pathlib

    pathlib.Path("sent.json").write_text(json.dumps(SENT))
"""


class TestWaitingForAHungQgis:
    def _sent(self, pytester: pytest.Pytester, tests: str) -> list[tuple[str, int | None]]:
        pytester.makeini(
            "[pytest]\nqgis_fail_on_message_level = critical\nqgis_leftover_fail = dialogs\n"
        )
        pytester.makeconftest(_REAL_CLIENT)
        pytester.makepyfile("from conftest import SENT, STATE\n" + tests)
        pytester.runpytest("-p", "no:cacheprovider")
        sent = json.loads((pytester.path / "sent.json").read_text(encoding="utf-8"))
        start = next(i for i, (name, _) in enumerate(sent) if name == "the_test")
        return [tuple(entry) for entry in sent[start:]]

    def test_nothing_more_is_asked_after_the_test_timed_out(
        self, pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("QPUPPETEER_E2E_USE_RUNNING_QGIS", raising=False)
        sent = self._sent(
            pytester,
            """
def test_x(automation_client):
    STATE["hung"] = True
    automation_client.call("the_test")
""",
        )
        assert sent == [("the_test", None)]

    def test_the_next_test_asks_once_briefly(
        self, pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("QPUPPETEER_E2E_USE_RUNNING_QGIS", raising=False)
        sent = self._sent(
            pytester,
            """
def test_x(automation_client):
    STATE["hung"] = True
    automation_client.call("the_test")

def test_next(automation_client): pass
""",
        )
        assert len(sent) == 2
        assert sent[1][1] == int(_routing.QUERY_TIMEOUT_S * 1000)

    def test_a_qgis_that_hangs_right_after_the_test_is_waited_for_once(
        self, pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """テストのあと 10〜30 秒だけ塞がる QGIS の例外を、見落とさない。"""
        monkeypatch.delenv("QPUPPETEER_E2E_USE_RUNNING_QGIS", raising=False)
        sent = self._sent(
            pytester,
            """
def test_x(automation_client):
    automation_client.call("the_test")
    STATE["hung"] = True
""",
        )
        asked = [entry for entry in sent[1:] if entry[0] != "qgis_screenshot"]  # 操作ごとの画像
        assert asked == [("qgis_get_recent_exceptions", 30000)]

    def test_an_unresponsive_mark_does_not_ask_more_often(
        self, pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("QPUPPETEER_E2E_USE_RUNNING_QGIS", raising=False)
        sent = self._sent(
            pytester,
            """
def test_x(automation_client):
    STATE["hung"] = True
    STATE["listed"] = "unresponsive"
    automation_client.call("the_test")

def test_next(automation_client): pass
""",
        )
        assert sent == [("the_test", None), ("qgis_clear_recent_exceptions", 10000)]

    def test_a_qgis_that_answers_again_is_checked(
        self, pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """始めには応答しなくても、本体に応答したなら、終わりの検査はする。"""
        monkeypatch.delenv("QPUPPETEER_E2E_USE_RUNNING_QGIS", raising=False)
        sent = self._sent(
            pytester,
            """
import pytest

def test_x(automation_client):
    STATE["hung"] = True
    with pytest.raises(Exception):
        automation_client.call("the_test")

def test_next(automation_client):
    STATE["hung"] = False
    automation_client.call("answered")
""",
        )
        names = [name for name, _ in sent]
        assert "qgis_get_recent_exceptions" in names[names.index("answered") :]


def test_a_bundle_says_which_qgis_was_not_asked(
    run: Any,  # noqa: F811
    pytester: pytest.Pytester,
) -> None:
    run(
        """
def test_x(qgis, second):
    qgis.hung.add(second.instance_id)
    raise ValueError
""",
        conftest=_SECOND,
    )
    [bundle] = (Path(pytester.path) / "outputs" / "diagnostics").glob("test_*")
    meta = json.loads((bundle / "meta.json").read_text(encoding="utf-8"))
    assert meta["not_collected"] == {"lost-test-2": "QGIS is not responding"}
    assert not (bundle / "qgis-lost-test-2").exists()
