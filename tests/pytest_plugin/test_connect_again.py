"""``E2EAutomationClient.connect()`` が、失敗や切断のあとに本当につなぎ直すか。

相手は別のスレッドで動く偽の Hub。client は本物。
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pytest_qgis_puppeteer.automation_client import E2EAutomationClient
from qgis_puppeteer.client import AutomationClient
from qgis_puppeteer.hub_file import HubFileInfo, write_hub_file

from tests.core import test_client


@contextlib.contextmanager
def _hub(hub_file: Path) -> Iterator[None]:
    """``hub_file`` にアドレスを書く偽の Hub。抜けると接続を切って止まる。"""
    ready, stop = threading.Event(), threading.Event()

    async def serve() -> None:
        async with test_client.fake_hub_server(hub_file=hub_file):
            ready.set()
            while not stop.is_set():
                await asyncio.sleep(0.01)

    thread = threading.Thread(target=lambda: asyncio.run(serve()))
    thread.start()
    try:
        assert ready.wait(10)
        yield
    finally:
        stop.set()
        thread.join(10)


@pytest.fixture
def loops(monkeypatch: pytest.MonkeyPatch) -> list[asyncio.AbstractEventLoop]:
    """このスレッドで作った event loop。"""
    made: list[asyncio.AbstractEventLoop] = []
    original = asyncio.new_event_loop

    def new_event_loop() -> asyncio.AbstractEventLoop:
        loop = original()
        if threading.current_thread() is threading.main_thread():
            made.append(loop)
        return loop

    monkeypatch.setattr(asyncio, "new_event_loop", new_event_loop)
    return made


@pytest.fixture(autouse=True)
def _hub_stops_quickly(monkeypatch: pytest.MonkeyPatch) -> None:
    """client のループは呼び出しの間しか動かず、close に答えない。長く待たずに切る。"""
    quick = functools.partial(test_client.serve, close_timeout=0.1)
    monkeypatch.setattr(test_client, "serve", quick)


@pytest.fixture
def hub_file(tmp_path: Path) -> Path:
    return tmp_path / "hub.json"


def test_connect_after_a_failure_really_connects(
    hub_file: Path, loops: list[asyncio.AbstractEventLoop]
) -> None:
    qgis = E2EAutomationClient(hub_file=hub_file)
    for _ in range(2):  # 2 度目も「つながった」と言わない
        with pytest.raises(OSError, match="No Hub file"):
            qgis.connect()
    with pytest.raises(RuntimeError, match="has not been called"):
        qgis.list_instances()
    assert [loop.is_closed() for loop in loops] == [True, True]
    with _hub(hub_file):
        qgis.connect()
        assert qgis.list_instances() == []
        qgis.close()
    assert all(loop.is_closed() for loop in loops)


def test_a_failure_leaves_no_thread(hub_file: Path) -> None:
    """ホスト名を引くと、event loop がスレッドを作る。"""
    write_hub_file(hub_file, HubFileInfo(addresses=("localhost:1",), token="t"))
    before = set(threading.enumerate())
    with pytest.raises(OSError):
        E2EAutomationClient(hub_file=hub_file).connect()
    deadline = time.monotonic() + 5
    while set(threading.enumerate()) - before and time.monotonic() < deadline:
        time.sleep(0.01)
    assert set(threading.enumerate()) - before == set()


def test_an_interrupted_connect_can_be_tried_again(
    hub_file: Path, loops: list[asyncio.AbstractEventLoop], monkeypatch: pytest.MonkeyPatch
) -> None:
    original = AutomationClient.connect
    left: list[asyncio.Task[Any]] = []

    async def interrupted(_self: AutomationClient) -> None:
        left.append(asyncio.ensure_future(asyncio.sleep(60)))
        raise KeyboardInterrupt

    qgis = E2EAutomationClient(hub_file=hub_file)
    monkeypatch.setattr(AutomationClient, "connect", interrupted)
    with pytest.raises(KeyboardInterrupt):
        qgis.connect()
    assert left[0].cancelled()
    assert loops[0].is_closed()
    monkeypatch.setattr(AutomationClient, "connect", original)
    with _hub(hub_file):
        qgis.connect()
        assert qgis.list_instances() == []
        qgis.close()


def test_connect_twice_keeps_the_connection(hub_file: Path) -> None:
    with _hub(hub_file):
        qgis = E2EAutomationClient(hub_file=hub_file)
        qgis.connect()
        client, loop = qgis._client, qgis._loop
        assert client is not None
        connection = client._ws
        qgis.connect()
        assert (qgis._client, qgis._loop, client._ws) == (client, loop, connection)
        assert qgis.list_instances() == []
        qgis.close()


def test_connect_after_close(hub_file: Path) -> None:
    with _hub(hub_file):
        qgis = E2EAutomationClient(hub_file=hub_file)
        for _ in range(2):
            qgis.connect()
            assert qgis.list_instances() == []
            qgis.close()
            qgis.close()
            with pytest.raises(RuntimeError, match="has not been called"):
                qgis.list_instances()


def test_connect_after_the_hub_restarted(
    hub_file: Path, loops: list[asyncio.AbstractEventLoop]
) -> None:
    """ループは呼び出しの間しか動かないので、切れたことに気付いていない。"""
    qgis = E2EAutomationClient(hub_file=hub_file)
    with _hub(hub_file):
        qgis.connect()
    with _hub(hub_file):
        qgis.connect()
        assert qgis.list_instances() == []
    hub_file.unlink()
    with pytest.raises(OSError, match="No Hub file"):
        qgis.connect()
    qgis.close()
    assert all(loop.is_closed() for loop in loops)
