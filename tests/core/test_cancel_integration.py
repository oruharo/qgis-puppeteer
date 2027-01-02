"""request の順番・取り消しと、register の前の大きさの上限を、本物の Qt の WebSocket で確かめる。

QWebSocket は GUI スレッドが空いたときに、届いた分をまとめて渡す。塞がっている間に届いた
要求と、その取り消しを、どの順に読むかは本物でないと分からない。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

# PyQt が無い環境では全件 skip
pytest.importorskip("qgis_puppeteer._qt")

from qgis_puppeteer._qt import QEventLoop, QTimer  # noqa: E402
from qgis_puppeteer.client import AutomationClient  # noqa: E402
from qgis_puppeteer.hub_file import read_hub_file, resolve_hub_file_path  # noqa: E402
from qgis_puppeteer.worker import Worker  # noqa: E402

from tests.core.test_worker_integration import (  # noqa: E402
    _asyncio_in_thread,
    _get_free_port,
    _hub_subprocess,
    _qapp,
    _spin_until,
    _spin_while_thread,
)

pytestmark = pytest.mark.integration


def test_a_request_cancelled_while_qgis_is_busy_never_runs() -> None:
    ran: list[int] = []

    def handler(params: dict[str, Any]) -> int:
        ran.append(params["n"])
        time.sleep(params.get("busy_s", 0))
        return params["n"]

    with _hub_subprocess(_get_free_port()):
        app = _qapp()
        worker = Worker(pid=9021, label="e2e-cancel")
        worker.register_handler("work", handler)
        try:
            worker.connect_to_hub()
            assert _spin_until(app, lambda: worker.is_registered, timeout=5.0)
            holder: list[Any] = []

            async def scenario() -> Any:
                async with AutomationClient() as client:
                    first = asyncio.create_task(client.call("work", {"n": 1, "busy_s": 1.0}))
                    await asyncio.sleep(0.3)
                    with pytest.raises(asyncio.TimeoutError):
                        await asyncio.wait_for(client.call("work", {"n": 2}), timeout=0.2)
                    third = asyncio.create_task(client.call("work", {"n": 3}))
                    return await asyncio.gather(first, third)

            _spin_while_thread(app, _asyncio_in_thread(scenario, holder))
            assert holder == [("ok", [1, 3])]
            assert ran == [1, 3]
        finally:
            worker.disconnect_from_hub()
            _spin_until(app, lambda: not worker.is_registered, timeout=3.0)


@pytest.mark.parametrize("reads_sockets", [True, False])
def test_waiting_requests_and_the_event_loop_of_a_handler(reads_sockets: bool) -> None:
    """並んでいる request は、ダイアログの中では動き、ソケットを止めた待ちには割り込まない。"""
    log: list[str] = []
    loops: list[QEventLoop] = []

    def handler(params: dict[str, Any]) -> int:
        n = params["n"]
        log.append(f"+{n}")
        if n == 1:
            time.sleep(0.5)  # この間に 2 と 3 が届く
        if n in (1, 2):  # 1 と 2 はダイアログを開いて待つ。3 が両方を閉じる
            loop = QEventLoop()
            loops.append(loop)
            QTimer.singleShot(1_000, loop.quit)
            if reads_sockets:
                loop.exec()
            else:
                loop.exec(QEventLoop.ProcessEventsFlag.ExcludeSocketNotifiers)  # type: ignore[arg-type]
        else:
            for loop in loops:
                loop.quit()
        log.append(f"-{n}")
        return n

    with _hub_subprocess(_get_free_port()):
        app = _qapp()
        worker = Worker(pid=9022, label="e2e-nested")
        worker.register_handler("work", handler)
        try:
            worker.connect_to_hub()
            assert _spin_until(app, lambda: worker.is_registered, timeout=5.0)
            holder: list[Any] = []

            async def scenario() -> Any:
                async with AutomationClient() as client:
                    return await asyncio.gather(*(client.call("work", {"n": n}) for n in (1, 2, 3)))

            _spin_while_thread(app, _asyncio_in_thread(scenario, holder))
            assert holder == [("ok", [1, 2, 3])]
            if reads_sockets:
                assert log == ["+1", "+2", "+3", "-3", "-2", "-1"]
            else:
                assert log == ["+1", "-1", "+2", "-2", "+3", "-3"]
        finally:
            worker.disconnect_from_hub()
            _spin_until(app, lambda: not worker.is_registered, timeout=3.0)


def test_a_large_first_message_closes_the_connection() -> None:
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed

    async def send_large() -> None:
        address = read_hub_file(resolve_hub_file_path()).addresses[0]
        async with connect(f"ws://{address}", origin="http://localhost") as ws:  # type: ignore[arg-type]
            await asyncio.wait_for(ws.recv(), 5.0)
            with pytest.raises(ConnectionClosed):
                await ws.send("x" * 1_000_000)
                await asyncio.wait_for(ws.recv(), 5.0)

    async def still_usable() -> None:
        async with AutomationClient() as client:
            assert await client.list_instances() == []

    with _hub_subprocess(_get_free_port()):
        asyncio.run(send_large())
        asyncio.run(still_usable())
