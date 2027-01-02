"""HubState：つなぎ直した QGIS が instance_id を引き継ぐ条件（ADR-0005 D2）。"""

from __future__ import annotations

from typing import Any

import pytest
from qgis_puppeteer.hub_state import (
    EVICTED_INSTANCES_MAX,
    HEARTBEAT_TIMEOUT_SECONDS,
    UNRESPONSIVE_CLOSE_SECONDS,
    HubState,
)
from qgis_puppeteer.protocol import RegisterRequest, Role


class _Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def _req(**fields: Any) -> RegisterRequest:
    return RegisterRequest(id="x", role=Role.WORKER, **{"pid": 12345, **fields})


def test_an_unnamed_qgis_keeps_its_id_after_opening_a_project() -> None:
    """自動の label は開いたプロジェクトで変わる。同じ QGIS かどうかとは関係が無い。"""
    state = HubState(clock=_Clock())
    first = state.register_worker("1", _req())
    state.update_worker_project("1", "C:/work/foo.qgz")
    state.disconnect_worker("1")
    again = state.register_worker(
        "2", _req(project="C:/work/foo.qgz", previous_instance_id=first.instance_id)
    )
    assert (again.resumed, again.instance_id) == (True, first.instance_id)
    assert again.assigned_label == first.assigned_label


def test_a_resumed_qgis_has_the_project_it_opened_while_away() -> None:
    state = HubState(clock=_Clock())
    first = state.register_worker("1", _req(label="A", project="old.qgz"))
    state.disconnect_worker("1")
    state.register_worker(
        "2", _req(label="A", project="new.qgz", previous_instance_id=first.instance_id)
    )
    assert [i.project for i in state.list_instances()] == ["new.qgz"]


def test_a_suffixed_qgis_keeps_its_id_and_label() -> None:
    state = HubState(clock=_Clock())
    state.register_worker("1", _req(label="A"))
    second = state.register_worker("2", _req(label="A", conflict_policy="suffix"))
    state.disconnect_worker("2")
    again = state.register_worker(
        "3", _req(label="A", conflict_policy="suffix", previous_instance_id=second.instance_id)
    )
    assert (again.resumed, again.instance_id) == (True, second.instance_id)
    assert again.assigned_label == second.assigned_label == "A (2)"


@pytest.mark.parametrize("first_label", [None, "A"])
def test_another_explicit_label_is_another_role(first_label: str | None) -> None:
    state = HubState(clock=_Clock())
    first = state.register_worker("1", _req(label=first_label))
    state.disconnect_worker("1")
    again = state.register_worker("2", _req(label="B", previous_instance_id=first.instance_id))
    assert again.resumed is False
    assert again.instance_id != first.instance_id


def test_a_qgis_that_reconnects_during_its_own_probe_keeps_its_id() -> None:
    """つなぎ直しが前の接続の切断より先に届いても、同じ QGIS と分かる。"""
    state = HubState(clock=_Clock())
    first = state.register_worker("1", _req(label="A"))
    assert state.register_worker(
        "2", _req(label="A", previous_instance_id=first.instance_id)
    ).pending
    state.disconnect_worker("1")
    final = state.finalize_pending_registration("2")
    assert final is not None
    assert (final.resumed, final.instance_id) == (True, first.instance_id)


def test_a_qgis_that_came_back_after_a_long_silence_is_not_closed_again() -> None:
    clock = _Clock()
    state = HubState(clock=clock)
    first = state.register_worker("1", _req(label="A"))
    clock.now += HEARTBEAT_TIMEOUT_SECONDS
    state.sweep_unresponsive()
    clock.now += UNRESPONSIVE_CLOSE_SECONDS
    assert state.sweep_unresponsive_expired() == ["1"]
    clock.now += 1.0
    assert state.register_worker(
        "2", _req(label="A", previous_instance_id=first.instance_id)
    ).resumed
    assert state.sweep_unresponsive_expired() == []
    assert [i.state for i in state.list_instances()] == ["active"]


def test_only_the_latest_evictions_are_remembered() -> None:
    state = HubState(clock=_Clock())
    ids: list[str | None] = []
    for n in range(EVICTED_INSTANCES_MAX + 2):
        outcome = state.register_worker(str(n), _req(label="A", conflict_policy="takeover"))
        ids.append(outcome.instance_id)
    assert state.register_worker("old", _req(label="B", previous_instance_id=ids[0])).ok
    assert not state.register_worker("new", _req(label="C", previous_instance_id=ids[-2])).ok
