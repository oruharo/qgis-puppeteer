"""Hub と Worker が接続をどう扱うか：登録の順番、切断、追い出し、Hub ファイルの見張り。

Qt は ``_fake_qt`` の代わりを使うので、QGIS の無い環境でも動く。本物の Qt での動きは
``test_worker_integration`` などで見る。
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from qgis_puppeteer.handshake import client_proof, generate_nonce, hub_proof
from qgis_puppeteer.hub_file import HubFileInfo, read_hub_file, write_hub_file
from qgis_puppeteer.hub_spawn import HUB_EXIT_ALREADY_RUNNING
from qgis_puppeteer.hub_state import (
    HEARTBEAT_TIMEOUT_SECONDS,
    LIVENESS_PROBE_SECONDS,
    UNRESPONSIVE_CLOSE_SECONDS,
    HubState,
)
from qgis_puppeteer.protocol import (
    SUPPORTED_PROTOCOL,
    Error,
    ErrorCode,
    Evicted,
    Hello,
    RegisterAck,
    RegisterRequest,
    Request,
    Role,
    decode_message,
    encode_message,
)

from tests.core import _fake_qt
from tests.core._fake_qt import QCoreApplication, QTimer, QWebSocket, QWebSocketServer

hub_module, worker_module = _fake_qt.load()

TOKEN = "local-token"
REMOTE_TOKEN = "network-token"


@pytest.fixture(autouse=True)
def _fresh_qt() -> Iterator[None]:
    QTimer.shots = []
    QCoreApplication.exit_codes = []
    yield


class _Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Identity:
    token = REMOTE_TOKEN
    fingerprint_sha256 = "00"


class _Peer:
    """Hub につないだ 1 本の接続。"""

    def __init__(self, hub: Any, *, remote: bool = False) -> None:
        self._hub = hub
        self._token = REMOTE_TOKEN if remote else TOKEN
        self.ws = QWebSocket()
        server = QWebSocketServer()
        server.pending.append(self.ws)
        hub._on_new_connection(server, remote)

    def send(self, message: Any) -> None:
        text = message if isinstance(message, str) else encode_message(message)
        self.ws.textMessageReceived.emit(text)

    def register(self, role: Role = Role.WORKER, **fields: Any) -> dict[str, Any]:
        hello = decode_message(self.ws.sent[0])
        assert isinstance(hello, Hello)
        nonce = generate_nonce()
        self.send(
            RegisterRequest(
                id="reg",
                role=role,
                nonce=nonce,
                proof=client_proof(self._token, hello.nonce, nonce),
                **fields,
            )
        )
        return self.last()

    def drop(self) -> None:
        self.ws.disconnected.emit()

    def messages(self) -> list[dict[str, Any]]:
        return [json.loads(text) for text in self.ws.sent]

    def last(self) -> dict[str, Any]:
        return self.messages()[-1]


def _hub(*, remote: bool = False, hub_file: Path | None = None) -> tuple[Any, _Clock]:
    listen = (
        hub_module.RemoteListen(host="0.0.0.0", port=9876, identity=_Identity()) if remote else None
    )
    hub = hub_module.Hub(token=TOKEN, remote=listen, hub_file=hub_file)
    clock = _Clock()
    hub._state = HubState(clock=clock)
    return hub, clock


def _listed(hub: Any) -> list[tuple[str, int, str]]:
    return [(i.label, i.pid, i.state) for i in hub._state.list_instances(include_disconnected=True)]


def _end_probe(clock: _Clock) -> None:
    clock.now += LIVENESS_PROBE_SECONDS
    QTimer.fire(int(LIVENESS_PROBE_SECONDS * 1000))


# ============================================================
# 登録の前と 2 度目の登録
# ============================================================


class TestRegistering:
    @pytest.mark.parametrize(
        "text",
        [
            "[" * 200_000,
            '{"a":' + "1" * 5_000 + "}",
            '{"type":"register","id":"1","role":"worker","protocol_version":2,'
            '"nonce":"\\ud800","proof":"x"}',
        ],
        ids=["deep", "long-int", "surrogate"],
    )
    def test_a_hostile_first_message_only_closes_its_connection(self, text: str) -> None:
        hub, _clock = _hub()
        peer = _Peer(hub)
        peer.send(text)  # 例外が抜けない
        assert peer.ws.closed

    def test_an_unexpected_error_while_registering_only_closes_its_connection(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        hub, _clock = _hub()

        def broken(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("boom")

        monkeypatch.setattr(hub_module, "check_register", broken)
        peer = _Peer(hub)
        peer.register(pid=1)
        assert peer.ws.closed

    def test_an_exception_out_of_a_slot_is_only_logged(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """PyQt は、既定の excepthook のままだとスロットから抜けた例外で落ちる。"""
        monkeypatch.setattr(sys, "excepthook", sys.excepthook)  # 後で戻す
        monkeypatch.setattr(hub_module, "_setup_logging", lambda _hub_file: None)
        live = HubFileInfo(addresses=("127.0.0.1:1",), token="other")
        monkeypatch.setattr(hub_module, "find_live_hub", lambda _path: live)
        code = hub_module.main(["--hub-file", str(tmp_path / "hub.json")])
        assert code == HUB_EXIT_ALREADY_RUNNING
        error = RuntimeError("from a slot")
        with caplog.at_level(logging.CRITICAL, logger="qgis_puppeteer.hub"):
            sys.excepthook(RuntimeError, error, None)
        assert "from a slot" in caplog.text

    def test_a_registered_network_client_cannot_become_a_worker(self) -> None:
        hub, _clock = _hub(remote=True)
        qgis = _Peer(hub)
        qgis.register(pid=1, label="main")
        network = _Peer(hub, remote=True)
        assert network.register(Role.AUTOMATION_CLIENT)["ok"] is True
        network.send(
            RegisterRequest(
                id="again", role=Role.WORKER, pid=9, label="main", conflict_policy="takeover"
            )
        )
        refused = network.last()
        assert (refused["type"], refused["id"], refused["ok"]) == ("register_ack", "again", False)
        assert _listed(hub) == [("main", 1, "active")]
        # もとの登録はそのまま使える
        network.send(Request(id="q", command="x", instance="main"))
        assert qgis.last()["command"] == "x"

    @pytest.mark.parametrize("role", [Role.WORKER, Role.AUTOMATION_CLIENT])
    def test_a_worker_cannot_register_twice(self, role: Role) -> None:
        hub, _clock = _hub()
        qgis = _Peer(hub)
        qgis.register(pid=1, label="main")
        qgis.send(RegisterRequest(id="again", role=role, pid=1, label="other"))
        assert qgis.last()["ok"] is False
        assert _listed(hub) == [("main", 1, "active")]


# ============================================================
# 同じ label の 2 台
# ============================================================


class TestSameLabel:
    def test_a_busy_qgis_keeps_its_label(self) -> None:
        """重い処理で pong を返せないだけの QGIS は、つながっている限り奪われない。"""
        hub, clock = _hub()
        busy = _Peer(hub)
        busy.register(pid=1, label="main")
        clock.now += HEARTBEAT_TIMEOUT_SECONDS
        hub._on_sweep()
        newcomer = _Peer(hub)
        newcomer.register(pid=2, label="main")
        _end_probe(clock)
        assert newcomer.last()["error"]["code"] == "label_conflict"
        assert _listed(hub) == [("main", 1, "unresponsive")]
        assert not busy.ws.closed

    def test_a_killed_qgis_gives_its_label_to_the_next_one(self) -> None:
        hub, clock = _hub()
        killed = _Peer(hub)
        killed.register(pid=1, label="main")
        newcomer = _Peer(hub)
        newcomer.register(pid=2, label="main")
        killed.drop()  # 落ちたプロセスの接続は OS が閉じる
        _end_probe(clock)
        ack = newcomer.last()
        assert (ack["ok"], ack["superseded"]) == (True, True)
        assert _listed(hub) == [("main", 2, "active")]

    def test_a_newcomer_that_left_during_the_probe_is_not_listed(self) -> None:
        hub, clock = _hub()
        old = _Peer(hub)
        old.register(pid=1, label="main")
        newcomer = _Peer(hub)
        newcomer.register(pid=2, label="main")
        newcomer.drop()
        old.drop()
        _end_probe(clock)
        assert _listed(hub) == [("main", 1, "disconnected")]

    def test_only_one_of_two_waiting_newcomers_gets_the_label(self) -> None:
        hub, clock = _hub()
        old = _Peer(hub)
        old.register(pid=1, label="main")
        second, third = _Peer(hub), _Peer(hub)
        second.register(pid=2, label="main")
        third.register(pid=3, label="main")
        old.drop()
        _end_probe(clock)
        assert second.last()["ok"] is True
        assert third.last()["error"]["code"] == "label_conflict"
        assert _listed(hub) == [("main", 2, "active")]

    def test_a_takeover_tells_the_old_qgis_and_closes_it(self) -> None:
        hub, _clock = _hub()
        old = _Peer(hub)
        old_id = old.register(pid=1, label="main", conflict_policy="takeover")["instance_id"]
        client = _Peer(hub)
        client.register(Role.AUTOMATION_CLIENT)
        client.send(Request(id="q", command="x", instance="main"))
        new = _Peer(hub)
        assert new.register(pid=2, label="main", conflict_policy="takeover")["ok"] is True
        notice = old.last()
        assert (notice["type"], notice["instance_id"]) == ("evicted", old_id)
        assert notice["error"]["code"] == "evicted_by_takeover"
        assert old.ws.closed
        old.drop()
        assert client.last()["error"]["code"] == "instance_lost"

        # 通知を知らない古い Worker はつなぎ直してくる。奪い返させない
        again = _Peer(hub)
        refused = again.register(
            pid=1, label="main", conflict_policy="takeover", previous_instance_id=old_id
        )
        assert refused["error"]["code"] == "evicted_by_takeover"
        assert "main" in refused["error"]["details"]["reason"]
        assert _listed(hub) == [("main", 2, "active")]


# ============================================================
# 切断
# ============================================================


class TestDisconnecting:
    def test_a_reused_address_does_not_replace_a_dropped_qgis(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """切れた接続のオブジェクトの番地は使い回される。別の接続と取り違えない。"""
        monkeypatch.setattr(hub_module, "id", lambda _ws: 1, raising=False)
        hub, _clock = _hub()
        first = _Peer(hub)
        instance_id = first.register(pid=1, label="main")["instance_id"]
        first.drop()
        _Peer(hub).register(pid=2, label="other")
        ack = _Peer(hub).register(pid=1, label="main", previous_instance_id=instance_id)
        assert (ack["resumed"], ack["instance_id"]) == (True, instance_id)
        assert _listed(hub) == [("other", 2, "active"), ("main", 1, "active")]

    @pytest.mark.parametrize("how", ["dropped", "silent for too long"])
    def test_a_request_already_sent_is_lost_not_undelivered(self, how: str) -> None:
        """送ったあとで切れたら、実行されたかもしれない。「QGIS が無い」とは言わない。"""
        hub, clock = _hub()
        qgis = _Peer(hub)
        qgis.register(pid=1, label="main")
        client = _Peer(hub)
        client.register(Role.AUTOMATION_CLIENT)
        client.send(Request(id="q", command="x", instance="main", timeout_ms=3_600_000))
        if how == "dropped":
            qgis.drop()
        else:
            clock.now += HEARTBEAT_TIMEOUT_SECONDS
            hub._on_sweep()
            clock.now += UNRESPONSIVE_CLOSE_SECONDS
            hub._on_sweep()
        reply = client.last()
        assert (reply["id"], reply["ok"]) == ("q", False)
        assert reply["error"]["code"] == "instance_lost"
        assert "may have run" in reply["error"]["message"]

        # 届け先が無ければ送っていないので、「QGIS が無い」と返す
        client.send(Request(id="q2", command="x", instance="nobody"))
        assert client.last()["error"]["code"] == "instance_not_found"


# ============================================================
# Hub ファイルの見張り
# ============================================================


class TestHubFileWatch:
    OTHER = HubFileInfo(addresses=("127.0.0.1:1",), token="other-token", pid=4242)

    def _started(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, remote: bool = False
    ) -> tuple[Any, Path]:
        self.live: HubFileInfo | None = None
        monkeypatch.setattr(hub_module, "find_live_hub", lambda _path: self.live)
        monkeypatch.setattr(hub_module.Hub, "_listen_remote", lambda *_args: None)
        path = tmp_path / "hub.json"
        hub, _clock = _hub(hub_file=path, remote=remote)
        hub.start()
        return hub, path

    def test_a_deleted_hub_file_is_written_again(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        hub, path = self._started(tmp_path, monkeypatch)
        before = read_hub_file(path)
        path.unlink()
        hub._on_sweep()
        assert read_hub_file(path) == before

    def test_a_dead_hubs_file_is_replaced(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        hub, path = self._started(tmp_path, monkeypatch)
        write_hub_file(path, self.OTHER)
        hub._on_sweep()
        assert read_hub_file(path).token == TOKEN

    def test_an_unreadable_hub_file_is_left_alone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """知らない書式なら、別の版の Hub のものかもしれない。"""
        hub, path = self._started(tmp_path, monkeypatch)
        path.write_text('{"format": 99}', encoding="utf-8")
        hub._on_sweep()
        assert path.read_text(encoding="utf-8") == '{"format": 99}'

    def test_it_gives_way_to_another_live_hub(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """全員がファイルの Hub につなぎ直すように、接続を閉じて止まる。"""
        hub, path = self._started(tmp_path, monkeypatch)
        qgis, client = _Peer(hub), _Peer(hub)
        qgis.register(pid=1, label="main")
        client.register(Role.AUTOMATION_CLIENT)
        client.send(Request(id="q", command="x", instance="main"))
        write_hub_file(path, self.OTHER)
        self.live = self.OTHER

        hub._on_sweep()
        assert not qgis.ws.closed, "a running request must get its result first"

        qgis.send('{"type": "response", "id": "q", "ok": true}')
        hub._on_sweep()
        assert qgis.ws.closed
        assert client.ws.closed
        assert not hub._server.listening
        QTimer.fire(hub_module.STEP_DOWN_EXIT_MS)
        assert QCoreApplication.exit_codes == [HUB_EXIT_ALREADY_RUNNING]
        assert read_hub_file(path).token == self.OTHER.token

    def test_a_listening_hub_takes_its_file_back_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """人が常駐させる --listen の Hub は、止まると別の機械からつなげなくなる。"""
        hub, path = self._started(tmp_path, monkeypatch, remote=True)
        qgis = _Peer(hub)
        qgis.register(pid=1, label="main")
        self.live = self.OTHER
        write_hub_file(path, self.OTHER)
        hub._on_sweep()
        assert read_hub_file(path).token == TOKEN
        assert not qgis.ws.closed
        write_hub_file(path, self.OTHER)
        hub._on_sweep()
        assert qgis.ws.closed

    def test_start_does_not_overwrite_a_hub_that_appeared_meanwhile(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "hub.json"
        write_hub_file(path, self.OTHER)
        probed: list[Path] = []

        def find(found: Path) -> HubFileInfo:
            probed.append(found)
            return self.OTHER

        monkeypatch.setattr(hub_module, "find_live_hub", find)
        hub, _clock = _hub(hub_file=path)
        with pytest.raises(hub_module.HubAlreadyRunningError):
            hub.start()
        assert not hub._server.listening
        assert read_hub_file(path).token == self.OTHER.token

        # もう確かめた古いファイルは、待たずに置き換える
        probed.clear()
        hub.start(stale_token=self.OTHER.token)
        assert probed == []
        assert read_hub_file(path).token == TOKEN


# ============================================================
# Worker
# ============================================================


class _Worker:
    """偽の Hub とつないだ Worker。"""

    def __init__(self) -> None:
        self.worker = worker_module.Worker(hub_file="unused.json", pid=1, label="main")
        self.worker._token = TOKEN
        self.ran: list[Any] = []
        self.failed: list[str] = []
        self.worker.register_core_handler("qgis_x", self._handler)
        self.worker.register_failed.connect(self.failed.append)
        self.result: Any = "done"
        self.ws = self.worker._ws

    def _handler(self, params: dict[str, Any]) -> Any:
        self.ran.append(params)
        return self.result

    def receive(self, message: Any, *, run: bool = True) -> None:
        """メッセージが届く。``run`` なら、並んだ request を動かすところまで進める。"""
        self.ws.textMessageReceived.emit(encode_message(message))
        if run:
            self.run_waiting()

    def run_waiting(self, *, sockets: bool = True) -> None:
        """イベントループを、することが無くなるまで回す。

        ``sockets=False`` は ``ExcludeSocketNotifiers`` のループ（撮影の待ちなど）：
        タイマーは動くが、届いたものは読まない。
        """
        while True:
            if self.worker._request_timer.isActive():
                self.worker._request_timer.expire()
            elif sockets and self.ws.pings:
                self.ws.answer_ping()
            else:
                return

    def connect(self, instance_id: str = "w-1") -> None:
        self.ws.connected.emit()
        self.receive(Hello(hub_version="x", protocol=SUPPORTED_PROTOCOL, nonce="hub-nonce"))
        register = json.loads(self.ws.sent[-1])
        proof = hub_proof(TOKEN, register["nonce"], "hub-nonce")
        self.receive(
            RegisterAck(id=register["id"], ok=True, instance_id=instance_id, hub_proof=proof)
        )
        assert self.worker.instance_id == instance_id

    def last(self) -> dict[str, Any]:
        return json.loads(self.ws.sent[-1])


class TestWorker:
    REQUEST = Request(id="q", command="qgis_x")
    NOTICE = Evicted(
        instance_id="w-1",
        error=Error(
            code=ErrorCode.EVICTED_BY_TAKEOVER, message="m", details={"reason": "taken over"}
        ),
    )

    def test_a_request_before_the_hub_proved_itself_is_not_run(self) -> None:
        qgis = _Worker()
        qgis.ws.connected.emit()
        qgis.receive(self.REQUEST)
        assert qgis.ran == []
        assert qgis.ws.sent == []
        assert qgis.ws.closed

    def test_every_connection_starts_unregistered(self) -> None:
        qgis = _Worker()
        qgis.connect()
        qgis.receive(self.REQUEST)
        assert len(qgis.ran) == 1
        qgis.ws.connected.emit()  # 切断に気づかないまま、別の相手につながった
        qgis.receive(self.REQUEST)
        assert len(qgis.ran) == 1

    @pytest.mark.parametrize("disconnected_first", [False, True])
    def test_an_evicted_qgis_tells_the_user_and_stays_away(self, disconnected_first: bool) -> None:
        """Qt は、届いたメッセージを切断より後に渡すことがある。"""
        qgis = _Worker()
        qgis.connect()
        if disconnected_first:
            qgis.ws.disconnected.emit()
            qgis.receive(self.NOTICE)
        else:
            qgis.receive(self.NOTICE)
            qgis.ws.disconnected.emit()
        assert qgis.failed == ["evicted_by_takeover: taken over"]
        assert not qgis.worker._reconnect_timer.isActive()

    def test_an_eviction_notice_for_another_instance_is_ignored(self) -> None:
        qgis = _Worker()
        qgis.connect(instance_id="w-2")
        qgis.receive(self.NOTICE)
        assert qgis.failed == []
        assert qgis.worker.is_registered

    def test_a_result_over_the_limit_fails_only_its_request(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(worker_module, "MAX_RESPONSE_BYTES", 1_000)
        qgis = _Worker()
        qgis.connect()
        qgis.result = "あ" * 400  # 文字数は上限より少なく、バイト数は多い
        qgis.receive(self.REQUEST)
        reply = qgis.last()
        assert (reply["id"], reply["ok"]) == ("q", False)
        assert reply["error"]["code"] == "result_too_large"
        assert reply["error"]["details"]["size_bytes"] > 1_200
        assert reply["error"]["details"]["limit_bytes"] == 1_000
        assert not qgis.ws.closed
        qgis.result = "あ" * 200
        qgis.receive(self.REQUEST)
        assert qgis.last()["ok"] is True
