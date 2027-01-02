"""AutomationClient のテスト。

asyncio `websockets.serve` で立てた Fake Hub にクライアントを接続し、
register → list_instances / request / response の往復と例外ケースを検証する。
実 Hub (PyQt) との統合は `test_integration_hub_client.py` で扱う。
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from qgis_puppeteer._version import __version__
from qgis_puppeteer.client import (
    AutomationClient,
    HubAuthError,
    NotConnectedError,
    RegisterError,
    RequestError,
    RequestNotSentError,
)
from qgis_puppeteer.handshake import (
    check_register,
    client_proof,
    generate_nonce,
    generate_token,
    hub_proof,
)
from qgis_puppeteer.hub_file import ENV_HUB_FILE, HubFileError, HubFileInfo, write_hub_file
from qgis_puppeteer.protocol import (
    PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL,
    Error,
    ErrorCode,
    Hello,
    RegisterAck,
    RegisterRequest,
    Role,
    decode_message,
    encode_message,
)
from qgis_puppeteer.selfsigned import SelfSignedIdentity
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from tests.core._tls_helpers import server_ssl_context, tls_identity

# ============================================================
# Fake Hub：asyncio websockets.serve で立てる簡易 Hub
# ============================================================


class FakeHub:
    """テスト用の最小 Hub。プロトコルに準拠した応答を返す。

    - 接続されたら hello（nonce 付き）を送り、register の proof を本物の Hub と
      同じ ``check_register`` で確かめ、hub_proof 付きの register_ack を返す
    - list_instances を受信したら現在の worker 一覧を返す
    - request を受信したら routing して worker に転送、response を
      発信元に返送する
    - worker は別コネクションで register した扱いで in-memory 登録
    """

    def __init__(self) -> None:
        # 挨拶の token（fake_hub_server が Hub ファイルに書く）
        self.token = generate_token()
        # register_ack に合わない hub_proof を載せる（偽の Hub を真似る）
        self.wrong_hub_proof: bool = False
        # instance_id → worker ws
        self.workers: dict[str, ServerConnection] = {}
        # request id → 発信元 ws
        self.inflight: dict[str, ServerConnection] = {}
        # テスト検証用：受信した全リクエスト
        self.received_requests: list[dict[str, Any]] = []
        # register_ack で常に ok=False を返す（エラー系テスト用）
        self.reject_register: bool = False
        # list_instances で state="unresponsive" として返す instance_id
        self.unresponsive: set[str] = set()
        # list_instances で返す project（instance_id → path）。未設定は None
        self.projects: dict[str, str | None] = {}
        # include_rejected=True の list_instances で返す断った登録（#13）
        self.rejected: list[dict[str, Any]] = []
        # request を受け取ったら転送せずに送り主の接続を切る（送ったあとの切断）
        self.drop_caller_on_request: bool = False
        # request を転送せず、timeout_ms が過ぎたら instance_timeout を返す（本物の Hub の時間切れ）
        self.time_out_requests: bool = False
        # Origin 検証モード（ws ハンドラでは検証できないのでテストでは無視）

    async def handler(self, ws: ServerConnection) -> None:
        """クライアント 1 接続分のライフサイクル。"""
        # 最初に hello を送り、register を待つ
        hub_nonce = generate_nonce()
        await ws.send(
            encode_message(
                Hello(hub_version=__version__, protocol=SUPPORTED_PROTOCOL, nonce=hub_nonce)
            )
        )
        first = await ws.recv()
        if isinstance(first, bytes):
            await ws.close()
            return
        msg = json.loads(first)
        assert msg["type"] == "register"
        req = decode_message(first)
        assert isinstance(req, RegisterRequest)

        role = msg["role"]
        reg_id = msg["id"]

        def ack(ok: bool, **fields: Any) -> str:
            proof = hub_proof(self.token, req.nonce or "", hub_nonce)
            return encode_message(
                RegisterAck(
                    id=reg_id,
                    ok=ok,
                    protocol_version=PROTOCOL_VERSION,
                    package_version=__version__,
                    hub_proof="0" * 64 if self.wrong_hub_proof else proof,
                    **fields,
                )
            )

        refused = check_register(req, token=self.token, hub_nonce=hub_nonce)
        if refused is not None:
            await ws.send(
                encode_message(
                    RegisterAck(id=reg_id, ok=False, error=refused, package_version=__version__)
                )
            )
            await ws.close()
            return

        if self.reject_register:
            failure = Error(code=ErrorCode.LABEL_CONFLICT, message="test-induced failure")
            await ws.send(ack(False, error=failure))
            await ws.close()
            return

        instance_id: str | None = None
        if role == Role.WORKER.value:
            label = msg.get("label") or "fake-worker"
            pid = msg.get("pid") or 1234
            instance_id = f"worker-{label.lower()}-{pid}"
            self.workers[instance_id] = ws

        await ws.send(ack(True, instance_id=instance_id))

        try:
            async for raw in ws:
                if isinstance(raw, bytes):
                    continue
                data = json.loads(raw)
                await self._handle(ws, data)
        except ConnectionClosed:
            pass
        finally:
            # Worker 切断時は workers から除去
            for iid, wws in list(self.workers.items()):
                if wws is ws:
                    del self.workers[iid]

    async def _handle(self, ws: ServerConnection, data: dict[str, Any]) -> None:
        t = data["type"]
        if t == "list_instances":
            # instance_id は `worker-<label>-<pid>` 形式で登録されるので
            # 末尾から pid を復元する（テストが pid の違いで worker を区別できるように）
            def _parse(iid: str) -> dict[str, Any]:
                parts = iid.split("-")
                try:
                    pid_int = int(parts[-1])
                except (ValueError, IndexError):
                    pid_int = 1234
                return {
                    "instance_id": iid,
                    "label": parts[1] if len(parts) >= 2 else iid,
                    "pid": pid_int,
                    "project": self.projects.get(iid),
                    "state": "unresponsive" if iid in self.unresponsive else "active",
                }

            await ws.send(
                json.dumps(
                    {
                        "type": "list_instances_response",
                        "id": data["id"],
                        "instances": [_parse(iid) for iid in self.workers],
                        "rejected": self.rejected if data.get("include_rejected") else [],
                    }
                )
            )
            return

        if t == "request":
            self.received_requests.append(data)
            if self.time_out_requests:
                await asyncio.sleep(data["timeout_ms"] / 1000)
                await ws.send(
                    json.dumps(
                        {
                            "type": "response",
                            "id": data["id"],
                            "ok": False,
                            "error": {
                                "code": ErrorCode.INSTANCE_TIMEOUT.value,
                                "message": "QGIS did not reply in time",
                                "details": {"timeout_ms": data["timeout_ms"]},
                            },
                        }
                    )
                )
                return
            if self.drop_caller_on_request:
                await ws.close()
                return
            selector = data.get("instance")
            target_ws = self._pick_worker(selector)
            if target_ws is None:
                await ws.send(
                    json.dumps(
                        {
                            "type": "response",
                            "id": data["id"],
                            "ok": False,
                            "error": {
                                "code": ErrorCode.INSTANCE_NOT_FOUND.value,
                                "message": f"no worker for {selector!r}",
                                "details": {},
                            },
                        }
                    )
                )
                return
            self.inflight[data["id"]] = ws
            await target_ws.send(json.dumps(data))
            return

        if t == "response":
            origin = self.inflight.pop(data["id"], None)
            if origin is not None:
                await origin.send(json.dumps(data))
            return

        if t == "bye":
            # worker からの明示的 bye はそのまま close
            for iid, wws in list(self.workers.items()):
                if wws is ws:
                    del self.workers[iid]
            await ws.close()
            return

    def _pick_worker(self, selector: str | None) -> ServerConnection | None:
        if not self.workers:
            return None
        if selector is None:
            # 1 台のみなら自動選択、それ以外は None（ambiguous 代わりに not_found）
            if len(self.workers) == 1:
                return next(iter(self.workers.values()))
            return None
        # label / instance_id で探す（label は instance_id の 2 要素目）
        for iid, ws in self.workers.items():
            if iid == selector or iid.split("-")[1] == selector:
                return ws
        return None


@asynccontextmanager
async def fake_hub_server(
    port: int = 0,
    hub_file: Path | None = None,
    tls: SelfSignedIdentity | None = None,
) -> AsyncIterator[tuple[FakeHub, str]]:
    """偽の Hub を立て、本物と同じく Hub ファイルにアドレスと token を書く。

    その間 ``QPUPPETEER_HUB_FILE`` をそのファイルに向けるので、引数なしの
    ``AutomationClient``（gateway の中のものも）がこの Hub につなぐ。``hub_file``
    を省けば一時のファイルに書く（「あとから Hub が立つ」を再現したいテストは、
    先に決めた ``hub_file`` を渡す）。``tls`` を渡せばその証明書の TLS で待ち受け、
    ネットワーク用の Hub ファイル（pid 無し、tls の指紋あり）を書く。
    """
    hub = FakeHub()
    with tempfile.TemporaryDirectory() as tmp:
        if hub_file is None:
            hub_file = Path(tmp) / "hub.json"
        saved = os.environ.get(ENV_HUB_FILE)
        os.environ[ENV_HUB_FILE] = str(hub_file)
        try:
            ssl_context = None if tls is None else server_ssl_context(tls)
            async with serve(hub.handler, "127.0.0.1", port, ssl=ssl_context) as server:
                sock = next(iter(server.sockets))
                port = sock.getsockname()[1]
                write_hub_file(
                    hub_file,
                    HubFileInfo(
                        addresses=(f"127.0.0.1:{port}",),
                        token=hub.token,
                        tls=None if tls is None else _tls_entry(tls.fingerprint_sha256),
                    ),
                )
                scheme = "ws" if tls is None else "wss"
                yield hub, f"{scheme}://127.0.0.1:{port}"
        finally:
            if saved is None:
                os.environ.pop(ENV_HUB_FILE, None)
            else:
                os.environ[ENV_HUB_FILE] = saved


def _tls_entry(fingerprint: object) -> dict[str, object]:
    """Hub ファイルの ``tls``。"""
    return {"fingerprint_sha256": fingerprint}


def _closed_port() -> int:
    """誰も待っていないポート（取ってすぐ閉じる）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def signed_register(msg_id: str, hello: Hello, *, role: Role, **fields: Any) -> RegisterRequest:
    """``hello`` に proof で答える register（token は ``QPUPPETEER_HUB_FILE`` から読む）。"""
    from qgis_puppeteer.hub_file import read_hub_file, resolve_hub_file_path

    token = read_hub_file(resolve_hub_file_path()).token
    nonce = generate_nonce()
    return RegisterRequest(
        id=msg_id,
        role=role,
        protocol=SUPPORTED_PROTOCOL,
        package_version=__version__,
        nonce=nonce,
        proof=client_proof(token, hello.nonce, nonce),
        **fields,
    )


def _run(coro: Any) -> Any:
    """pytest から async テストを呼ぶユーティリティ。"""
    return asyncio.run(coro)


# ============================================================
# Fake Worker：別クライアントとして register し、request を echo する
# ============================================================


class _FakeWorker:
    """テスト用の最小 Worker クライアント。

    register(role=worker) して、届いた request を受けて想定の
    response を返す。背景タスクで動く。
    """

    def __init__(self, url: str, label: str = "w1", pid: int = 1234) -> None:
        self.url = url
        self.label = label
        self.pid = pid
        self._ws = None
        self._task: asyncio.Task[None] | None = None
        self.ready = asyncio.Event()
        # request を受けて返す response dict を構築するコールバック（差し替え可）
        self.responder: Callable[[dict[str, Any]], dict[str, Any]] | None = None

    async def start(self) -> None:
        from websockets.asyncio.client import connect

        self._ws = await connect(self.url, additional_headers={"Origin": "http://localhost"})
        hello = decode_message(await self._ws.recv())  # type: ignore[arg-type]
        assert isinstance(hello, Hello)
        await self._ws.send(
            encode_message(
                signed_register(
                    "worker-reg-1", hello, role=Role.WORKER, pid=self.pid, label=self.label
                )
            )
        )
        ack = json.loads(await self._ws.recv())
        assert ack["type"] == "register_ack"
        assert ack["ok"] is True
        self.ready.set()
        self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        assert self._ws is not None
        try:
            async for raw in self._ws:
                if isinstance(raw, bytes):
                    continue
                data = json.loads(raw)
                if data["type"] == "request":
                    resp = self._respond(data)
                    await self._ws.send(json.dumps(resp))
        except ConnectionClosed:
            pass

    def _respond(self, req: dict[str, Any]) -> dict[str, Any]:
        if self.responder is not None:
            return self.responder(req)
        # デフォルト：echo
        return {
            "type": "response",
            "id": req["id"],
            "ok": True,
            "result": {"echo": req.get("params", {}), "command": req["command"]},
        }

    async def stop(self) -> None:
        if self._ws is not None:
            await self._ws.close()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=1.0)
            except (asyncio.TimeoutError, Exception):
                self._task.cancel()


# ============================================================
# connect / register
# ============================================================


class TestConnect:
    def test_connect_and_close(self) -> None:
        async def inner() -> None:
            async with fake_hub_server() as (_, url), AutomationClient():
                pass  # register_ack まで届けば成功

        _run(inner())

    def test_connect_rejected_raises_register_error(self) -> None:
        async def inner() -> None:
            async with fake_hub_server() as (hub, url):
                hub.reject_register = True
                client = AutomationClient(register_timeout=2.0)
                with pytest.raises(RegisterError) as exc_info:
                    await client.connect()
                assert exc_info.value.error is not None
                assert exc_info.value.error.code == ErrorCode.LABEL_CONFLICT

        _run(inner())

    def test_hub_package_version_is_read_from_the_ack(self) -> None:
        async def inner() -> None:
            async with fake_hub_server() as (_, url), AutomationClient() as client:
                assert client.hub_package_version == __version__

        _run(inner())

    def test_token_can_be_given_directly(self) -> None:
        async def inner() -> None:
            async with fake_hub_server() as (hub, url):
                client = AutomationClient(
                    address=url.removeprefix("ws://"), token=hub.token, hub_file="missing.json"
                )
                await client.connect()
                await client.close()

        _run(inner())

    def test_a_wrong_token_is_refused_as_unauthorized(self) -> None:
        async def inner() -> None:
            async with fake_hub_server() as (_, url):
                client = AutomationClient(token="not-the-token", register_timeout=2.0)
                with pytest.raises(RegisterError) as exc_info:
                    await client.connect()
                assert exc_info.value.error is not None
                assert exc_info.value.error.code == ErrorCode.UNAUTHORIZED

        _run(inner())

    def test_a_hub_that_does_not_know_the_token_is_not_trusted(self) -> None:
        """hub_proof が合わない ack は、ok=True でも信用しない。"""

        async def inner() -> None:
            async with fake_hub_server() as (hub, url):
                hub.wrong_hub_proof = True
                client = AutomationClient(register_timeout=2.0)
                with pytest.raises(HubAuthError):
                    await client.connect()

        _run(inner())

    def test_an_address_alone_takes_the_token_from_the_hub_file(self) -> None:
        async def inner() -> None:
            async with fake_hub_server() as (_, url):
                address = url.removeprefix("ws://")
                async with AutomationClient(address=address) as client:
                    assert client.address == address

        _run(inner())

    def test_no_hub_file_raises_hub_file_error(self, tmp_path: Path) -> None:
        async def inner() -> None:
            client = AutomationClient(hub_file=tmp_path / "missing.json")
            with pytest.raises(HubFileError):
                await client.connect()

        _run(inner())

    def test_the_hub_file_addresses_are_tried_in_order(self) -> None:
        """先のアドレスで誰も待っていなければ、次のアドレスにつなぐ。"""

        async def inner() -> None:
            async with fake_hub_server() as (hub, url):
                dead = f"127.0.0.1:{_closed_port()}"
                live = url.removeprefix("ws://")
                hub_file = Path(os.environ[ENV_HUB_FILE])
                write_hub_file(hub_file, HubFileInfo(addresses=(dead, live), token=hub.token))
                async with AutomationClient() as client:
                    assert client.address == live

        _run(inner())

    def test_no_reachable_address_raises_the_last_error(self) -> None:
        async def inner() -> None:
            async with fake_hub_server() as (hub, _):
                dead = f"127.0.0.1:{_closed_port()}"
                hub_file = Path(os.environ[ENV_HUB_FILE])
                write_hub_file(hub_file, HubFileInfo(addresses=(dead,), token=hub.token))
                client = AutomationClient(connect_timeout=2.0)
                with pytest.raises(OSError):
                    await client.connect()
                assert client.address == dead

        _run(inner())

    def test_a_hub_file_without_addresses_is_refused(self, tmp_path: Path) -> None:
        async def inner() -> None:
            hub_file = tmp_path / "hub.json"
            write_hub_file(hub_file, HubFileInfo(addresses=(), token="t"))
            client = AutomationClient(hub_file=hub_file)
            with pytest.raises(ConnectionRefusedError):
                await client.connect()

        _run(inner())

    def test_a_server_that_does_not_say_hello_is_not_a_hub(self) -> None:
        async def silent(ws: ServerConnection) -> None:
            await ws.wait_closed()

        async def inner() -> None:
            async with serve(silent, "127.0.0.1", 0) as server:
                port = next(iter(server.sockets)).getsockname()[1]
                client = AutomationClient(
                    address=f"127.0.0.1:{port}", token="t", register_timeout=0.5
                )
                with pytest.raises(HubAuthError):
                    await client.connect()

        _run(inner())

    def test_a_server_whose_first_message_is_not_hello_is_not_a_hub(self) -> None:
        async def chatty(ws: ServerConnection) -> None:
            await ws.send(json.dumps({"type": "list_instances_response", "id": "x"}))
            await ws.wait_closed()

        async def inner() -> None:
            async with serve(chatty, "127.0.0.1", 0) as server:
                port = next(iter(server.sockets)).getsockname()[1]
                client = AutomationClient(
                    address=f"127.0.0.1:{port}", token="t", register_timeout=2.0
                )
                with pytest.raises(HubAuthError):
                    await client.connect()

        _run(inner())

    def test_call_before_connect_raises(self) -> None:
        async def inner() -> None:
            client = AutomationClient()
            with pytest.raises(RequestNotSentError):
                await client.call("cmd")

        _run(inner())


class TestConnectOverTls:
    """ネットワーク用の Hub ファイル（tls の指紋あり）なら wss でつなぎ、指紋を照合する。"""

    def test_a_network_hub_file_connects_over_wss(self) -> None:
        async def inner() -> None:
            async with (
                fake_hub_server(tls=tls_identity()) as (_, url),
                AutomationClient() as client,
            ):
                assert url.startswith("wss://")
                assert client.address == url.removeprefix("wss://")
                assert await client.list_instances() == []

        _run(inner())

    def test_another_certificate_is_refused_as_hub_auth_error(self) -> None:
        async def inner() -> None:
            async with fake_hub_server(tls=tls_identity()) as (hub, url):
                hub_file = Path(os.environ[ENV_HUB_FILE])
                write_hub_file(
                    hub_file,
                    HubFileInfo(
                        addresses=(url.removeprefix("wss://"),),
                        token=hub.token,
                        tls=_tls_entry(tls_identity(1).fingerprint_sha256),
                    ),
                )
                client = AutomationClient(register_timeout=2.0)
                with pytest.raises(HubAuthError, match="does not match"):
                    await client.connect()

        _run(inner())

    def test_a_mismatch_does_not_go_on_to_the_next_address(self) -> None:
        """合わない相手が出たことを知らせる（後ろのアドレスで黙って通さない）。"""

        async def inner() -> None:
            async with (
                fake_hub_server(tls=tls_identity()) as (hub, url),
                fake_hub_server() as (_, plain_url),
            ):
                hub_file = Path(os.environ[ENV_HUB_FILE])
                write_hub_file(
                    hub_file,
                    HubFileInfo(
                        addresses=(url.removeprefix("wss://"), plain_url.removeprefix("ws://")),
                        token=hub.token,
                        tls=_tls_entry(tls_identity(1).fingerprint_sha256),
                    ),
                )
                client = AutomationClient(hub_file=hub_file, register_timeout=2.0)
                with pytest.raises(HubAuthError):
                    await client.connect()
                assert client.address == url.removeprefix("wss://")

        _run(inner())

    def test_an_unusable_fingerprint_raises_hub_file_error(self, tmp_path: Path) -> None:
        async def inner() -> None:
            hub_file = tmp_path / "hub.json"
            write_hub_file(
                hub_file,
                HubFileInfo(addresses=("127.0.0.1:1",), token="t", tls=_tls_entry("AB:CD")),
            )
            client = AutomationClient(hub_file=hub_file)
            with pytest.raises(HubFileError, match="fingerprint_sha256"):
                await client.connect()

        _run(inner())

    def test_the_address_argument_keeps_the_files_tls(self) -> None:
        """address で宛先だけ変えても（VM の NAT の先など）、token と指紋はファイルから。"""

        async def inner() -> None:
            async with fake_hub_server(tls=tls_identity()) as (hub, url):
                live = url.removeprefix("wss://")
                hub_file = Path(os.environ[ENV_HUB_FILE])
                write_hub_file(
                    hub_file,
                    HubFileInfo(
                        addresses=("192.0.2.1:9",),
                        token=hub.token,
                        tls=_tls_entry(tls_identity().fingerprint_sha256),
                    ),
                )
                async with AutomationClient(address=live) as client:
                    assert client.address == live

        _run(inner())


class TestConnectionLoss:
    """送る前の切断と送ったあとの切断を分ける（送り直してよいのは前者だけ）。"""

    def test_after_the_hub_dropped_the_connection_a_call_is_not_sent(self) -> None:
        async def inner() -> None:
            async with fake_hub_server() as (hub, url):
                worker = _FakeWorker(url, label="alpha", pid=1)
                await worker.start()
                await worker.ready.wait()
                client = AutomationClient()
                await client.connect()
                try:
                    hub.drop_caller_on_request = True
                    with pytest.raises(NotConnectedError):
                        await client.call("first")
                    hub.drop_caller_on_request = False
                    # reader が切断に気づいたあとは、送る前に断る（届かない要求を
                    # 応答待ちの時間切れまで待たせない）
                    with pytest.raises(RequestNotSentError):
                        await client.call("second", timeout_ms=5_000)
                    assert [r["command"] for r in hub.received_requests] == ["first"]
                    # connect() で張り直せば、また送れる
                    await client.connect()
                    result = await client.call("third")
                    assert result["command"] == "third"
                finally:
                    await client.close()
                    await worker.stop()

        _run(inner())

    def test_a_drop_after_sending_is_not_reported_as_not_sent(self) -> None:
        """送ったあとで切れたら NotConnectedError そのもの（実行されたかもしれない）。"""

        async def inner() -> None:
            async with fake_hub_server() as (hub, url):
                worker = _FakeWorker(url, label="alpha", pid=1)
                await worker.start()
                await worker.ready.wait()
                hub.drop_caller_on_request = True
                try:
                    async with AutomationClient() as client:
                        with pytest.raises(NotConnectedError) as exc_info:
                            await client.call("cmd", timeout_ms=5_000)
                        assert not isinstance(exc_info.value, RequestNotSentError)
                        assert len(hub.received_requests) == 1
                        # なぜ切れたかを追えるよう、閉じた番号と理由が分かる
                        assert exc_info.value.close_code == 1000
                        assert "code 1000" in str(exc_info.value)
                        with pytest.raises(RequestNotSentError) as not_sent:
                            await client.call("next", timeout_ms=5_000)
                        assert not_sent.value.close_code == 1000
                finally:
                    await worker.stop()

        _run(inner())


# ============================================================
# list_instances
# ============================================================


class TestListInstances:
    def test_empty_list_when_no_workers(self) -> None:
        async def inner() -> None:
            async with (
                fake_hub_server() as (_, url),
                AutomationClient() as client,
            ):
                instances = await client.list_instances()
                assert instances == []

        _run(inner())

    def test_lists_registered_worker(self) -> None:
        async def inner() -> None:
            async with fake_hub_server() as (_, url):
                worker = _FakeWorker(url, label="alpha", pid=4321)
                await worker.start()
                await worker.ready.wait()

                try:
                    async with AutomationClient() as client:
                        instances = await client.list_instances()
                        assert len(instances) == 1
                        assert instances[0].instance_id == "worker-alpha-4321"
                        assert instances[0].state == "active"
                finally:
                    await worker.stop()

        _run(inner())

    def test_wait_for_instance_skips_unresponsive(self) -> None:
        """unresponsive な instance は「まだ使えない」ので wait は待ち続ける。"""

        async def inner() -> None:
            async with fake_hub_server() as (hub, url):
                worker = _FakeWorker(url, label="alpha", pid=4321)
                await worker.start()
                await worker.ready.wait()
                hub.unresponsive.add("worker-alpha-4321")

                try:
                    async with AutomationClient() as client:
                        # 一覧には出る
                        [info] = await client.list_instances()
                        assert info.state == "unresponsive"
                        # だが wait は満たさない
                        with pytest.raises(TimeoutError):
                            await client.wait_for_instance(
                                "alpha", timeout_s=0.4, poll_interval_s=0.05
                            )
                        # 応答が戻れば解決する
                        hub.unresponsive.clear()
                        found = await client.wait_for_instance(
                            "alpha", timeout_s=2.0, poll_interval_s=0.05
                        )
                        assert found.instance_id == "worker-alpha-4321"
                finally:
                    await worker.stop()

        _run(inner())

    def test_wait_for_ready_probes_a_round_trip(self) -> None:
        """一覧に載るだけでなく、往復が返って初めて ready。"""

        async def inner() -> None:
            async with fake_hub_server() as (hub, url):
                worker = _FakeWorker(url, label="alpha", pid=4321)
                await worker.start()
                await worker.ready.wait()
                try:
                    async with AutomationClient() as client:
                        info = await client.wait_for_ready(timeout_s=2.0, poll_interval_s=0.05)
                        assert info.instance_id == "worker-alpha-4321"
                        probes = [
                            r
                            for r in hub.received_requests
                            if r["command"] == "qgis_get_canvas_extent"
                        ]
                        assert len(probes) == 1
                        assert probes[0]["instance"] == "worker-alpha-4321"
                        # selector 指定でも同じ
                        info2 = await client.wait_for_ready(
                            "alpha", timeout_s=2.0, poll_interval_s=0.05
                        )
                        assert info2.instance_id == info.instance_id
                finally:
                    await worker.stop()

        _run(inner())

    def test_wait_for_ready_times_out_while_unresponsive(self) -> None:
        async def inner() -> None:
            async with fake_hub_server() as (hub, url):
                worker = _FakeWorker(url, label="alpha", pid=4321)
                await worker.start()
                await worker.ready.wait()
                hub.unresponsive.add("worker-alpha-4321")
                try:
                    async with AutomationClient() as client:
                        with pytest.raises(TimeoutError):
                            await client.wait_for_ready(timeout_s=0.4, poll_interval_s=0.05)
                        # unresponsive の間は probe を撃たない（ソケットに溜めない）
                        assert not [
                            r
                            for r in hub.received_requests
                            if r["command"] == "qgis_get_canvas_extent"
                        ]
                finally:
                    await worker.stop()

        _run(inner())

    def test_wait_for_ready_require_project_waits_for_the_load_to_finish(self) -> None:
        """ready（GUI が空いた）と「プロジェクトが読めた」は別。後者を待つ口。"""

        async def inner() -> None:
            async with fake_hub_server() as (hub, url):
                worker = _FakeWorker(url, label="alpha", pid=4321)
                await worker.start()
                await worker.ready.wait()
                try:
                    async with AutomationClient() as client:
                        # GUI は空いている（probe は通る）が project はまだ無い
                        with pytest.raises(TimeoutError) as ei:
                            await client.wait_for_ready(
                                timeout_s=0.4, poll_interval_s=0.05, require_project=True
                            )
                        assert "require_project" in str(ei.value)
                        # project 無しなら probe すら撃たない
                        assert not [
                            r
                            for r in hub.received_requests
                            if r["command"] == "qgis_get_canvas_extent"
                        ]
                        # 読み込み完了（update_info 相当）→ 満たされる
                        hub.projects["worker-alpha-4321"] = "D:/work/city.qgz"
                        info = await client.wait_for_ready(
                            timeout_s=2.0, poll_interval_s=0.05, require_project=True
                        )
                        assert info.project == "D:/work/city.qgz"
                finally:
                    await worker.stop()

        _run(inner())

    def test_wait_for_ready_without_selector_refuses_ambiguity(self) -> None:
        async def inner() -> None:
            async with fake_hub_server() as (_, url):
                w1 = _FakeWorker(url, label="a", pid=1)
                w2 = _FakeWorker(url, label="b", pid=2)
                await w1.start()
                await w1.ready.wait()
                await w2.start()
                await w2.ready.wait()
                try:
                    async with AutomationClient() as client:
                        with pytest.raises(RequestError) as ei:
                            await client.wait_for_ready(timeout_s=1.0)
                        assert ei.value.code is ErrorCode.INSTANCE_AMBIGUOUS
                        assert (
                            await client.wait_for_ready("b", timeout_s=2.0)
                        ).instance_id == "worker-b-2"
                finally:
                    await w1.stop()
                    await w2.stop()

        _run(inner())


# ============================================================
# call（request / response の往復）
# ============================================================


class TestCall:
    def test_call_roundtrip_default_selector(self) -> None:
        async def inner() -> None:
            async with fake_hub_server() as (_, url):
                worker = _FakeWorker(url, label="solo", pid=1111)
                await worker.start()

                try:
                    async with AutomationClient() as client:
                        result = await client.call("qgis_list_layers", {"x": 1}, timeout_ms=5_000)
                        assert result == {
                            "echo": {"x": 1},
                            "command": "qgis_list_layers",
                        }
                finally:
                    await worker.stop()

        _run(inner())

    def test_call_with_selector_routes_correctly(self) -> None:
        async def inner() -> None:
            async with fake_hub_server() as (hub, url):
                w1 = _FakeWorker(url, label="alpha", pid=1)
                w2 = _FakeWorker(url, label="beta", pid=2)
                await w1.start()
                await w2.start()

                w1.responder = lambda req: {
                    "type": "response",
                    "id": req["id"],
                    "ok": True,
                    "result": "from-alpha",
                }
                w2.responder = lambda req: {
                    "type": "response",
                    "id": req["id"],
                    "ok": True,
                    "result": "from-beta",
                }

                try:
                    async with AutomationClient() as client:
                        r1 = await client.call("cmd", instance="alpha")
                        r2 = await client.call("cmd", instance="beta")
                        assert r1 == "from-alpha"
                        assert r2 == "from-beta"
                        # Hub が受信したリクエストの selector を確認
                        selectors = [r["instance"] for r in hub.received_requests]
                        assert selectors == ["alpha", "beta"]
                finally:
                    await w1.stop()
                    await w2.stop()

        _run(inner())

    def test_call_instance_not_found_raises_request_error(self) -> None:
        async def inner() -> None:
            async with (
                fake_hub_server() as (_, url),
                AutomationClient() as client,
            ):
                with pytest.raises(RequestError) as exc_info:
                    await client.call("cmd", instance="nonexistent")
                assert exc_info.value.code == ErrorCode.INSTANCE_NOT_FOUND

        _run(inner())

    def test_call_worker_error_propagates(self) -> None:
        async def inner() -> None:
            async with fake_hub_server() as (_, url):
                worker = _FakeWorker(url, label="bad", pid=9)
                await worker.start()
                worker.responder = lambda req: {
                    "type": "response",
                    "id": req["id"],
                    "ok": False,
                    "error": {
                        "code": ErrorCode.WORKER_EXECUTION_ERROR.value,
                        "message": "boom",
                        "details": {"detail": "trace"},
                    },
                }

                try:
                    async with AutomationClient() as client:
                        with pytest.raises(RequestError) as exc_info:
                            await client.call("cmd")
                        assert exc_info.value.code == ErrorCode.WORKER_EXECUTION_ERROR
                        assert exc_info.value.details == {"detail": "trace"}
                finally:
                    await worker.stop()

        _run(inner())

    def test_concurrent_calls_are_multiplexed(self) -> None:
        """複数 call を並行起動し、id ごとに正しく対応付けられることを確認。"""

        async def inner() -> None:
            async with fake_hub_server() as (_, url):
                worker = _FakeWorker(url, label="m", pid=5)
                await worker.start()
                try:
                    async with AutomationClient() as client:
                        results = await asyncio.gather(
                            client.call("c1", {"n": 1}),
                            client.call("c2", {"n": 2}),
                            client.call("c3", {"n": 3}),
                        )
                        assert [r["echo"]["n"] for r in results] == [1, 2, 3]
                finally:
                    await worker.stop()

        _run(inner())

    def test_call_sends_its_timeout_to_the_hub(self) -> None:
        """timeout_ms を省いても request_timeout を Hub に渡す（Hub が時間切れを判定する）。"""

        async def inner() -> None:
            async with fake_hub_server() as (hub, url):
                worker = _FakeWorker(url, label="solo", pid=1111)
                await worker.start()
                try:
                    async with AutomationClient(request_timeout=2.5) as client:
                        await client.call("cmd")
                        await client.call("cmd", timeout_ms=700)
                finally:
                    await worker.stop()
                assert [r["timeout_ms"] for r in hub.received_requests] == [2500, 700]

        _run(inner())

    def test_the_hubs_instance_timeout_reaches_the_caller(self) -> None:
        """Hub が timeout_ms ちょうどに返す instance_timeout を、待ち切れずに捨てない。"""

        async def inner() -> None:
            async with fake_hub_server() as (hub, url):
                hub.time_out_requests = True
                worker = _FakeWorker(url, label="slow", pid=7)
                await worker.start()
                try:
                    async with AutomationClient() as client:
                        with pytest.raises(RequestError) as excinfo:
                            await client.call("cmd", timeout_ms=200)
                    assert excinfo.value.code == ErrorCode.INSTANCE_TIMEOUT
                finally:
                    await worker.stop()

        _run(inner())

    def test_call_timeout(self) -> None:
        """Hub も返事をしないときは timeout_ms に猶予を足したところで諦める。"""

        async def inner() -> None:
            async with fake_hub_server() as (_, url):
                worker = _FakeWorker(url, label="slow", pid=7)
                await worker.start()
                # 応答を返さないレスポンダ
                worker.responder = lambda req: {
                    "type": "response",
                    "id": "never-matches-original",
                    "ok": True,
                    "result": None,
                }

                try:
                    async with AutomationClient() as client:
                        with pytest.raises(asyncio.TimeoutError):
                            await client.call("cmd", timeout_ms=200)
                finally:
                    await worker.stop()

        _run(inner())
