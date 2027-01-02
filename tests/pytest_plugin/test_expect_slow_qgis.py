"""``expect`` は、答えない QGIS を ``timeout_s`` より大きく越えて待たない。

client の既定は 1 回の要求に 30 秒。そのままだと、固まった QGIS では 5 秒の待ちが
1 分になり、しかも「部品が無い」という違う理由で落ちる。
"""

from __future__ import annotations

from typing import Any

import pytest
from pytest_qgis_puppeteer._expect import expect
from pytest_qgis_puppeteer.locator import Locator
from qgis_puppeteer.client import NotConnectedError, RequestError
from qgis_puppeteer.protocol import Error

CHECK: dict[str, Any] = {"exists": True, "visible": True, "enabled": True, "actionable": True}
NODE = {"class": "QLabel", "object_name": "status", "visible": True, "text": "Loading"}


def _refused(code: str) -> RequestError:
    return RequestError(Error(code=code, message="from the Hub"))


class _Client:
    """``fail`` に名前のある要求は、その例外を上げる。待つ秒数を覚える。"""

    def __init__(self, now: list[float], **fail: Exception) -> None:
        self._now = now
        self._fail = fail
        self.waits: list[float] = []

    def _answer(self, name: str, timeout_s: float, result: Any) -> Any:
        self.waits.append(timeout_s)
        exc = self._fail.get(name)
        if exc is None:
            return result
        if isinstance(exc, RequestError) and exc.code == "instance_timeout":
            self._now[0] += timeout_s
        raise exc

    def check_actionability(self, _selector: Any, *, timeout_s: float, **_: Any) -> Any:
        return self._answer("check", timeout_s, CHECK)

    def snapshot_ui(self, *, timeout_s: float, **_: Any) -> Any:
        return self._answer("snapshot", timeout_s, {"active_modal": NODE})

    def read_cell(self, *_: Any, timeout_s: float, **__: Any) -> Any:
        return self._answer("cell", timeout_s, {"success": True, "value": "unchecked"})


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    clock = [0.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr("pytest_qgis_puppeteer._expect.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("pytest_qgis_puppeteer._expect.time.sleep", sleep)
    return clock


def _assertions(client: _Client, timeout_s: float = 5.0) -> Any:
    return expect(Locator(client, {"object_name": "status"}), timeout_s=timeout_s)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("failing", "check"),
    [
        ("check", lambda e: e.to_be_visible()),
        ("check", lambda e: e.not_.to_be_visible()),
        ("check", lambda e: e.to_have_count(1)),
        ("check", lambda e: e.to_have_text("Done")),
        ("snapshot", lambda e: e.to_have_text("Done")),
        ("snapshot", lambda e: e.not_.to_have_text("Loading")),
        ("check", lambda e: e.to_be_checked(cell=0)),
        ("cell", lambda e: e.to_be_checked(cell=0)),
    ],
)
def test_a_hung_qgis_fails_in_time_and_for_the_right_reason(
    now: list[float], failing: str, check: Any
) -> None:
    client = _Client(now, **{failing: _refused("instance_timeout")})
    with pytest.raises(AssertionError, match="QGIS did not answer") as excinfo:
        check(_assertions(client))
    assert now[0] <= 5.0
    assert "no widget matched" not in str(excinfo.value)


def test_each_request_waits_only_for_the_time_left(now: list[float]) -> None:
    client = _Client(now)
    with pytest.raises(AssertionError):
        _assertions(client, timeout_s=20.0).to_have_text("Done")
    assert client.waits[0] == 20.0
    assert client.waits == sorted(client.waits, reverse=True)
    assert min(client.waits) == 5.0  # 残りがわずかでも、忙しいだけの QGIS の答えは待つ


@pytest.mark.parametrize("failing", ["check", "snapshot"])
@pytest.mark.parametrize(
    "exc",
    [_refused("instance_disconnected"), _refused("instance_lost"), NotConnectedError("closed")],
    ids=["disconnected", "lost", "no_hub"],
)
def test_a_lost_qgis_is_reported_as_it_is(now: list[float], failing: str, exc: Exception) -> None:
    client = _Client(now, **{failing: exc})
    with pytest.raises(type(exc)) as excinfo:
        _assertions(client).to_have_text("Done")
    assert excinfo.value is exc
    assert now[0] == 0.0  # 待っても戻らない


def test_a_snapshot_that_fails_is_named_as_the_reason(now: list[float]) -> None:
    client = _Client(now, snapshot=_refused("handler_error"))
    with pytest.raises(AssertionError, match="the UI snapshot failed: handler_error"):
        _assertions(client, timeout_s=1.0).to_have_text("Done")
