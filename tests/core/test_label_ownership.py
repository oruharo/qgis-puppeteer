"""HubState：同じ label を、誰が持つか（ADR-0005 D4）。

- 持ち主は、その label で登録していて、つながっているか grace 中の QGIS
- 初めて登録する QGIS は、切れている持ち主に代わる。つながっている持ち主には、takeover の
  ときだけ代わる
- つなぎ直した QGIS が代われるのは、自分より先に起動した持ち主だけ
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest
from qgis_puppeteer.hub_state import (
    GRACE_SECONDS,
    HEARTBEAT_TIMEOUT_SECONDS,
    LABEL_MAX_LENGTH,
    UNRESPONSIVE_CLOSE_SECONDS,
    HubState,
    RegisterOutcome,
    validate_label,
)
from qgis_puppeteer.protocol import RegisterRequest, Role

EARLY = "2027-01-01T09:00:00.000000+00:00"
LATE = "2027-01-01T10:00:00.000000+00:00"

REFUSED = "evicted_by_takeover"
CONFLICT = "label_conflict"


class _Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Hub:
    """HubState と、そこへ 1 本ずつつなぐ QGIS。"""

    def __init__(self) -> None:
        self.clock = _Clock()
        self.state = HubState(clock=self.clock)
        self._conns = itertools.count(1)
        self.conn = ""

    def register(self, **fields: Any) -> RegisterOutcome:
        """登録する。持ち主が切れるかを見る間があれば、切れないまま過ぎさせる。"""
        self.conn = str(next(self._conns))
        fields = {"label": "main", **fields}
        outcome = self.state.register_worker(
            self.conn, RegisterRequest(id="r", role=Role.WORKER, **fields)
        )
        if outcome.pending:
            final = self.state.finalize_pending_registration(self.conn)
            assert final is not None
            return final
        return outcome

    def put_in(self, conn: str, condition: str) -> None:
        """登録した QGIS を、``condition`` の状態にする。"""
        if condition == "busy":
            self.clock.now += HEARTBEAT_TIMEOUT_SECONDS
            self.state.sweep_unresponsive()
        elif condition == "in grace":
            self.state.disconnect_worker(conn)
        elif condition == "gone":
            self.state.bye_worker(conn)

    def pids(self) -> dict[str, int]:
        return {i.label: i.pid for i in self.state.list_instances()}


def _result(outcome: RegisterOutcome) -> str | None:
    """断られたならエラーコード、登録できたなら付いた label。"""
    if outcome.ok:
        return outcome.assigned_label
    return None if outcome.error is None else str(getattr(outcome.error.code, "value", ""))


# つなぎ直した QGIS（pid 1）と、いない間に label を持った QGIS（pid 2）。
# (pid 1 の起動が先か後か, policy) → 持ち主の状態ごとの結果
RECONNECTING: dict[tuple[str, str | None], dict[str, str]] = {
    ("older", "takeover"): {
        "active": REFUSED,
        "busy": REFUSED,
        "in grace": REFUSED,
        "gone": "main",
    },
    ("older", None): {
        "active": CONFLICT,
        "busy": CONFLICT,
        "in grace": REFUSED,
        "gone": "main",
    },
    ("older", "suffix"): {
        "active": "main (2)",
        "busy": "main (2)",
        "in grace": "main (2)",
        "gone": "main",
    },
    ("newer", "takeover"): {
        "active": "main",
        "busy": "main",
        "in grace": "main",
        "gone": "main",
    },
    ("newer", None): {
        "active": CONFLICT,
        "busy": CONFLICT,
        "in grace": "main",
        "gone": "main",
    },
    ("newer", "suffix"): {
        "active": "main (2)",
        "busy": "main (2)",
        "in grace": "main",
        "gone": "main",
    },
    # 旧プラグインは started_at を送らない
    ("unknown", "takeover"): {
        "active": REFUSED,
        "busy": REFUSED,
        "in grace": "main",
        "gone": "main",
    },
    ("unknown", None): {
        "active": CONFLICT,
        "busy": CONFLICT,
        "in grace": "main",
        "gone": "main",
    },
    ("unknown", "suffix"): {
        "active": "main (2)",
        "busy": "main (2)",
        "in grace": "main",
        "gone": "main",
    },
}
STARTED = {"older": (EARLY, LATE), "newer": (LATE, EARLY), "unknown": (None, None)}


@pytest.mark.parametrize("hub_restarted", [False, True], ids=["same Hub", "new Hub"])
@pytest.mark.parametrize("away_s", [1.0, GRACE_SECONDS], ids=["in grace", "after grace"])
@pytest.mark.parametrize(
    ("age", "policy", "condition", "expected"),
    [
        (*key, condition, want)
        for key, row in RECONNECTING.items()
        for condition, want in row.items()
    ],
)
def test_a_qgis_that_reconnects(
    age: str,
    policy: str | None,
    condition: str,
    expected: str,
    away_s: float,
    hub_restarted: bool,
) -> None:
    mine, theirs = STARTED[age]
    hub = _Hub()
    first = hub.register(pid=1, started_at=mine, conflict_policy=policy)
    hub.state.disconnect_worker(hub.conn)
    hub.clock.now += away_s
    hub.state.sweep_expired()
    if hub_restarted:
        hub = _Hub()
    holder = hub.register(pid=2, started_at=theirs)
    assert holder.ok
    hub.put_in(hub.conn, condition)

    back = hub.register(
        pid=1,
        started_at=mine,
        conflict_policy=policy,
        previous_instance_id=first.instance_id,
    )
    assert _result(back) == expected
    if expected == "main":
        assert hub.pids() == {"main": 1}
    elif condition in ("active", "busy"):
        assert hub.pids()["main"] == 2, "the holder must not lose its label"
    if expected in (REFUSED, CONFLICT, "main (2)") and condition == "in grace":
        # 瞬断しただけの持ち主は、そのまま戻ってこられる
        again = hub.register(pid=2, started_at=theirs, previous_instance_id=holder.instance_id)
        assert (again.resumed, again.assigned_label) == (True, "main")


@pytest.mark.parametrize(
    ("policy", "condition", "expected"),
    [
        ("takeover", "active", "main"),
        ("takeover", "busy", "main"),
        ("takeover", "in grace", "main"),
        ("takeover", "gone", "main"),
        (None, "active", CONFLICT),
        (None, "busy", CONFLICT),
        (None, "in grace", "main"),
        (None, "gone", "main"),
        ("suffix", "active", "main (2)"),
        ("suffix", "busy", "main (2)"),
        ("suffix", "in grace", "main"),
        ("suffix", "gone", "main"),
    ],
)
# 起動の順は、初めての登録では見ない（時計のずれた別の機械から起こしても引き継げる）
@pytest.mark.parametrize("started_at", [None, EARLY])
def test_a_qgis_that_registers_for_the_first_time(
    policy: str | None, condition: str, expected: str, started_at: str | None
) -> None:
    hub = _Hub()
    hub.register(pid=1, started_at=LATE)
    hub.put_in(hub.conn, condition)
    new = hub.register(pid=2, started_at=started_at, conflict_policy=policy)
    assert _result(new) == expected


@pytest.mark.parametrize("away_s", [30.0, 90.0])
def test_a_qgis_that_wakes_up_cannot_take_its_label_back(away_s: float) -> None:
    """長く塞がって Hub に切られた QGIS の代わりに起こした方を、外さない。"""
    hub = _Hub()
    old = hub.register(pid=1, started_at=EARLY, conflict_policy="takeover")
    hub.clock.now += HEARTBEAT_TIMEOUT_SECONDS
    hub.state.sweep_unresponsive()
    hub.clock.now += UNRESPONSIVE_CLOSE_SECONDS
    assert hub.state.sweep_unresponsive_expired()
    hub.clock.now += away_s
    hub.state.sweep_expired()
    assert hub.register(pid=2, started_at=LATE, conflict_policy="takeover").ok
    back = hub.register(
        pid=1, started_at=EARLY, conflict_policy="takeover", previous_instance_id=old.instance_id
    )
    assert _result(back) == REFUSED
    assert hub.pids() == {"main": 2}


@pytest.mark.parametrize("order", [(1, 2), (2, 1), (1, 2, 1), (2, 1, 2)])
def test_after_the_hub_restarts_the_later_qgis_holds_the_label(order: tuple[int, ...]) -> None:
    """どちらが先につなぎ直しても同じ。奪い合いにならない。"""
    hub = _Hub()
    started = {1: EARLY, 2: LATE}
    for pid in order:
        hub.register(
            pid=pid,
            started_at=started[pid],
            conflict_policy="takeover",
            previous_instance_id=f"w-old-{pid}",
        )
    assert hub.pids() == {"main": 2}


def test_a_taken_over_qgis_stays_out_even_when_the_label_is_free() -> None:
    hub = _Hub()
    old = hub.register(pid=1, started_at=EARLY)
    hub.register(pid=2, started_at=LATE, conflict_policy="takeover")
    hub.state.bye_worker(hub.conn)
    back = hub.register(pid=1, started_at=EARLY, previous_instance_id=old.instance_id)
    assert _result(back) == REFUSED


class TestTheSameQgis:
    """前の接続がまだ残って見えても、自分の label を自分と取り合わない。"""

    @pytest.mark.parametrize("policy", [None, "takeover", "suffix"])
    @pytest.mark.parametrize("label", ["main", None])
    def test_a_connection_that_never_closed_is_replaced(
        self, policy: str | None, label: str | None
    ) -> None:
        hub = _Hub()
        first = hub.register(pid=1, label=label, started_at=EARLY, conflict_policy=policy)
        old_conn = hub.conn
        back = hub.register(
            pid=1,
            label=label,
            started_at=EARLY,
            conflict_policy=policy,
            project="opened-meanwhile.qgz",
            previous_instance_id=first.instance_id,
        )
        assert (back.ok, back.resumed, back.instance_id) == (True, True, first.instance_id)
        assert back.assigned_label == first.assigned_label
        assert back.stale_conn_ids == (old_conn,)
        # 古い接続の切断があとから届いても、登録はなくならない
        hub.state.disconnect_worker(old_conn)
        assert [(i.pid, i.state) for i in hub.state.list_instances()] == [(1, "active")]

    @pytest.mark.parametrize("dropped", [False, True])
    def test_a_lost_register_ack_does_not_lock_it_out(self, dropped: bool) -> None:
        """登録は済んだのに返事が届かずに切れた。Worker は新しい id を知らない。"""
        hub = _Hub()
        unseen = hub.register(pid=1, started_at=EARLY, previous_instance_id="w-from-another-hub")
        if dropped:
            hub.state.disconnect_worker(hub.conn)
        back = hub.register(pid=1, started_at=EARLY, previous_instance_id="w-from-another-hub")
        assert (back.ok, back.instance_id) == (True, unseen.instance_id)

    def test_another_process_with_the_same_start_time_is_not_the_same(self) -> None:
        hub = _Hub()
        hub.register(pid=1, started_at=EARLY)
        assert _result(hub.register(pid=2, started_at=EARLY)) == CONFLICT

    @pytest.mark.parametrize("started_at", ["yesterday", "2027-01-01T09:00:00", 5, ""])
    def test_an_unreadable_start_time_is_unknown(self, started_at: Any) -> None:
        hub = _Hub()
        hub.register(pid=1, started_at=started_at)
        back = hub.register(
            pid=1, started_at=started_at, conflict_policy="takeover", previous_instance_id="w-x"
        )
        assert _result(back) == REFUSED


class TestAutomaticLabels:
    """自動の label は人が付けた名前ではないので、断りも奪いもしない。"""

    @pytest.mark.parametrize("policy", [None, "takeover", "suffix"])
    @pytest.mark.parametrize("condition", ["active", "busy", "in grace"])
    def test_the_same_automatic_label_gets_a_number(
        self, policy: str | None, condition: str
    ) -> None:
        hub = _Hub()
        first = hub.register(pid=14320, label=None, project="C:/w/roads.qgz")
        hub.put_in(hub.conn, condition)
        outcome = hub.state.register_worker(
            "x",
            RegisterRequest(
                id="r",
                role=Role.WORKER,
                pid=24320,
                project="C:/x/roads.qgz",
                conflict_policy=policy,
            ),
        )
        assert (outcome.ok, outcome.assigned_label) == (True, "roads-4320 (2)")
        assert (outcome.evicted, outcome.superseded) == ((), False)
        listed = hub.state.list_instances(include_disconnected=True)
        assert first.instance_id in [i.instance_id for i in listed]

    def test_numbers_never_run_out_and_fit_the_limit(self) -> None:
        hub = _Hub()
        label = "x" * LABEL_MAX_LENGTH
        labels = [
            hub.register(pid=n, label=label, conflict_policy="suffix").assigned_label
            for n in range(1, 131)
        ]
        assert len(set(labels)) == len(labels)
        assert all(validate_label(name or "").ok for name in labels)
