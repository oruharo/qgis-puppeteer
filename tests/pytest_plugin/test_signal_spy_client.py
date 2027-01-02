"""``signal_spy_*`` が、発火の回数を取りこぼさず、無い記録を「0 回」と言わないか。

QGIS の側（``signal_spy`` と ``test.*`` の命令の中身）は本物で、signal だけが偽物。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from pytest_qgis_puppeteer import QgisCommandError
from pytest_qgis_puppeteer.automation_client import E2EAutomationClient
from qgis_puppeteer.errors import is_failure
from qgis_puppeteer.qgis_tools import signal_spy


class _Signal:
    def __init__(self) -> None:
        self.slots: list[Callable[..., None]] = []

    def connect(self, slot: Callable[..., None]) -> None:
        self.slots.append(slot)

    def disconnect(self, slot: Callable[..., None]) -> None:
        self.slots.remove(slot)

    def emit(self, *args: Any) -> None:
        for slot in list(self.slots):
            slot(*args)


class _Widget:
    def __init__(self) -> None:
        self.changed = _Signal()


NO_MATCH = {"reason": "no_match"}
MISTAKEN = {"reason": "invalid_selector", "message": "unknown selector keys ['nmae']"}


class _Qgis(E2EAutomationClient):
    """命令を、Hub を通さずに QGIS の側の関数へ渡す。"""

    def __init__(self) -> None:
        super().__init__(hub_file="unused-hub.json")
        self.widget = _Widget()
        self.is_secret: Callable[[Any], bool] = lambda _widget: False

    def _find(self, selector: dict[str, Any]) -> tuple[Any, Any]:
        if "nmae" in selector:
            return None, MISTAKEN
        return (self.widget, None) if selector["name"] == "combo" else (None, NO_MATCH)

    def call(
        self, command: str, params: dict[str, Any] | None = None, **_options: Any
    ) -> dict[str, Any]:
        p = params or {}
        if command == "test.signal_spy_start":
            return signal_spy.start_spy(
                widget_resolver=self._find,
                selector=p["selector"],
                signal_name=p["signal"],
                max_emissions=p.get("max_emissions"),
                is_secret=self.is_secret,
            )
        if command == "test.signal_spy_get_emissions":
            return signal_spy.get_emissions(p["spy_id"], since_index=p["since_index"])
        if command == "test.signal_spy_count":
            result = signal_spy.get_emissions(p["spy_id"])
            return result if is_failure(result) else {"count": result["count"]}
        if command == "test.signal_spy_stop":
            return signal_spy.stop_spy(p["spy_id"])
        assert command == "test.wait_for_signal"
        _, diagnostics = self._find(p["selector"])
        return signal_spy.not_matched(diagnostics, fired=False)


@pytest.fixture
def qgis() -> Iterator[_Qgis]:
    signal_spy.get_registry().clear()
    yield _Qgis()
    signal_spy.get_registry().clear()


def _args(result: dict[str, Any]) -> list[Any]:
    return [e["args"][0] for e in result["emissions"]]


def test_the_count_and_the_index_go_on_past_the_limit(qgis: _Qgis) -> None:
    spy_id = qgis.signal_spy_start({"name": "combo"}, "changed", max_emissions=2)["spy_id"]
    qgis.widget.changed.emit(0)
    qgis.widget.changed.emit(1)
    first = qgis.signal_spy_get_emissions(spy_id)
    assert (_args(first), first["count"], first["dropped"]) == ([0, 1], 2, 0)

    qgis.widget.changed.emit(2)
    second = qgis.signal_spy_get_emissions(spy_id, since_index=first["next_index"])
    assert (_args(second), second["count"], second["dropped"]) == ([2], 3, 1)

    for n in range(3, 8):
        qgis.widget.changed.emit(n)
    third = qgis.signal_spy_get_emissions(spy_id, since_index=second["next_index"])
    assert (_args(third), third["next_index"], third["dropped"]) == ([6, 7], 8, 6)
    assert third["dropped"] - second["next_index"] == 3  # 読む前に捨てられた 3, 4, 5
    assert qgis.signal_spy_count(spy_id) == 8

    rest = qgis.signal_spy_get_emissions(spy_id, since_index=third["next_index"])
    assert (_args(rest), rest["count"]) == ([], 8)


@pytest.mark.parametrize("since_index", [-1, 0])
def test_reading_from_the_start(qgis: _Qgis, since_index: int) -> None:
    spy_id = qgis.signal_spy_start({"name": "combo"}, "changed", max_emissions=0)["spy_id"]
    qgis.widget.changed.emit("a")
    nothing_kept = qgis.signal_spy_get_emissions(spy_id, since_index=since_index)
    assert (nothing_kept["emissions"], nothing_kept["count"]) == ([], 1)
    spy_id = qgis.signal_spy_start({"name": "combo"}, "changed")["spy_id"]
    qgis.widget.changed.emit("b")
    assert _args(qgis.signal_spy_get_emissions(spy_id, since_index=since_index)) == ["b"]


def test_a_stopped_or_missing_record_is_not_zero(qgis: _Qgis) -> None:
    started = qgis.signal_spy_start({"name": "combo"}, "changed")
    assert qgis.signal_spy_count(started["spy_id"]) == 0  # 本当の 0 回
    assert qgis.signal_spy_stop(started["spy_id"]) is True
    assert qgis.signal_spy_stop(started["spy_id"]) is False
    not_found = qgis.signal_spy_start({"name": "gone"}, "changed")
    assert not_found["matched"] is False
    for spy_id in (started["spy_id"], not_found["spy_id"], 999):
        for read in (qgis.signal_spy_count, qgis.signal_spy_get_emissions):
            with pytest.raises(QgisCommandError, match="was stopped") as caught:
                read(spy_id)
            assert caught.value.error == "spy_not_found"


def test_a_mistaken_selector_raises(qgis: _Qgis) -> None:
    for ask in (qgis.signal_spy_start, qgis.wait_for_signal):
        with pytest.raises(QgisCommandError) as caught:
            ask({"nmae": "combo"}, "changed")
        assert caught.value.error == "invalid_selector"


def test_an_emission_of_a_deleted_widget_is_counted(qgis: _Qgis) -> None:
    """``destroyed`` のときなど。パスワード欄か確かめられないので、中身は伏せる。"""

    alive = [True]

    def deleted(_widget: Any) -> bool:
        if alive[0]:
            return False
        raise RuntimeError("wrapped C/C++ object of type QLineEdit has been deleted")

    qgis.is_secret = deleted
    spy_id = qgis.signal_spy_start({"name": "combo"}, "changed")["spy_id"]
    alive[0] = False
    qgis.widget.changed.emit("s3cret")
    read = qgis.signal_spy_get_emissions(spy_id)
    assert read["count"] == 1
    assert read["emissions"][0]["masked"] is True
    assert "s3cret" not in str(read)
