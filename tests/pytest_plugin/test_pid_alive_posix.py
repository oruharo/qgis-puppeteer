"""posix で、終わった子プロセスを「まだ生きている」と数えない。

posix では、終わった子も親が回収するまで pid が残り、``os.kill(pid, 0)`` が成功する。
QGIS を直接起こすとこれに当たり、生きていると数えると、閉じるたびに待ちの上限まで
待って、閉じなかったと警告してしまう。Linux の無い所でも流せるように ``os`` を差し替える。
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from pytest_qgis_puppeteer import spawn


class _ExitedChild:
    """終わったがまだ回収していない子。``poll()`` で回収され、終了コードが残る。"""

    def __init__(self, pid: int = 4321, returncode: int | None = 7) -> None:
        self.pid = pid
        self.exited_with = returncode
        self.returncode: int | None = None
        self.polled = 0

    def poll(self) -> int | None:
        self.polled += 1
        self.returncode = self.exited_with
        return self.returncode


@pytest.fixture
def signals(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """posix のふりをする。``os.kill`` はいつも成功する（zombie と同じ）。"""
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(spawn.sys, "platform", "linux")
    monkeypatch.setattr(spawn.os, "kill", lambda pid, sig: sent.append((pid, sig)))
    return sent


def _started(proc: _ExitedChild) -> _ExitedChild:
    spawn._started_procs[proc.pid] = proc  # type: ignore[assignment]
    return proc


def test_an_exited_child_is_dead_and_keeps_its_exit_code(signals: list[tuple[int, int]]) -> None:
    proc = _started(_ExitedChild())
    assert spawn._pid_alive(proc.pid) is False
    assert proc.returncode == 7  # 回収したのは Popen なので、終了コードを失わない
    assert signals == []


def test_a_running_child_is_alive(signals: list[tuple[int, int]]) -> None:
    proc = _started(_ExitedChild(returncode=None))
    assert spawn._pid_alive(proc.pid) is True


def test_other_processes_are_asked_with_a_signal(
    signals: list[tuple[int, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ランチャーが起こした QGIS など、自分の子でないものは、signal 0 で確かめる。"""
    assert spawn._pid_alive(987654) is True
    assert signals == [(987654, 0)]

    def _no_such_process(pid: int, sig: int) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(spawn.os, "kill", _no_such_process)
    assert spawn._pid_alive(987654) is False


def test_closing_a_directly_started_qgis_neither_waits_nor_warns(
    signals: list[tuple[int, int]], caplog: pytest.LogCaptureFixture
) -> None:
    proc = _started(_ExitedChild(returncode=None))

    class _Client:
        def execute_python(self, code: str, **_: Any) -> None:
            proc.exited_with = 0  # 頼まれたとおり閉じた

    with caplog.at_level(logging.WARNING):
        spawn.stop_registered_worker(
            _Client(),  # type: ignore[arg-type]
            instance_id="w-posix-1",
            pid=proc.pid,
            graceful_timeout_s=0.5,
        )
    assert signals == []  # 強制終了していない
    assert caplog.text == ""


def test_spawn_qgis_remembers_the_process_it_started(
    signals: list[tuple[int, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("QPUPPETEER_E2E_USE_RUNNING_QGIS", raising=False)
    proc: Any = _ExitedChild(pid=5432, returncode=None)
    proc.stdout = proc.stderr = None
    monkeypatch.setattr(spawn.subprocess, "Popen", lambda *a, **k: proc)

    class _Client:
        hub_file = "hub.json"

        def wait_for_ready(self, *_args: Any, **_kwargs: Any) -> str:
            return "w-posix-2"

        def list_instances(self) -> list[Any]:
            return []

    with spawn.spawn_qgis(automation_client=_Client(), qgis_bin="qgis"):  # type: ignore[arg-type]
        assert spawn._pid_alive(5432) is True
        proc.exited_with = 3
        assert spawn._pid_alive(5432) is False
    assert proc.returncode == 3
    assert signals == []
