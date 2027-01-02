"""handler の中で回るイベントループと、並んでいる request の関係。

ダイアログを開いて待つ handler の間に次の request（閉じる操作）が動かないと、両方が
時間切れになる。一方、撮影の待ちのようにソケットを読まないループには割り込ませない。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from qgis_puppeteer.protocol import Cancel, Request

from tests.core.test_hub_connection_rules import _Worker


class _Qgis(_Worker):
    """番号ごとに handler の中身を決められる Worker。``log`` は始まり（+）と終わり（-）。"""

    def __init__(self) -> None:
        super().__init__()
        self.log: list[str] = []
        self.does: dict[int, Callable[[], None]] = {}
        self.worker.register_core_handler("qgis_x", self._run, allow_overwrite=True)
        self.connect()

    def _run(self, params: dict[str, Any]) -> int:
        n = params["n"]
        self.log.append(f"+{n}")
        self.does.get(n, lambda: None)()
        self.log.append(f"-{n}")
        return n

    def arrive(self, *numbers: int) -> None:
        for n in numbers:
            self.receive(Request(id=f"q{n}", command="qgis_x", params={"n": n}), run=False)


@pytest.fixture
def qgis() -> _Qgis:
    return _Qgis()


def test_a_waiting_request_runs_inside_the_dialog_of_the_first(qgis: _Qgis) -> None:
    qgis.does[1] = qgis.run_waiting
    qgis.arrive(1, 2, 3)
    qgis.run_waiting()
    assert qgis.log == ["+1", "+2", "-2", "+3", "-3", "-1"]


def test_also_when_the_dialog_opens_a_second_one(qgis: _Qgis) -> None:
    qgis.does[1] = qgis.does[2] = qgis.run_waiting
    qgis.arrive(1, 2, 3)
    qgis.run_waiting()
    assert qgis.log == ["+1", "+2", "+3", "-3", "-2", "-1"]


def test_a_loop_that_does_not_read_sockets_is_not_interrupted(qgis: _Qgis) -> None:
    """撮影の待ち、窓のアクティブ化を届ける間。次の request で地図や窓が変わってはいけない。"""
    qgis.does[1] = lambda: qgis.run_waiting(sockets=False)
    qgis.arrive(1, 2, 3)
    qgis.run_waiting()
    assert qgis.log == ["+1", "-1", "+2", "-2", "+3", "-3"]


def test_a_wait_that_reads_the_socket_anyway_is_not_interrupted(qgis: _Qgis) -> None:
    """Linux の Qt は、ソケットを止める指定を見ない。止めている印で、動かさずに待つ。"""
    held = [False]
    qgis.worker._hold_requests = lambda: held[0]

    def wait() -> None:
        held[0] = True
        qgis.ws.answer_ping()  # 並んでいる 2 の合図
        qgis.worker._request_timer.expire()
        qgis.arrive(3)  # 待つ間に届く
        qgis.worker._request_timer.expire()
        held[0] = False

    qgis.does[1] = wait
    qgis.arrive(1, 2)
    qgis.run_waiting()
    assert qgis.log == ["+1", "-1", "+2", "-2", "+3", "-3"]


def test_a_queued_operation_is_not_interrupted_either(qgis: _Qgis) -> None:
    """``wait=False`` の処理は、次の request より先に動き、途中で割り込まれない。"""
    qgis.arrive(1, 2)
    qgis.worker._request_timer.expire()
    qgis.log.append("queued")  # 積んだ処理の番
    qgis.run_waiting(sockets=False)  # その中でウィンドウのアクティブ化を届ける
    assert qgis.log == ["+1", "-1", "queued"]
    qgis.run_waiting()
    assert qgis.log[3:] == ["+2", "-2"]


def test_one_at_a_time_inside_the_dialog_so_that_a_cancel_is_read(qgis: _Qgis) -> None:
    qgis.does[1] = qgis.run_waiting
    qgis.does[2] = lambda: qgis.receive(Cancel(id="q3"), run=False)
    qgis.arrive(1, 2, 3)
    qgis.run_waiting()
    assert qgis.log == ["+1", "+2", "-2", "-1"]


def test_a_request_read_inside_the_dialog_asks_for_what_is_behind_it(qgis: _Qgis) -> None:
    """Qt は読んだ分を続けて渡す。2 の中で止まると、後ろの 3 は次に何か届くまで渡らない。"""
    asked: list[int] = []

    def dialog() -> None:
        qgis.ws.pings.clear()
        qgis.arrive(2)

    qgis.does[1] = dialog
    qgis.does[2] = lambda: asked.append(len(qgis.ws.pings))
    qgis.arrive(1)
    qgis.run_waiting()
    assert asked == [1]


def test_the_signal_read_just_before_the_dialog_closed_is_not_used(qgis: _Qgis) -> None:
    """1 の間に届いた取り消しを読む前に、2 が動かない。"""
    qgis.does[1] = lambda: qgis.ws.answer_ping()
    qgis.arrive(1, 2)
    qgis.worker._request_timer.expire()
    qgis.run_waiting(sockets=False)
    qgis.receive(Cancel(id="q2"))
    assert qgis.log == ["+1", "-1"]


@pytest.mark.parametrize("reconnected", [False, True])
def test_the_connection_is_lost_inside_the_dialog(qgis: _Qgis, reconnected: bool) -> None:
    def dialog() -> None:
        qgis.ws.disconnected.emit()
        if reconnected:
            qgis.connect("w-2")
            qgis.arrive(4)
        qgis.run_waiting()

    qgis.does[1] = dialog
    qgis.arrive(1, 2, 3)
    qgis.run_waiting()
    assert qgis.log == (["+1", "+4", "-4", "-1"] if reconnected else ["+1", "-1"])


def test_the_plugin_is_unloaded_inside_the_dialog(qgis: _Qgis) -> None:
    def gone(*_args: Any) -> None:
        raise RuntimeError("wrapped C/C++ object of type QWebSocket has been deleted")

    def unload() -> None:
        qgis.worker.disconnect_from_hub()
        qgis.ws.sendTextMessage = qgis.ws.ping = gone  # type: ignore[method-assign]
        qgis.run_waiting()

    qgis.does[1] = unload
    qgis.arrive(1, 2)
    qgis.run_waiting()
    assert qgis.log == ["+1", "-1"]


def test_requests_left_after_the_dialog_closed_run_in_order(qgis: _Qgis) -> None:
    """合図を読む前にダイアログが閉じても、残りは取り残されない。"""
    qgis.arrive(1, 2, 3)
    qgis.run_waiting()
    assert qgis.log == ["+1", "-1", "+2", "-2", "+3", "-3"]
    qgis.arrive(4)
    qgis.run_waiting()
    assert qgis.log[6:] == ["+4", "-4"]
