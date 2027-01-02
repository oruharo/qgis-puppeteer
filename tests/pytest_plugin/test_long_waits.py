"""待つ秒数を延ばしたら、QGIS が 30 秒より長く塞がっても待つ（ADR-0009 B27）。"""

from __future__ import annotations

from typing import Any

import pytest
from pytest_qgis_puppeteer.automation_client import E2EAutomationClient
from pytest_qgis_puppeteer.locator import Locator, WidgetNotActionableError
from qgis_puppeteer.client import RequestError
from qgis_puppeteer.protocol import Error

WIDGET = {"object_name": "ok", "class": "QLabel", "visible": True, "title": "T"}
OPEN = {"active_modal": WIDGET, "active_popup": {**WIDGET, "object_name": "menu"}}
ANSWERS: dict[str, Any] = {
    "qgis_list_layers": {"layers": [{"name": "a"}]},
    "qgis_click_widget": {"success": True},
    "qgis_read_rows": {"success": True, "rows": []},
}
WAITS = {
    "modal": lambda c, t: c.wait_for_modal("T", timeout_s=t),
    "modal_closed": lambda c, t: c.wait_for_modal_closed(timeout_s=t),
    "popup": lambda c, t: c.wait_for_popup(timeout_s=t),
    "popup_closed": lambda c, t: c.wait_for_popup_closed(timeout_s=t),
    "widget": lambda c, t: c.wait_for_widget({"object_name": "ok"}, timeout_s=t),
    "project": lambda c, t: c.wait_for_project_loaded(timeout_s=t),
    "click": lambda c, t: Locator(c, {"object_name": "ok"}).click(timeout_s=t),
    "read_rows": lambda c, t: Locator(c, {"object_name": "ok"}).read_rows(timeout_s=t),
}


class _BusyQgis(E2EAutomationClient):
    """``busy_s`` 秒たつまで答えない QGIS。"""

    def __init__(self, now: list[float], busy_s: float, snapshot: dict[str, Any]) -> None:
        super().__init__()
        self._now = now
        self._free_at = now[0] + busy_s
        self._snapshot = snapshot

    def call(  # noqa: D102
        self,
        command: str,
        params: dict[str, Any] | None = None,
        *,
        instance: str | None = None,
        timeout_s: float | None = None,
    ) -> Any:
        wait = 30.0 if timeout_s is None else timeout_s
        if self._now[0] + wait < self._free_at:
            self._now[0] += wait
            raise RequestError(Error(code="instance_timeout", message="QGIS did not reply"))
        self._now[0] = max(self._now[0], self._free_at)
        if command == "qgis_inspect_widget":
            facts = dict.fromkeys(("visible", "enabled", "actionable"), True)
            return {"success": True, "status": "found", "count": 1, **facts, "snapshot": WIDGET}
        return self._snapshot if command == "qgis_snapshot_ui" else ANSWERS[command]


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    clock = [0.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr("qgis_puppeteer.deadline.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", sleep)
    return clock


def _snapshot(name: str) -> dict[str, Any]:
    return {} if name.endswith("closed") or name == "project" else OPEN


@pytest.mark.parametrize("name", WAITS)
def test_a_long_wait_outlasts_a_busy_qgis(now: list[float], name: str) -> None:
    client = _BusyQgis(now, busy_s=50, snapshot=_snapshot(name))
    WAITS[name](client, 90)
    assert now[0] == 50


@pytest.mark.parametrize("name", WAITS)
def test_a_qgis_that_never_answers_is_named_as_the_reason(now: list[float], name: str) -> None:
    client = _BusyQgis(now, busy_s=1000, snapshot=_snapshot(name))
    with pytest.raises((TimeoutError, WidgetNotActionableError), match="QGIS did not answer"):
        WAITS[name](client, 40)
    assert now[0] == 40


def test_zero_seconds_still_looks_once(now: list[float]) -> None:
    client = _BusyQgis(now, busy_s=0, snapshot=OPEN)
    assert client.wait_for_modal("T", timeout_s=0) == WIDGET
