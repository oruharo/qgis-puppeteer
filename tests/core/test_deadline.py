"""QGIS の答えを待つときの決まり（ADR-0009 D4）。"""

from __future__ import annotations

import asyncio

import pytest
from qgis_puppeteer.deadline import Deadline


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """待った分だけ進む時計。"""
    clock = [100.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    async def sleep_async(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr("qgis_puppeteer.deadline.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("qgis_puppeteer.deadline.time.sleep", sleep)
    monkeypatch.setattr("qgis_puppeteer.deadline.asyncio.sleep", sleep_async)
    return clock


def _polls(now: list[float], timeout_s: float, interval_s: float, *, slow: float = 0.0) -> list:
    """(確かめた時刻, 最後か)。1 回の確かめに ``slow`` 秒かかる。"""
    seen = []
    for last in Deadline(timeout_s).polls(interval_s):
        seen.append((round(now[0] - 100, 3), last))
        now[0] += slow
    return seen


def test_zero_seconds_still_checks_once(now: list[float]) -> None:
    assert _polls(now, 0, 0.25) == [(0, True)]


def test_checks_once_more_exactly_at_the_deadline(now: list[float]) -> None:
    assert _polls(now, 0.6, 0.25) == [(0, False), (0.25, False), (0.5, False), (0.6, True)]


def test_a_slow_answer_over_the_deadline_is_checked_once_more(now: list[float]) -> None:
    assert _polls(now, 1, 0.25, slow=3) == [(0, False), (3, True)]


def test_the_async_version_keeps_the_same_times(now: list[float]) -> None:
    async def run() -> list[tuple[float, bool]]:
        polls = Deadline(0.6).polls_async(0.25)
        return [(round(now[0] - 100, 3), last) async for last in polls]

    assert asyncio.run(run()) == [(0, False), (0.25, False), (0.5, False), (0.6, True)]


def test_an_answer_is_awaited_for_the_time_left_but_not_less_than_asked(now: list[float]) -> None:
    deadline = Deadline(60)
    assert deadline.to_answer() == 60
    now[0] += 50
    assert deadline.to_answer() == 10
    now[0] += 20
    assert deadline.remaining() == 0
    assert deadline.to_answer() == 5
    assert deadline.to_answer(at_least=1) == 1
