"""スレッドと ``__del__`` の例外も記録する。hook は元に戻せて、二重に入らない。"""

from __future__ import annotations

import gc
import sys
import threading
import types
from collections.abc import Iterator
from typing import Any

import pytest
from qgis_puppeteer.qgis_tools import exception_recorder as er
from qgis_puppeteer.qgis_tools import message_recorder as mr

HOOKS = [(sys, "excepthook"), (threading, "excepthook"), (sys, "unraisablehook")]


@pytest.fixture(autouse=True)
def seen() -> Iterator[list[str]]:
    """先に入っていた hook の代わり。呼ばれた名前を溜める。"""
    saved = [getattr(owner, name) for owner, name in HOOKS]
    calls: list[str] = []

    def previous(label: str) -> Any:
        return lambda *args: calls.append(label)

    labels = ["sys", "thread", "unraisable"]
    for (owner, name), label in zip(HOOKS, labels):  # noqa: B905 - Python 3.9 に strict は無い
        setattr(owner, name, previous(label))
    er.clear()
    yield calls
    er.uninstall_excepthook()
    for (owner, name), hook in zip(HOOKS, saved):  # noqa: B905
        setattr(owner, name, hook)
    er.clear()


def _run_in_thread(exc: BaseException, name: str = "worker-1") -> None:
    def target() -> None:
        raise exc

    thread = threading.Thread(target=target, name=name)
    thread.start()
    thread.join()


class _Broken:
    def __init__(self, message: str) -> None:
        self.message = message

    def __del__(self) -> None:
        raise ValueError(self.message)


def _drop(message: str) -> None:
    _Broken(message)
    gc.collect()


def test_a_thread_exception_is_recorded(seen: list[str]) -> None:
    er.install_excepthook()
    _run_in_thread(ValueError("boom"))
    (item,) = er.get_recent()
    assert (item["type"], item["message"], item["thread"]) == ("ValueError", "boom", "worker-1")
    assert "in target" in item["traceback"]
    assert seen == ["thread"]


def test_an_exception_in_del_is_recorded(seen: list[str]) -> None:
    er.install_excepthook()
    _drop("late")
    (item,) = er.get_recent()
    assert (item["type"], item["message"]) == ("ValueError", "late")
    assert "_Broken.__del__" in item["traceback"].splitlines()[0]
    assert seen == ["unraisable"]


def test_ending_a_thread_with_system_exit_is_not_an_error(seen: list[str]) -> None:
    er.install_excepthook()
    _run_in_thread(SystemExit(0))
    assert er.get_recent() == []
    assert seen == ["thread"]


def test_uninstall_puts_the_hooks_back() -> None:
    before = [getattr(owner, name) for owner, name in HOOKS]
    assert er.uninstall_excepthook() is False
    er.install_excepthook()
    assert er.install_excepthook() is False
    assert er.uninstall_excepthook() is True
    assert [getattr(owner, name) for owner, name in HOOKS] == before
    assert er.is_installed() is False
    _run_in_thread(ValueError("after"))
    assert er.get_recent() == []


def test_a_hook_put_on_top_of_ours_survives_uninstall_and_reinstall(seen: list[str]) -> None:
    er.install_excepthook()
    ours = threading.excepthook

    def on_top(args: Any) -> None:
        seen.append("on_top")
        ours(args)

    threading.excepthook = on_top
    er.uninstall_excepthook()
    assert threading.excepthook is on_top
    _run_in_thread(ValueError("between"))
    assert er.get_recent() == []
    assert seen == ["on_top", "thread"]

    seen.clear()
    er.install_excepthook()
    _run_in_thread(ValueError("again"))
    assert [r["message"] for r in er.get_recent()] == ["again"]  # 1 件だけ。回り続けない
    assert seen == ["on_top", "thread"]


def test_a_failing_previous_hook_does_not_stop_the_record() -> None:
    def broken(args: Any) -> None:
        raise RuntimeError("previous")

    threading.excepthook = broken
    er.install_excepthook()
    _run_in_thread(ValueError("boom"))
    assert len(er.get_recent()) == 1


def test_an_object_that_cannot_be_shown_is_still_recorded() -> None:
    class Hidden:
        def __repr__(self) -> str:
            raise RuntimeError

    er.install_excepthook()
    sys.unraisablehook(
        types.SimpleNamespace(  # type: ignore[arg-type]
            exc_type=ValueError,
            exc_value=ValueError("x"),
            exc_traceback=None,
            err_msg=None,
            object=Hidden(),
        )
    )
    assert er.get_recent()[0]["type"] == "ValueError"


def test_records_from_many_threads_do_not_get_lost() -> None:
    er.install_excepthook()
    threads = [
        threading.Thread(target=_run_in_thread, args=(ValueError(str(i)), f"t{i}"))
        for i in range(50)
    ]
    for thread in threads:
        thread.start()
        er.get_recent()
    for thread in threads:
        thread.join()
    assert sorted(int(r["message"]) for r in er.get_recent()) == list(range(50))


@pytest.mark.parametrize("module", [er, mr])
def test_recording_while_holding_the_lock_does_not_hang(module: Any) -> None:
    """ロックを持つ間に GC が走ると、``__del__`` が同じスレッドで記録する。"""
    done = threading.Event()

    def run() -> None:
        with module._LOCK:
            if module is er:
                er.record("E", "m")
            else:
                mr.record("m", "tag", 0)
        done.set()

    threading.Thread(target=run, daemon=True).start()
    assert done.wait(5)


def test_secrets_are_not_kept_in_a_record() -> None:
    er.install_excepthook()
    _run_in_thread(ValueError("cannot connect: host=db password=S3cret"))
    _drop("https://me:S3cret@example.com")
    er.record("queued", "url https://e.com/?key=S3cret", "ValueError: token=S3cret")
    assert len(er.get_recent()) == 3
    assert "S3cret" not in str(er.get_recent())
    assert "host=db password=***" in er.get_recent()[0]["message"]


def test_secrets_are_not_kept_in_a_logged_message() -> None:
    mr._reset_for_tests()
    try:
        mr.record("Map request failed [url: https://e.com/1.png?key=S3cret]", "WMS", 1)
        (item,) = mr.get_recent(min_level="warning")
        assert item["message"] == "Map request failed [url: https://e.com/1.png?key=***]"
    finally:
        mr._reset_for_tests()
