"""QGIS の答えを待つときの決まり（ADR-0009 D4）。

- 0 秒でも、1 度は確かめる
- 期限が来たら、もう 1 度だけ確かめてから失敗にする
- QGIS への問い合わせは、残りの時間（少なくとも ``MIN_ANSWER_S`` 秒）だけ待つ

使い方::

    deadline = Deadline(timeout_s)
    for _ in deadline.polls(interval_s):  # async なら `async for _ in deadline.polls_async(...)`
        if ask(timeout_s=deadline.to_answer()):
            return
    raise TimeoutError(...)
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Iterator

MIN_ANSWER_S = 5.0
"""答えを待つ、最短の秒数。期限が近くても、忙しいだけの QGIS の答えは待つ。"""


class Deadline:
    """作ったときから ``timeout_s`` 秒後の期限。"""

    def __init__(self, timeout_s: float) -> None:
        self._at = time.monotonic() + timeout_s

    def remaining(self) -> float:
        """残りの秒数。過ぎていれば 0。"""
        return max(0.0, self._at - time.monotonic())

    def to_answer(self, *, at_least: float = MIN_ANSWER_S) -> float:
        """次の問い合わせの答えを待つ秒数。"""
        return max(self.remaining(), at_least)

    def polls(self, interval_s: float) -> Iterator[bool]:
        """確かめる番が来るたびに、それが最後かを返す。期限が来てからの 1 度で終わる。"""
        while True:
            last = self.remaining() <= 0
            yield last
            if last:
                return
            time.sleep(min(interval_s, self.remaining()))

    async def polls_async(self, interval_s: float) -> AsyncIterator[bool]:
        """:meth:`polls` の asyncio 版。"""
        while True:
            last = self.remaining() <= 0
            yield last
            if last:
                return
            await asyncio.sleep(min(interval_s, self.remaining()))
