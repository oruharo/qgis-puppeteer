"""Hub：register の前の相手（token を知らないかもしれない）に使わせる量の上限。

手元だけの Hub でも、同じ機械の別の利用者やブラウザのページがつなぎに来られる。
Qt は ``_fake_qt`` の代わり。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
from qgis_puppeteer.protocol import Request, Role

from tests.core._fake_qt import QTimer
from tests.core.test_hub_connection_rules import _hub, _Peer, hub_module

LIMIT = hub_module.MAX_UNREGISTERED_MESSAGE_BYTES
MOST = hub_module.MAX_UNREGISTERED_CONNECTIONS


@pytest.fixture(autouse=True)
def _fresh_qt() -> Iterator[None]:
    QTimer.shots = []
    yield


def test_only_a_registered_peer_may_send_large_messages() -> None:
    hub, _clock = _hub()
    qgis = _Peer(hub)
    assert qgis.ws.max_incoming == LIMIT
    qgis.register(pid=1, label="main")
    assert qgis.ws.max_incoming == qgis.ws.maxIncomingMessageSize()

    client = _Peer(hub)
    client.register(Role.AUTOMATION_CLIENT)
    client.send(Request(id="q", command="x", params={"code": "x" * LIMIT * 2}, instance="main"))
    assert qgis.last()["id"] == "q"


@pytest.mark.parametrize("remote", [False, True])
def test_a_refused_register_does_not_lift_the_limit(remote: bool) -> None:
    hub, _clock = _hub(remote=True)
    peer = _Peer(hub, remote=remote)
    peer._token = "wrong"
    assert peer.register(pid=1)["ok"] is False
    assert peer.ws.max_incoming == LIMIT
    assert peer.ws.closed


def test_a_large_first_message_is_refused_without_the_qt_limit(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Qt 5.15 より前には、接続に大きさの上限を付ける方法が無い。"""
    monkeypatch.setattr(hub_module, "_limit_incoming", lambda _ws, _limit: None)
    hub, _clock = _hub()
    peer = _Peer(hub)
    with caplog.at_level(logging.DEBUG):
        peer.send(json.dumps({"type": "request", "id": "1", "command": "x" * LIMIT}))
    assert peer.ws.closed
    assert len(peer.ws.sent) == 1, "nothing after the hello"
    assert len(caplog.text) < 2_000


@pytest.mark.parametrize(
    "message",
    [
        {"type": "x" * 60_000, "id": "1"},
        {"type": ["x" * 60_000], "id": "1"},
        {"type": "register", "id": "1", "role": "r" * 60_000},
        {"type": "register", "id": "1", "role": "worker", "protocol": "p" * 60_000},
    ],
    ids=["type", "type-list", "role", "protocol"],
)
def test_what_the_peer_wrote_is_cut_short_in_the_log(
    message: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    hub, _clock = _hub()
    peer = _Peer(hub)
    with caplog.at_level(logging.DEBUG):
        peer.send(json.dumps(message))
    assert peer.ws.closed
    assert len(caplog.text) < 2_000


def test_a_long_origin_is_cut_short_in_the_log(caplog: pytest.LogCaptureFixture) -> None:
    class _Authenticator:
        allowed = True

        def origin(self) -> str:
            return "http://evil.example/\n" + "x" * 60_000

        def setAllowed(self, allowed: bool) -> None:  # noqa: N802 - Qt の名前
            self.allowed = allowed

    hub, _clock = _hub()
    authenticator = _Authenticator()
    with caplog.at_level(logging.DEBUG):
        hub._on_origin_auth(authenticator)
    assert authenticator.allowed is False
    assert len(caplog.text) < 2_000
    assert len(caplog.text.splitlines()) == 1


def test_messages_after_a_refusal_are_not_read(caplog: pytest.LogCaptureFixture) -> None:
    """閉じ終わるまでに届いた分で、ログと返事を増やさせない。"""
    hub, _clock = _hub()
    peer = _Peer(hub)
    peer.send('{"type": "nonsense", "id": "1"}')
    answered = len(peer.ws.sent)
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        for _ in range(100):
            peer.send('{"type": "nonsense", "id": "1"}')
        peer.register(pid=1, label="main")
    assert len(peer.ws.sent) == answered
    assert caplog.text == ""
    assert hub._state.list_instances() == []
    peer.drop()
    assert hub._connections == {}


@pytest.mark.parametrize("remote", [False, True])
def test_the_oldest_silent_connection_makes_room(remote: bool) -> None:
    hub, _clock = _hub(remote=True)
    qgis = _Peer(hub)
    qgis.register(pid=1, label="main")
    other_side = _Peer(hub, remote=not remote)
    silent = [_Peer(hub, remote=remote) for _ in range(MOST)]
    assert not any(p.ws.closed for p in silent)

    newcomer = _Peer(hub, remote=remote)
    assert [bool(p.ws.closed) for p in silent] == [True] + [False] * (MOST - 1)
    assert newcomer.register(Role.AUTOMATION_CLIENT)["ok"] is True
    # 登録した接続と、もう一方の側の接続は数えないし、切らない
    assert not qgis.ws.closed
    assert not other_side.ws.closed
    _Peer(hub, remote=remote)
    assert not silent[1].ws.closed, "a registered connection no longer counts"


def test_many_registered_connections_are_allowed() -> None:
    hub, _clock = _hub()
    peers = []
    for n in range(MOST * 2):
        peer = _Peer(hub)
        assert peer.register(pid=n + 1, label=f"q{n}x")["ok"] is True
        peers.append(peer)
    assert not any(p.ws.closed for p in peers)
