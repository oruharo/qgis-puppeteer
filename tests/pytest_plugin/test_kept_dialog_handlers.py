"""外せなかった自動応答（dialog handler）が、あとのテストの確認に答えない。

本物の ``E2EAutomationClient`` を使い、QGIS とのやり取りだけを代役にする。代役の QGIS は
handler の一覧を持ち、``hung`` の間は何にも応答しない（期限を過ぎた依頼は実行もしない）。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from pytest_qgis_puppeteer import spawn
from pytest_qgis_puppeteer.automation_client import E2EAutomationClient
from qgis_puppeteer.client import AutomationClient, RequestError
from qgis_puppeteer.protocol import Error, ErrorCode

pytest_plugins = ["pytester"]


class _Inner(AutomationClient):
    """handler の一覧を持つ QGIS。``error`` があれば、何を頼んでもそれになる。"""

    def __init__(self) -> None:
        super().__init__(hub_file="x")
        self._ws: Any = object()
        self.sent: list[tuple[str, int | None]] = []
        self.handlers: set[str] = set()
        self.error: ErrorCode | None = None

    async def call(self, command: str, params: Any = None, **options: Any) -> Any:
        self.sent.append((command, options.get("timeout_ms")))
        if self.error is not None:
            raise RequestError(Error(code=self.error, message="failed"))
        if command == "qgis_register_dialog_handler":
            self.handlers.add(params["name"])
        elif command == "qgis_unregister_dialog_handler":
            found = params["name"] in self.handlers
            self.handlers.discard(params["name"])
            return {"success": found}
        return {"success": True}


@pytest.fixture
def client() -> Any:
    client = E2EAutomationClient(hub_file="x")
    client._client = _Inner()
    client._loop = asyncio.new_event_loop()
    client.use_instance("w-1")
    yield client
    client._loop.close()


_PREDICATE = {"title": "Delete?"}


class TestRecords:
    def test_what_could_not_be_removed_is_kept(self, client: Any) -> None:
        inner = client._client
        for name in ("a", "b"):
            client.register_dialog_handler(_PREDICATE, button="Ok", name=name)
        inner.error = ErrorCode.INSTANCE_TIMEOUT
        inner.sent.clear()
        assert client._release_dialog_handlers() == []
        assert len(inner.sent) == 1  # 応答しない QGIS に、handler の数だけは待たない
        inner.error = None
        assert client._release_dialog_handlers(kept_only=True) == []  # 使われなかったとは言わない
        assert inner.handlers == set()
        assert client._kept_dialog_handlers() == set()

    def test_the_end_of_a_with_block_keeps_it_too(self, client: Any) -> None:
        inner = client._client
        with pytest.raises(RequestError), client.dialog_handler(_PREDICATE, button="Ok"):
            inner.error = ErrorCode.INSTANCE_TIMEOUT
        inner.error = None
        client._release_dialog_handlers()
        assert inner.handlers == set()

    def test_a_qgis_that_is_gone_is_forgotten(self, client: Any) -> None:
        client.register_dialog_handler(_PREDICATE, button="Ok")
        client._client.error = ErrorCode.INSTANCE_NOT_FOUND
        client._release_dialog_handlers()
        assert client._dialog_handlers == {}

    def test_a_dropped_connection_may_come_back(self, client: Any) -> None:
        client.register_dialog_handler(_PREDICATE, button="Ok")
        client._client.error = ErrorCode.INSTANCE_DISCONNECTED
        client._release_dialog_handlers()
        assert client._kept_dialog_handlers() == {"w-1"}

    def test_registering_the_same_name_again_is_not_undone(self, client: Any) -> None:
        inner = client._client
        client.register_dialog_handler(_PREDICATE, button="Ok", name="a")
        inner.error = ErrorCode.INSTANCE_TIMEOUT
        client._release_dialog_handlers()
        inner.error = None
        client.register_dialog_handler(_PREDICATE, button="Ok", name="a")
        client._release_dialog_handlers(kept_only=True)
        assert inner.handlers == {"a"}
        assert len(client._release_dialog_handlers()) == 1


_CONFTEST = """
import asyncio
import contextlib
import json
import pathlib
import types

import pytest
import pytest_qgis_puppeteer.spawn as spawn
from pytest_qgis_puppeteer.automation_client import E2EAutomationClient
from pytest_qgis_puppeteer._plugin.state import SessionQgis
from qgis_puppeteer.client import AutomationClient, RequestError
from qgis_puppeteer.protocol import Error, ErrorCode

SENT = []


class Qgis:
    hung = False

    def __init__(self):
        self.handlers = set()


WORKERS = {}


class Inner(AutomationClient):
    def __init__(self):
        super().__init__(hub_file="x")
        self._ws = object()

    async def list_instances(self):
        return [
            types.SimpleNamespace(instance_id=n, label=n, pid=1, project=None, state="active")
            for n in WORKERS
        ]

    async def call(self, command, params=None, *, instance=None, timeout_ms=None, **_):
        name = instance or next(iter(WORKERS))
        SENT.append([command, name, timeout_ms])
        qgis = WORKERS[name]
        if qgis.hung:
            raise RequestError(Error(code=ErrorCode.INSTANCE_TIMEOUT, message="no reply"))
        if command == "qgis_register_dialog_handler":
            qgis.handlers.add(params["name"])
        elif command == "qgis_unregister_dialog_handler":
            found = params["name"] in qgis.handlers
            qgis.handlers.discard(params["name"])
            return {"success": found}
        return {"success": True}


@contextlib.contextmanager
def start():
    name = f"kept-test-{start.count}"
    start.count += 1
    WORKERS[name] = Qgis()
    try:
        yield types.SimpleNamespace(instance_id=name, label=name, pid=1)
    finally:
        spawn._mark_stopped(name)
        del WORKERS[name]


start.count = 1


@pytest.fixture(scope="session")
def automation_client(action_recorder):
    client = E2EAutomationClient(hub_file="x")
    client._client = Inner()
    client._loop = asyncio.new_event_loop()
    client.set_recorder(action_recorder)
    yield client
    client._loop.close()


@pytest.fixture(scope="session")
def qgis_process(automation_client):
    session = SessionQgis(start)
    session.start()
    yield session
    session.stop()


@pytest.fixture(scope="session")
def hub_ready(qgis_process):
    return qgis_process.worker.instance_id


@pytest.fixture
def worker(qgis_process):
    return WORKERS[qgis_process.worker.instance_id]


def pytest_sessionfinish():
    pathlib.Path("sent.json").write_text(json.dumps(SENT))
"""

_TIMES_OUT = """
import conftest

def test_times_out(qgis, worker):
    qgis.register_dialog_handler({"title": "Delete?"}, button="Ok")
    conftest.FIRST = worker
    worker.hung = True
    qgis.call("the_test")
"""


class TestNextTest:
    @pytest.fixture(autouse=True)
    def _not_dev(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("QPUPPETEER_E2E_USE_RUNNING_QGIS", raising=False)
        monkeypatch.setattr(spawn, "_stopped_instances", set())

    def _run(self, pytester: pytest.Pytester, tests: str) -> Any:
        pytester.makeini("[pytest]\nqgis_diag_capture_screenshots = false\n")
        pytester.makeconftest(_CONFTEST)
        pytester.makepyfile(_TIMES_OUT + tests)
        return pytester.runpytest("-p", "no:cacheprovider")

    def _sent(self, pytester: pytest.Pytester) -> list[list[Any]]:
        sent = json.loads((pytester.path / "sent.json").read_text(encoding="utf-8"))
        return sent[next(i for i, call in enumerate(sent) if call[0] == "the_test") + 1 :]

    def test_it_is_removed_when_qgis_answers_again(self, pytester: pytest.Pytester) -> None:
        result = self._run(
            pytester,
            """
import pytest

@pytest.fixture(autouse=True)
def recover():
    yield
    conftest.FIRST.hung = False

def test_next(qgis, worker, qgis_process):
    assert worker.handlers == set()
    assert qgis_process.start_count == 1
""",
        )
        # 1 本目の autouse の後片付けは qgis より後。次のテストの始めには応答する
        result.assert_outcomes(passed=1, failed=1)

    def test_it_is_tried_once_briefly_after_the_timeout(self, pytester: pytest.Pytester) -> None:
        self._run(pytester, "")
        sent = [call for call in self._sent(pytester) if call[0].startswith("qgis_")]
        assert [call[0] for call in sent] == ["qgis_unregister_dialog_handler"]
        assert sent[0][2] <= 5000

    def test_a_qgis_that_never_answers_is_restarted(self, pytester: pytest.Pytester) -> None:
        result = self._run(
            pytester,
            """
def test_next(qgis, worker, qgis_process):
    assert qgis_process.start_count == 2
    assert qgis.get_default_instance() == "kept-test-2"

def test_after(qgis, qgis_process):
    assert qgis_process.start_count == 2
""",
        )
        result.assert_outcomes(passed=2, failed=1)

    def test_a_test_without_the_qgis_fixture(self, pytester: pytest.Pytester) -> None:
        """その次に ``qgis`` を使うテストで起こし直す。"""
        result = self._run(
            pytester,
            """
def test_client_only(automation_client): pass

def test_next(qgis, qgis_process):
    assert qgis_process.start_count == 2
""",
        )
        result.assert_outcomes(passed=2, failed=1)
