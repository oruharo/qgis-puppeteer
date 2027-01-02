"""``unresponsive`` の印は、QGIS から何か届けば外れる（pong を待たない）。"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from qgis_puppeteer.hub_state import HEARTBEAT_TIMEOUT_SECONDS, UNRESPONSIVE_CLOSE_SECONDS
from qgis_puppeteer.protocol import (
    ListInstancesRequest,
    Request,
    Response,
    Role,
    UpdateInfo,
)

from tests.core.test_hub_connection_rules import _Clock, _end_probe, _hub, _listed, _Peer

OLD, NEW = "2026-01-01T00:00:00+00:00", "2026-01-01T01:00:00+00:00"


def _busy(**fields: Any) -> tuple[Any, _Clock, _Peer, str]:
    """20 秒以上応答していない QGIS。"""
    hub, clock = _hub()
    qgis = _Peer(hub)
    instance_id = qgis.register(pid=1, label="main", started_at=OLD, **fields)["instance_id"]
    clock.now += HEARTBEAT_TIMEOUT_SECONDS
    hub._on_sweep()
    assert _listed(hub) == [("main", 1, "unresponsive")]
    return hub, clock, qgis, instance_id


def test_the_answer_of_a_long_operation_ends_it(caplog: pytest.LogCaptureFixture) -> None:
    hub, clock = _hub()
    qgis, client = _Peer(hub), _Peer(hub)
    qgis.register(pid=1, label="main")
    client.register(Role.AUTOMATION_CLIENT)
    client.send(Request(id="q", command="x", timeout_ms=60_000))
    clock.now += HEARTBEAT_TIMEOUT_SECONDS
    hub._on_sweep()
    with caplog.at_level(logging.INFO):
        qgis.send(Response(id="q", ok=True, result=1))
        assert client.last()["ok"]
        client.send(ListInstancesRequest(id="l"))
        assert client.last()["instances"][0]["state"] == "active"
        qgis.ws.pong.emit(0, b"")  # あとから届く pong で、もう一度は知らせない
    assert caplog.text.count("is responding again") == 1


@pytest.mark.parametrize("what", ["update_info", "undecodable"])
def test_any_message_counts(what: str) -> None:
    hub, _clock, qgis, _id = _busy()
    qgis.send(
        UpdateInfo(id="u", instance_id="w", project="a.qgz") if what == "update_info" else "{"
    )
    assert _listed(hub) == [("main", 1, "active")]


def test_it_is_marked_again_when_it_stops_again() -> None:
    hub, clock, qgis, _id = _busy()
    qgis.send(UpdateInfo(id="u", instance_id="w", project="a.qgz"))
    clock.now += HEARTBEAT_TIMEOUT_SECONDS - 1
    hub._on_sweep()
    assert _listed(hub) == [("main", 1, "active")]
    clock.now += 1
    hub._on_sweep()
    assert _listed(hub) == [("main", 1, "unresponsive")]


def test_a_message_does_not_bring_back_a_qgis_the_hub_gave_up() -> None:
    """Hub が切ると決めたあとで届いた分。grace のまま、つなぎ直しを待つ。"""
    hub, clock, qgis, _id = _busy()
    clock.now += UNRESPONSIVE_CLOSE_SECONDS
    hub._state.sweep_unresponsive_expired()
    qgis.send(UpdateInfo(id="u", instance_id="w", project="a.qgz"))
    assert _listed(hub) == [("main", 1, "disconnected")]


@pytest.mark.parametrize("speaks", [False, True])
@pytest.mark.parametrize("policy", ["reject", "suffix", "takeover"])
def test_who_holds_the_label_does_not_depend_on_it(policy: str, speaks: bool) -> None:
    """持ち主は、つながっているか・どちらが後に起動したかで決まる。応答の有無では決まらない。"""
    hub, clock, qgis, _id = _busy()
    other = _Peer(hub)
    other.register(pid=2, label="main", started_at=NEW, conflict_policy=policy)
    if speaks:
        qgis.send(UpdateInfo(id="u", instance_id="w", project="a.qgz"))
    _end_probe(clock)
    ack = other.last()
    labels = {(label, pid) for label, pid, _state in _listed(hub)}
    assert ack["ok"] is (policy != "reject")
    assert (
        labels
        == {
            "reject": {("main", 1)},
            "suffix": {("main", 1), ("main (2)", 2)},
            "takeover": {("main", 2)},
        }[policy]
    )
    # 外されたあとで何か届いても、戻らない
    qgis.send(UpdateInfo(id="u2", instance_id="w", project="b.qgz"))
    assert {(label, pid) for label, pid, _state in _listed(hub)} == labels


def test_the_old_connection_of_a_reconnected_qgis_does_not_count() -> None:
    hub, clock, qgis, instance_id = _busy()
    again = _Peer(hub)
    again.register(pid=1, label="main", started_at=OLD, previous_instance_id=instance_id)
    _end_probe(clock)
    assert again.last()["instance_id"] == instance_id
    clock.now += HEARTBEAT_TIMEOUT_SECONDS
    hub._on_sweep()
    qgis.send(UpdateInfo(id="u", instance_id="w", project="late.qgz"))  # 前の接続に残っていた分
    assert _listed(hub) == [("main", 1, "unresponsive")]
