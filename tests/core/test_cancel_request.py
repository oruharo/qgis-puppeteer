"""要求の取り消し（cancel）：まだ QGIS で動いていない要求を、動かさずに捨てる。

client → Hub → Worker を 1 つずつ、Hub と Worker は ``_fake_qt`` の Qt で見る。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from typing import Any

import pytest
from qgis_puppeteer.client import AutomationClient
from qgis_puppeteer.protocol import (
    FEATURE_CANCEL,
    SUPPORTED_FEATURES,
    SUPPORTED_PROTOCOL,
    Cancel,
    Hello,
    MessageType,
    RegisterAck,
    Request,
    Response,
    Role,
    decode_message,
    encode_message,
)

from tests.core._fake_qt import QTimer
from tests.core.test_hub_connection_rules import _hub, _Peer, _Worker


@pytest.fixture(autouse=True)
def _fresh_qt() -> Iterator[None]:
    QTimer.shots = []
    yield


def _request(n: int) -> Request:
    return Request(id=f"q{n}", command="qgis_x", params={"n": n})


def _replies(qgis: _Worker) -> dict[str, str]:
    """要求の id → ``ok`` かエラーコード。"""
    found = [json.loads(text) for text in qgis.ws.sent]
    return {
        m["id"]: "ok" if m["ok"] else m["error"]["code"] for m in found if m["type"] == "response"
    }


def _ran(qgis: _Worker) -> list[int]:
    return [params["n"] for params in qgis.ran]


# ============================================================
# メッセージ
# ============================================================


def test_round_trip() -> None:
    assert decode_message(encode_message(Cancel(id="q1"))) == Cancel(id="q1")
    assert Cancel(id="q1").type is MessageType.CANCEL


@pytest.mark.parametrize("raw", [None, "cancel", {"cancel": True}, [1, None]])
def test_features_of_an_old_or_odd_peer_mean_nothing(raw: Any) -> None:
    ack = decode_message(
        json.dumps({"type": "register_ack", "id": "1", "ok": True, "features": raw})
    )
    assert isinstance(ack, RegisterAck)
    assert ack.features == ()


# ============================================================
# Worker
# ============================================================


class TestWorker:
    @pytest.fixture
    def qgis(self) -> _Worker:
        worker = _Worker()
        worker.connect()
        return worker

    def test_it_says_it_can_cancel(self, qgis: _Worker) -> None:
        register = json.loads(qgis.ws.sent[0])
        assert register["features"] == list(SUPPORTED_FEATURES)

    def test_a_request_not_started_yet_is_dropped_and_answered(self, qgis: _Worker) -> None:
        for n in (1, 2, 3):
            qgis.receive(_request(n), run=False)
        qgis.receive(Cancel(id="q2"), run=False)
        qgis.run_waiting()
        assert _ran(qgis) == [1, 3]
        assert _replies(qgis) == {"q1": "ok", "q2": "request_cancelled", "q3": "ok"}

    def test_a_cancel_that_arrived_during_the_previous_request_is_read_first(
        self, qgis: _Worker
    ) -> None:
        """1 件終えるごとに、次を動かす前にイベントループへ戻る。"""
        qgis.receive(_request(1), run=False)
        qgis.receive(_request(2), run=False)
        qgis.worker._request_timer.expire()
        qgis.ws.answer_ping()  # 1 の前に頼んだ分。後ろに取り消しがあるかもしれない
        qgis.run_waiting(sockets=False)
        assert _ran(qgis) == [1]
        qgis.receive(Cancel(id="q2"))
        assert _ran(qgis) == [1]

    def test_a_finished_or_unknown_request_is_left_alone(self, qgis: _Worker) -> None:
        qgis.receive(_request(1))
        sent = list(qgis.ws.sent)
        qgis.receive(Cancel(id="q1"))  # 返事と行き違い
        qgis.receive(Cancel(id="never"))
        qgis.receive(Cancel(id="q1"))  # 2 回目
        assert qgis.ws.sent == sent
        # 覚えておかないので、あとの要求には効かない
        qgis.receive(Request(id="never", command="qgis_x", params={"n": 9}))
        assert _ran(qgis) == [1, 9]

    def test_a_running_request_is_not_stopped(self, qgis: _Worker) -> None:
        """handler の中のイベントループで取り消しを読んでも、動いているものは続ける。"""

        def handler(params: dict[str, Any]) -> str:
            qgis.ran.append(params)
            qgis.receive(Cancel(id="q1"), run=False)
            return "done"

        qgis.worker.register_core_handler("qgis_x", handler, allow_overwrite=True)
        qgis.receive(_request(1))
        assert _replies(qgis) == {"q1": "ok"}

    def test_a_request_that_arrives_inside_a_handler_runs_there(self, qgis: _Worker) -> None:
        """ダイアログを開いて待っている操作を、それを閉じる操作が追い越せる。"""
        order: list[str] = []

        def handler(params: dict[str, Any]) -> None:
            order.append(f"start {params['n']}")
            if params["n"] == 1:
                qgis.receive(_request(3), run=False)
                assert order == ["start 1", "start 2", "end 2"]  # 届いたその場で、1 件だけ
                qgis.run_waiting()
            order.append(f"end {params['n']}")

        qgis.worker.register_core_handler("qgis_x", handler, allow_overwrite=True)
        qgis.receive(_request(1), run=False)
        qgis.receive(_request(2), run=False)
        qgis.run_waiting()
        assert order == ["start 1", "start 2", "end 2", "start 3", "end 3", "end 1"]

    @pytest.mark.parametrize("how", ["dropped", "reconnected", "closed", "evicted"])
    def test_requests_of_a_closed_connection_are_not_run(self, qgis: _Worker, how: str) -> None:
        """Hub は送り主に instance_lost を返している。つなぎ直したあとで動かさない。"""
        from tests.core.test_hub_connection_rules import TestWorker as Rules

        qgis.receive(_request(1), run=False)
        if how == "dropped":
            qgis.ws.disconnected.emit()
        elif how == "closed":
            qgis.worker.disconnect_from_hub()
        elif how == "evicted":
            qgis.receive(Rules.NOTICE, run=False)
        if how in ("dropped", "reconnected"):
            qgis.connect("w-2")
        qgis.run_waiting()
        assert qgis.ran == []
        assert _replies(qgis) == {}


# ============================================================
# Hub
# ============================================================


class TestHub:
    def _pair(self, **worker_fields: Any) -> tuple[Any, _Peer, _Peer]:
        hub, _clock = _hub()
        qgis, client = _Peer(hub), _Peer(hub)
        qgis.register(pid=1, label="main", **worker_fields)
        ack = client.register(Role.AUTOMATION_CLIENT)
        assert ack["features"] == list(SUPPORTED_FEATURES)
        return hub, qgis, client

    def test_it_is_passed_on_and_the_answer_comes_back(self) -> None:
        hub, qgis, client = self._pair(features=SUPPORTED_FEATURES)
        client.send(Request(id="q", command="x", instance="main"))
        client.send(Cancel(id="q"))
        assert qgis.last() == {"type": "cancel", "id": "q"}
        qgis.send(Response(id="q", ok=True, result=1))
        assert client.last()["result"] == 1
        assert hub._inflight == {}

    def test_an_old_qgis_is_not_told(self) -> None:
        _hub_, qgis, client = self._pair()
        client.send(Request(id="q", command="x", instance="main"))
        client.send(Cancel(id="q"))
        assert qgis.last()["type"] == "request"

    def test_after_the_answer_nothing_happens(self) -> None:
        _hub_, qgis, client = self._pair(features=SUPPORTED_FEATURES)
        client.send(Request(id="q", command="x", instance="main"))
        qgis.send(Response(id="q", ok=True, result=1))
        sent = (list(qgis.ws.sent), list(client.ws.sent))
        client.send(Cancel(id="q"))
        client.send(Cancel(id="never"))
        assert (qgis.ws.sent, client.ws.sent) == sent

    def test_only_the_sender_can_cancel(self) -> None:
        hub, qgis, client = self._pair(features=SUPPORTED_FEATURES)
        other = _Peer(hub)
        other.register(Role.AUTOMATION_CLIENT)
        client.send(Request(id="q", command="x", instance="main"))
        other.send(Cancel(id="q"))
        qgis.send(Cancel(id="q"))
        assert qgis.last()["type"] == "request"

    def test_after_the_qgis_dropped_nothing_happens(self) -> None:
        hub, qgis, client = self._pair(features=SUPPORTED_FEATURES)
        client.send(Request(id="q", command="x", instance="main"))
        qgis.drop()
        client.send(Cancel(id="q"))
        assert client.last()["error"]["code"] == "instance_lost"
        assert hub._inflight == {}


# ============================================================
# client
# ============================================================


class _Socket:
    """client の送り先。送ったものを残す。"""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.stuck = False
        self.broken = False

    def write(self, text: str) -> None:
        if self.broken:
            raise ConnectionError("closed")
        self.sent.append(json.loads(text))

    async def send(self, text: str) -> None:
        self.write(text)
        if self.stuck:
            await asyncio.sleep(3600)


class TestClient:
    @pytest.fixture
    def socket(self) -> _Socket:
        return _Socket()

    @pytest.fixture
    def client(self, socket: _Socket) -> AutomationClient:
        client = AutomationClient(address="127.0.0.1:1", token="t")
        client._ws = socket  # type: ignore[assignment]
        client._hub_features = (FEATURE_CANCEL,)
        return client

    async def _cancelled_call(self, client: AutomationClient) -> None:
        task = asyncio.create_task(client.call("x"))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert client._pending == {}

    async def test_a_cancelled_call_tells_the_hub(
        self, client: AutomationClient, socket: _Socket
    ) -> None:
        await self._cancelled_call(client)
        request, cancel = socket.sent
        assert cancel == {"type": "cancel", "id": request["id"]}

    async def test_the_callers_own_time_limit_cancels_too(
        self, client: AutomationClient, socket: _Socket
    ) -> None:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(client.call("x"), timeout=0.01)
        assert [m["type"] for m in socket.sent] == ["request", "cancel"]

    async def test_cancelled_while_still_sending(
        self, client: AutomationClient, socket: _Socket
    ) -> None:
        """書いたあとで取り消されたら、要求はもう届くかもしれない。"""
        socket.stuck = True
        await self._cancelled_call(client)
        assert [m["type"] for m in socket.sent] == ["request", "cancel"]

    async def test_an_old_hub_is_not_told(self, client: AutomationClient, socket: _Socket) -> None:
        client._hub_features = ()
        await self._cancelled_call(client)
        assert [m["type"] for m in socket.sent] == ["request"]

    async def test_a_new_connection_is_not_told_about_an_old_request(
        self, client: AutomationClient, socket: _Socket
    ) -> None:
        task = asyncio.create_task(client.call("x"))
        await asyncio.sleep(0.01)
        new = _Socket()
        client._ws = new  # type: ignore[assignment]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert new.sent == []
        assert [m["type"] for m in socket.sent] == ["request"]

    async def test_a_closing_connection_does_not_hide_the_cancellation(
        self, client: AutomationClient, socket: _Socket
    ) -> None:
        task = asyncio.create_task(client.call("x"))
        await asyncio.sleep(0.01)
        socket.broken = True
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    async def test_a_late_answer_is_dropped(
        self, client: AutomationClient, socket: _Socket
    ) -> None:
        await self._cancelled_call(client)
        client._dispatch(Response(id=socket.sent[0]["id"], ok=True, result=1))
        assert client._pending == {}

    async def test_a_cancelled_list_leaves_nothing_behind(self, client: AutomationClient) -> None:
        task = asyncio.create_task(client.list_instances())
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert client._pending == {}


# ============================================================
# register を待つ間に変わった project
# ============================================================


class TestProjectWhileRegistering:
    def _register_until_hello(self, qgis: _Worker) -> dict[str, Any]:
        qgis.ws.connected.emit()
        qgis.receive(Hello(hub_version="x", protocol=SUPPORTED_PROTOCOL, nonce="hub-nonce"))
        return qgis.last()

    def _accept(self, qgis: _Worker, register: dict[str, Any], *, resumed: bool) -> None:
        from qgis_puppeteer.handshake import hub_proof

        from tests.core.test_hub_connection_rules import TOKEN

        proof = hub_proof(TOKEN, register["nonce"], "hub-nonce")
        qgis.receive(
            RegisterAck(
                id=register["id"], ok=True, instance_id="w-1", resumed=resumed, hub_proof=proof
            )
        )

    @pytest.mark.parametrize("resumed", [False, True])
    def test_it_is_sent_after_the_answer(self, resumed: bool) -> None:
        qgis = _Worker()
        if resumed:
            qgis.connect()
            qgis.ws.disconnected.emit()
        register = self._register_until_hello(qgis)
        assert register.get("project") is None
        qgis.worker.update_project("C:/w/opened.qgz")
        assert qgis.last() == register, "nobody to tell yet"
        self._accept(qgis, register, resumed=resumed)
        assert (qgis.last()["type"], qgis.last()["project"]) == ("update_info", "C:/w/opened.qgz")

    def test_nothing_is_sent_when_it_did_not_change(self) -> None:
        qgis = _Worker()
        qgis.worker.update_project("a.qgz")
        register = self._register_until_hello(qgis)
        qgis.worker.update_project("b.qgz")
        qgis.worker.update_project("a.qgz")
        self._accept(qgis, register, resumed=False)
        assert qgis.last() == register
        qgis.worker.update_project("a.qgz")
        assert qgis.last() == register

    def test_a_project_closed_meanwhile_is_reported_too(self) -> None:
        qgis = _Worker()
        qgis.worker.update_project("a.qgz")
        register = self._register_until_hello(qgis)
        qgis.worker.update_project(None)
        self._accept(qgis, register, resumed=False)
        assert qgis.last()["type"] == "update_info"
        assert qgis.last().get("project") is None

    def test_a_failed_send_is_tried_again_on_the_next_change(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        qgis = _Worker()
        qgis.connect()

        def broken(_text: str) -> None:
            raise RuntimeError("closed")

        with monkeypatch.context() as m:
            m.setattr(qgis.ws, "sendTextMessage", broken)
            qgis.worker.update_project("a.qgz")
        qgis.worker.update_project("a.qgz")
        assert qgis.last()["project"] == "a.qgz"
