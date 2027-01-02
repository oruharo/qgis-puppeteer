"""起動を待つ間に止められても、QGIS と Hub を残さない。

Ctrl+C（``KeyboardInterrupt``）や Hub の切断は時間切れではないので、時間切れの
後片付けだけでは、起こしたばかりのプロセスが残る。QGIS の代わりに、眠るだけの Python を
本当に起こして確かめる（残っても、各テストの終わりに必ず止める）。
"""

from __future__ import annotations

import contextlib
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pytest_qgis_puppeteer import plugin, spawn
from pytest_qgis_puppeteer._plugin import fixtures_hub
from pytest_qgis_puppeteer._plugin.state import SessionQgis
from pytest_qgis_puppeteer._settings import ENV_DEV_MODE
from qgis_puppeteer.client import NotConnectedError

_SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


@pytest.fixture
def procs(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[subprocess.Popen[bytes]]]:
    """テストの間に起きたプロセス。終わりに、残っていれば止める。"""
    started: list[subprocess.Popen[bytes]] = []
    real = subprocess.Popen

    class _Popen(real):  # type: ignore[misc, valid-type]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            started.append(self)

    monkeypatch.delenv(ENV_DEV_MODE, raising=False)
    monkeypatch.setattr(subprocess, "Popen", _Popen)
    yield started
    for proc in started:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


class _DeadHubClient:
    """起動を待つと ``error`` を出し、ほかは全部「Hub に届かない」になる client。"""

    hub_file = "hub.json"

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.asked: list[str] = []

    def wait_for_ready(self, *_args: Any, **_kwargs: Any) -> str:
        raise self.error

    def abandon_launch(self, _token: str) -> None:
        self.asked.append("abandon")
        raise NotConnectedError("the Hub is gone")

    def list_instances(self) -> list[Any]:
        self.asked.append("list")
        raise NotConnectedError("the Hub is gone")

    def list_rejected(self) -> list[Any]:
        raise NotConnectedError("the Hub is gone")


def _spawn(client: Any) -> Any:
    return spawn.spawn_qgis(
        automation_client=client, command=_SLEEP, graceful_shutdown_timeout_s=0.2
    )


class TestSpawnQgis:
    @pytest.mark.parametrize(
        "error", [KeyboardInterrupt(), NotConnectedError("hub died"), SystemExit(1)], ids=repr
    )
    def test_any_exception_while_waiting_stops_qgis(
        self, procs: list[subprocess.Popen[bytes]], error: BaseException
    ) -> None:
        client = _DeadHubClient(error)
        with pytest.raises(type(error)) as caught, _spawn(client):
            pass
        assert caught.value is error
        assert procs[0].poll() is not None
        assert client.asked == ["abandon", "list"]  # Hub には先に「もう待たない」と言う

    def test_interrupt_right_after_the_registration_stops_qgis(
        self, procs: list[subprocess.Popen[bytes]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = _DeadHubClient(KeyboardInterrupt())
        client.wait_for_ready = lambda *a, **k: "w-1"  # type: ignore[method-assign]

        def _interrupt(*_args: Any) -> int:
            raise KeyboardInterrupt

        monkeypatch.setattr(spawn, "_registered_info", _interrupt)
        with pytest.raises(KeyboardInterrupt), _spawn(client):
            pass
        assert procs[0].poll() is not None

    def test_a_second_interrupt_during_the_cleanup_kills_at_once(
        self, procs: list[subprocess.Popen[bytes]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """片付けが穏やかな終了を待つ間の Ctrl+C。待たずに強制終了して抜ける。"""

        def _interrupt(*_args: Any, **_kwargs: Any) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(spawn, "_terminate_worker", _interrupt)
        with pytest.raises(KeyboardInterrupt), _spawn(_DeadHubClient(KeyboardInterrupt())):
            pass
        assert procs[0].poll() is not None


class TestSessionQgis:
    def test_interrupt_right_after_qgis_came_up_closes_it(self) -> None:
        """起こした直後に止められても閉じ、次の ``start()`` はまた起こせる。"""
        events: list[str] = []

        @contextlib.contextmanager
        def _qgis() -> Iterator[Any]:
            events.append("start")
            yield object()
            events.append("stop")

        class _Interrupted(SessionQgis):
            fail = True

            def __setattr__(self, name: str, value: Any) -> None:
                if name == "start_count" and value == 1 and self.fail:
                    raise KeyboardInterrupt
                super().__setattr__(name, value)

        session = _Interrupted(_qgis)
        with pytest.raises(KeyboardInterrupt):
            session.start()
        assert events == ["start", "stop"]
        assert session.worker is None
        _Interrupted.fail = False
        session.start()
        assert events == ["start", "stop", "start"]


class TestHubProcess:
    @pytest.fixture
    def run(
        self,
        procs: list[subprocess.Popen[bytes]],
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> Any:
        """``qgis_hub_process`` fixture の中身を、眠るだけの「Hub」で動かす。"""
        script = tmp_path / "fake_hub.py"
        script.write_text("import time; time.sleep(60)", encoding="utf-8")
        monkeypatch.setattr(fixtures_hub, "_hub_bootstrap_path", lambda: script)
        monkeypatch.setattr(fixtures_hub, "_resolve_hub_qgis_python", lambda *a: sys.executable)

        def _run() -> None:
            class _Config:
                pass

            fixture = plugin.qgis_hub_process
            function = getattr(fixture, "__wrapped__", None) or fixture._get_wrapped_function()  # type: ignore[attr-defined]
            next(function(_Config(), tmp_path / "hub.json"))

        return _run

    def test_interrupt_while_waiting_stops_the_hub(
        self, run: Any, procs: list[subprocess.Popen[bytes]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _interrupt(*_args: Any, **_kwargs: Any) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(fixtures_hub, "_wait_hub_ready", _interrupt)
        with pytest.raises(KeyboardInterrupt):
            run()
        assert procs[0].poll() is not None

    def test_a_second_interrupt_does_not_leave_the_hub(
        self, run: Any, procs: list[subprocess.Popen[bytes]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real = fixtures_hub._stop_hub
        calls: list[int] = []

        def _interrupt(*_args: Any, **_kwargs: Any) -> None:
            raise KeyboardInterrupt

        def _stop(proc: Any, **kwargs: Any) -> None:
            calls.append(proc.pid)
            if len(calls) == 1:
                raise KeyboardInterrupt
            real(proc, **kwargs)

        monkeypatch.setattr(fixtures_hub, "_wait_hub_ready", _interrupt)
        monkeypatch.setattr(fixtures_hub, "_stop_hub", _stop)
        with pytest.raises(KeyboardInterrupt):
            run()
        assert procs[0].poll() is not None


def test_a_restarted_qgis_with_the_same_label_is_watched_again(
    procs: list[subprocess.Popen[bytes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """起こし直した QGIS が落ちたら気づけるよう、同じ label の「止めた」印は外す。"""
    monkeypatch.setattr(spawn, "_stopped_instances", set())
    monkeypatch.setattr(spawn, "_wait_for_worker_by_token", lambda *_a, **_k: "w-2")
    monkeypatch.setattr(spawn, "_registered_info", lambda *_a, **_k: None)
    monkeypatch.setattr(
        spawn, "_shutdown_worker_best_effort", lambda proc, **_k: (proc.kill(), proc.wait())
    )
    spawn._mark_stopped("w-1", "main")

    with spawn.spawn_qgis(
        automation_client=_DeadHubClient(RuntimeError()),  # type: ignore[arg-type]
        command=_SLEEP,
        label="main",
    ):
        assert not spawn.was_stopped("main")
        assert spawn.was_stopped("w-1")
    assert spawn.was_stopped("main")
