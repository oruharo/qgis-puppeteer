"""待っている間の、QGIS への問い合わせと、答えが 1 つに決まらないときの例外。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from qgis_puppeteer.client import RequestError
from qgis_puppeteer.deadline import Deadline
from qgis_puppeteer.protocol import error_code_value
from qgis_puppeteer.waiting import ambiguity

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


class SelectorAmbiguousError(RuntimeError):
    """selector（か、その親・窓の指定）が複数の部品に当たり、1 つに決められない。

    操作と、その場で答えるメソッド（``is_visible()`` など）は、すぐに上げる。待つ確かめ
    （``expect``・``wait_for_widget``）は、期限まで待っても決まらなければ上げる。

    ``last_check`` は ``qgis_inspect_widget`` の最後の結果（``diagnostics.candidates`` に
    候補）。
    """

    def __init__(self, message: str, *, last_check: dict[str, Any]) -> None:
        super().__init__(message)
        self.last_check = last_check


def ambiguous_error(selector: dict[str, Any], state: dict[str, Any]) -> SelectorAmbiguousError:
    found = ambiguity(state)
    preview = ", ".join(
        f"{c.get('class')}(objectName={c.get('object_name')!r})" for c in found["candidates"][:3]
    )
    return SelectorAmbiguousError(
        f"Selector {selector!r}, or the parent or window it names, matched "
        f"{found['match_count']} widgets. Top candidates: [{preview}]. Add 'index' to "
        "disambiguate, or refine the selector "
        "(e.g. add 'object_name' / 'root_object_name' / 'scope').",
        last_check=state,
    )
