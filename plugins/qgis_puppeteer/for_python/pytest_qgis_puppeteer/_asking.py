"""待っている間の、QGIS への問い合わせ。"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from qgis_puppeteer.client import RequestError
from qgis_puppeteer.deadline import Deadline
from qgis_puppeteer.protocol import error_code_value

_T = TypeVar("_T")


class NoAnswerError(Exception):
    """期限まで QGIS が答えなかった。待っていた側が、自分の時間切れの例外にする。"""


def ask(call: Callable[[float], _T], deadline: Deadline) -> _T:
    """``call`` を、答えを待つ秒数を渡して呼ぶ。

    Raises:
        NoAnswerError: その間に答えが無かった（文は、失敗の理由に添える）
    """
    wait = deadline.to_answer()
    try:
        return call(wait)
    except RequestError as exc:
        if error_code_value(exc.code) != "instance_timeout":
            raise
        raise NoAnswerError(
            f"QGIS did not answer within {wait:.1f}s, so it is busy or hung; "
            "raise timeout_s if it only needs more time"
        ) from exc
