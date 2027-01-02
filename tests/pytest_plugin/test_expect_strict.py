"""``expect`` と Locator が、書き間違いと「決められない」状態ですぐ通らないこと。

- selector の書き間違いは、待たずに ``InvalidSelectorError``
- チェックの状態を持たない部品は、``to_be_checked`` もその否定形も満たさない
- 前に出ている窓に無いだけで、ほかの窓にまだ見えているなら「消えた」「0 件」にしない
"""

# pyright: reportArgumentType=false
# client の代わりに、使うメソッドだけのフェイクを渡すため

from __future__ import annotations

from typing import Any

import pytest
from pytest_qgis_puppeteer import QgisCommandError, expect
from pytest_qgis_puppeteer.locator import Locator
from qgis_puppeteer.errors import failure
from qgis_puppeteer.selector_match import InvalidSelectorError

_FOUND: dict[str, Any] = {"status": "found", "count": 1, "visible": True, "enabled": True}
_REFUSED = failure("invalid_selector", "not a regular expression")


class _Client:
    """いつも同じ結果を返すフェイク。"""

    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.calls = 0

    def inspect_widget(self, selector: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        if self.state.get("success") is False:
            raise QgisCommandError("qgis_inspect_widget", self.state)
        return self.state


@pytest.mark.parametrize(
    "selector", [{"objectName": "ok"}, {"scope": "modl"}, {"text_re": "("}, {"title": None}]
)
def test_a_mistake_is_raised_when_the_locator_is_made(selector: dict[str, Any]) -> None:
    with pytest.raises(InvalidSelectorError):
        Locator(_Client(_FOUND), selector)
    with pytest.raises(InvalidSelectorError):
        Locator(_Client(_FOUND), {"object_name": "form"}).locator(selector)


@pytest.mark.parametrize(
    "assertion",
    [
        lambda loc: expect(loc).to_be_hidden(),
        lambda loc: expect(loc).not_.to_be_visible(),
        lambda loc: expect(loc).to_have_count(0),
        lambda loc: expect(loc).to_be_visible(),
        lambda loc: loc.exists(),
        lambda loc: loc.click(),
    ],
)
def test_a_refusal_from_qgis_is_raised_without_waiting(assertion: Any) -> None:
    """QGIS の Python では通らない正規表現など、手元の確かめを通ったもの。"""
    client = _Client(_REFUSED)
    with pytest.raises(QgisCommandError, match="regular expression"):
        assertion(Locator(client, {"text_re": "a"}))
    assert client.calls == 1


@pytest.mark.parametrize("text", ["Remember me", None])
def test_a_widget_without_a_check_state_meets_neither_form(text: str | None) -> None:
    loc = Locator(_Client({**_FOUND, "text": text}), {"object_name": "w"})
    with pytest.raises(AssertionError, match="has no checked"):
        expect(loc, timeout_s=0).to_be_checked()
    with pytest.raises(AssertionError, match="has no checked"):
        expect(loc, timeout_s=0).not_.to_be_checked()


def test_the_check_state_decides() -> None:
    def box(checked: bool) -> Locator:
        return Locator(_Client({**_FOUND, "checked": checked}), {"object_name": "w"})

    expect(box(True), timeout_s=0).to_be_checked()
    expect(box(False), timeout_s=0).not_.to_be_checked()
    with pytest.raises(AssertionError):
        expect(box(False), timeout_s=0).to_be_checked()
    with pytest.raises(AssertionError):
        expect(box(True), timeout_s=0).not_.to_be_checked()


def test_a_widget_still_shown_in_another_window_is_not_hidden() -> None:
    state = {"status": "elsewhere", "count": 1, "diagnostics": {"elsewhere": [{"title": "Main"}]}}
    loc = Locator(_Client(state), {"object_name": "spinner"})
    with pytest.raises(AssertionError, match="another visible window"):
        expect(loc, timeout_s=0).to_be_hidden()
    with pytest.raises(AssertionError):
        expect(loc, timeout_s=0).to_have_count(0)
    with pytest.raises(AssertionError):
        expect(loc, timeout_s=0).to_be_visible()  # 探す場所の外なので、見えたことにもしない
