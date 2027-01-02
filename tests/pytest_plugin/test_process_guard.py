"""pytest がどう終わっても、起こした QGIS と Hub を残さない。

QGIS の代わりに、眠るだけの Python を本当に起こして確かめる。各テストの終わりに、
自分で起こした pid だけを止める。
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from pytest_qgis_puppeteer import _process_guard, spawn
from pytest_qgis_puppeteer._plugin import fixtures_hub
from pytest_qgis_puppeteer._process_guard import guard
from pytest_qgis_puppeteer._settings import ENV_DEV_MODE

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Job Object は Windows だけ")

# 起きたら自分の pid を書いて眠る。QGIS の代役
_SLEEPER = textwrap.dedent(
    """
    import os, pathlib, sys, time
    path = pathlib.Path(sys.argv[1])
    path.with_suffix(".tmp").write_text(str(os.getpid()))
    path.with_suffix(".tmp").replace(path)
    time.sleep(120)
    """
)


def _wait_for(check: Callable[[], Any], timeout_s: float = 15.0) -> Any:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    return check()


def _gone(pid: int) -> bool:
    return not spawn._pid_alive(pid)


class _Sleepers:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.script = folder / "sleeper.py"
        self.script.write_text(_SLEEPER, encoding="utf-8")
        self.pids: list[int] = []

    def command(self, name: str) -> list[str]:
        return [sys.executable, str(self.script), str(self.folder / name)]

    def pid(self, name: str) -> int:
        """眠っている代役の pid（venv の python.exe は、本体を子として起こす）。"""
        text = _wait_for(lambda: (self.folder / name).exists() and (self.folder / name).read_text())
        assert text, f"{name} did not start"
        self.pids.append(int(text))
        return int(text)


@pytest.fixture
def sleepers(tmp_path: Path) -> Iterator[_Sleepers]:
    found = _Sleepers(tmp_path)
    yield found
    for pid in found.pids:
        if spawn._pid_alive(pid):
            spawn._force_kill_pid(pid)


_HOST = """
import os, subprocess, sys, time
from pytest_qgis_puppeteer._process_guard import guard

proc = subprocess.Popen({command!r}, start_new_session=sys.platform != "win32")
g = guard(proc)
print(g.survives_a_kill, flush=True)
while not os.path.exists({ready!r}):
    time.sleep(0.05)
{end}
"""


def _run_host(command: list[str], ready: Path, end: str, **options: Any) -> subprocess.Popen[str]:
    code = _HOST.format(command=command, ready=str(ready), end=end)
    return subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, **options
    )


class TestPytestIsKilled:
    @windows_only
    @pytest.mark.parametrize("end", ["os._exit(1)", "os.kill(os.getpid(), 9)"])
    def test_what_it_started_goes_with_it(self, sleepers: _Sleepers, end: str) -> None:
        host = _run_host(sleepers.command("qgis"), sleepers.folder / "qgis", end)
        pid = sleepers.pid("qgis")
        out, _ = host.communicate(timeout=30)
        assert out.strip() == "True"
        assert _wait_for(lambda: _gone(pid))

    @windows_only
    def test_through_a_launcher_bat_that_already_ended(self, sleepers: _Sleepers) -> None:
        """``start`` で QGIS を起こして、すぐ終わるランチャー。"""
        bat = sleepers.folder / "launcher.bat"
        line = subprocess.list2cmdline(sleepers.command("qgis"))
        bat.write_text(f'@start "" /b {line}\n@exit /b 0\n', encoding="ascii")
        host = _run_host([str(bat)], sleepers.folder / "qgis", "proc.wait(); os._exit(1)")
        pid = sleepers.pid("qgis")
        out, _ = host.communicate(timeout=30)
        assert out.strip() == "True"
        assert _wait_for(lambda: _gone(pid))

    @windows_only
    def test_when_pytest_itself_is_in_a_job(self, sleepers: _Sleepers) -> None:
        """CI や IDE は、pytest 自体を Job に入れていることがある。"""
        host = _run_host(sleepers.command("qgis"), sleepers.folder / "qgis", "time.sleep(60)")
        outer = guard(host)  # type: ignore[arg-type]
        try:
            assert outer.survives_a_kill
            pid = sleepers.pid("qgis")
            assert host.stdout is not None
            assert host.stdout.readline().strip() == "True"
            host.kill()
            host.wait(timeout=10)
            assert _wait_for(lambda: _gone(pid))
        finally:
            outer.kill()
            if host.stdout is not None:
                host.stdout.close()

    def test_an_ordinary_exit_without_cleanup(self, sleepers: _Sleepers) -> None:
        """Job に入れられなくても、Python がふつうに終わるときは止める。"""
        end = "g._job = None if os.name != 'nt' else g._job; sys.exit(0)"
        host = _run_host(sleepers.command("qgis"), sleepers.folder / "qgis", end)
        pid = sleepers.pid("qgis")
        host.communicate(timeout=30)
        assert _wait_for(lambda: _gone(pid))


class TestGuard:
    def test_after_release_nothing_is_stopped(self, sleepers: _Sleepers) -> None:
        proc = subprocess.Popen(sleepers.command("left"), start_new_session=sys.platform != "win32")
        pid = sleepers.pid("left")
        found = guard(proc)
        found.release()
        time.sleep(0.5)
        assert spawn._pid_alive(pid)
        assert found not in _process_guard._active
        spawn._force_kill_pid(pid)
        proc.wait(timeout=10)

    def test_someone_elses_process_is_left_alone(self, sleepers: _Sleepers) -> None:
        other = subprocess.Popen(sleepers.command("other"))
        mine = subprocess.Popen(sleepers.command("mine"), start_new_session=sys.platform != "win32")
        found = guard(mine)
        other_pid, mine_pid = sleepers.pid("other"), sleepers.pid("mine")
        found.kill()
        mine.wait(timeout=10)  # posix では、回収するまで pid が残る
        assert _wait_for(lambda: _gone(mine_pid))
        assert spawn._pid_alive(other_pid)
        spawn._force_kill_pid(other_pid)
        other.wait(timeout=10)

    @windows_only
    def test_when_a_job_cannot_be_used(
        self, sleepers: _Sleepers, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _refuse(_proc: Any) -> int:
            raise OSError("access denied")

        monkeypatch.setattr(_process_guard, "_job_with", _refuse)
        proc = subprocess.Popen(sleepers.command("qgis"))
        found = guard(proc)
        pid = sleepers.pid("qgis")
        assert not found.survives_a_kill
        found.kill()  # 起動のプロセスの木ごと止める
        assert _wait_for(lambda: _gone(pid))
        proc.wait(timeout=10)


class _Client:
    """QGIS は登録されたあと、Hub ごと居なくなる。"""

    hub_file = "hub.json"

    def __init__(self) -> None:
        self.default: str | None = None

    def wait_for_ready(self, *_args: Any, **_kwargs: Any) -> str:
        return "w-1"

    def list_instances(self) -> list[Any]:
        raise ConnectionError("the Hub is gone")

    def get_default_instance(self) -> str | None:
        return self.default

    def use_instance(self, name: str | None) -> None:
        self.default = name


class TestCtrlCWhileClosing:
    @pytest.fixture(autouse=True)
    def _not_dev(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv(ENV_DEV_MODE, raising=False)

    @pytest.mark.parametrize("job", [True, False])
    def test_spawn_qgis_kills_at_once(
        self, sleepers: _Sleepers, monkeypatch: pytest.MonkeyPatch, job: bool
    ) -> None:
        if not job:  # Windows でも、Job に入れられなかったときと同じにする
            monkeypatch.setattr(_process_guard, "_job_with", lambda _proc: None)

        def _interrupt(*_args: Any, **_kwargs: Any) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(spawn, "_terminate_worker", _interrupt)
        pid = 0
        with (  # noqa: PT012 - 1 回目の Ctrl+C は本体の中
            pytest.raises(KeyboardInterrupt),
            spawn.spawn_qgis(
                automation_client=_Client(),  # type: ignore[arg-type]
                command=sleepers.command("qgis"),
            ),
        ):
            pid = sleepers.pid("qgis")
            raise KeyboardInterrupt
        assert _wait_for(lambda: _gone(pid))
        assert not _process_guard._active

    def test_a_registered_qgis_is_killed_at_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        killed: list[int] = []
        monkeypatch.setattr(spawn, "_pid_alive", lambda _pid: True)
        monkeypatch.setattr(spawn, "_force_kill_pid", killed.append)

        class _Interrupted:
            def execute_python(self, *_args: Any, **_kwargs: Any) -> None:
                raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            spawn.stop_registered_worker(
                _Interrupted(),  # type: ignore[arg-type]
                instance_id="w-1",
                pid=4321,
                graceful_timeout_s=5,
            )
        assert killed == [4321]

    def test_the_other_registered_qgis_are_killed_too(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import types

        killed: list[int] = []

        def _interrupt(*_args: Any, **_kwargs: Any) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(spawn, "stop_registered_worker", _interrupt)
        monkeypatch.setattr(spawn, "_force_kill_pid", killed.append)
        client = types.SimpleNamespace(
            list_instances=lambda: [
                types.SimpleNamespace(instance_id=f"w-{pid}", pid=pid) for pid in (1001, 1002)
            ]
        )
        with pytest.raises(KeyboardInterrupt):
            fixtures_hub.shutdown_registered_workers(client)  # type: ignore[arg-type]
        assert killed == [1002]  # 1001 は stop_registered_worker が止める

    def test_the_hub_is_killed_at_once(
        self, sleepers: _Sleepers, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proc = subprocess.Popen(sleepers.command("hub"), start_new_session=sys.platform != "win32")
        pid = sleepers.pid("hub")
        calls: list[Any] = []

        def _stop(_proc: Any, *, hub_port: int | None, hub_pid: int | None = None) -> None:
            calls.append((hub_port, hub_pid))
            if len(calls) == 1:
                raise KeyboardInterrupt

        monkeypatch.setattr(fixtures_hub, "_stop_hub", _stop)
        with pytest.raises(KeyboardInterrupt):
            fixtures_hub._stop_hub_now_if_interrupted(proc, guard(proc), hub_port=1, hub_pid=2)
        assert calls == [(1, 2), (None, None)]
        proc.wait(timeout=10)
        assert _wait_for(lambda: _gone(pid))


def test_spawn_qgis_leaves_no_guard_and_no_target_behind(
    sleepers: _Sleepers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_DEV_MODE, raising=False)
    client = _Client()
    client.default = "before"
    with spawn.spawn_qgis(
        automation_client=client,  # type: ignore[arg-type]
        command=sleepers.command("qgis"),
        graceful_shutdown_timeout_s=0.5,
    ) as worker:
        pid = sleepers.pid("qgis")
        assert len(_process_guard._active) == 1
        client.use_instance(worker.instance_id)
    assert _wait_for(lambda: _gone(pid))
    assert not _process_guard._active
    assert client.default == "before"


def test_the_guard_of_a_parent_does_nothing_in_a_forked_child(
    monkeypatch: pytest.MonkeyPatch, sleepers: _Sleepers
) -> None:
    proc = subprocess.Popen(sleepers.command("qgis"), start_new_session=sys.platform != "win32")
    found = guard(proc)
    pid = sleepers.pid("qgis")
    real = os.getpid()
    monkeypatch.setattr(os, "getpid", lambda: real + 1)
    found.kill()
    monkeypatch.undo()
    time.sleep(0.3)
    assert spawn._pid_alive(pid)
    found.release()
    spawn._force_kill_pid(pid)
    proc.wait(timeout=10)
