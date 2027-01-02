"""``expect`` と Locator が、書き間違いと「決められない」状態ですぐ通らないこと。

- selector の書き間違いは、待たずに ``InvalidSelectorError``
- チェックの状態を持たない部品は、``to_be_checked`` もその否定形も満たさない
- 探す場所が無いだけで、ほかの窓にまだ見えているなら「消えた」「0 件」にしない
"""

# pyright: reportArgumentType=false
# client の代わりに、使うメソッドだけのフェイクを渡すため

from __future__ import annotations

from typing import Any

import pytest
from pytest_qgis_puppeteer import expect
from pytest_qgis_puppeteer.locator import Locator
from qgis_puppeteer.selector_match import InvalidSelectorError

_FOUND: dict[str, Any] = {
    "exists": True,
    "visible": True,
    "enabled": True,
    "actionable": True,
    "diagnostics": {"match_count": 1},
}


def _missing(reason: str, **diagnostics: Any) -> dict[str, Any]:
    return {
        "exists": False,
        "visible": False,
        "enabled": False,
        "actionable": False,
        "diagnostics": {"reason": reason, **diagnostics},
    }


class _Client:
    """いつも同じ結果を返すフェイク。"""

    def __init__(self, check: dict[str, Any], node: dict[str, Any] | None = None) -> None:
        self.check = check
        self.node = node
        self.calls = 0

    def check_actionability(self, selector: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        return self.check

    def snapshot_ui(self, **_kwargs: Any) -> dict[str, Any]:
        return {"active_modal": self.node}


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
    client = _Client(_missing("invalid_selector", message="not a valid regular expression"))
    with pytest.raises(InvalidSelectorError, match="regular expression"):
        assertion(Locator(client, {"text_re": "a"}))
    assert client.calls == 1


@pytest.mark.parametrize(
    "node",
    [
        {"class": "QLabel", "text": "Remember me"},
        {"class": "QPushButton", "text": "OK"},
        {"class": "QGroupBox", "title": "Options"},
    ],
)
def test_a_widget_without_a_check_state_meets_neither_form(node: dict[str, Any]) -> None:
    loc = Locator(_Client(_FOUND, {**node, "object_name": "w"}), {"object_name": "w"})
    with pytest.raises(AssertionError, match="no check state"):
        expect(loc, timeout_s=0).to_be_checked()
    with pytest.raises(AssertionError, match="no check state"):
        expect(loc, timeout_s=0).not_.to_be_checked()


def test_the_check_state_decides() -> None:
    def box(checked: bool) -> Locator:
        node = {"class": "QGroupBox", "object_name": "w", "checked": checked}
        return Locator(_Client(_FOUND, node), {"object_name": "w"})

    expect(box(True), timeout_s=0).to_be_checked()
    expect(box(False), timeout_s=0).not_.to_be_checked()
    with pytest.raises(AssertionError):
        expect(box(False), timeout_s=0).to_be_checked()
    with pytest.raises(AssertionError):
        expect(box(True), timeout_s=0).not_.to_be_checked()


def test_an_inactive_qgis_does_not_make_a_visible_widget_hidden() -> None:
    check = _missing("no_root_widget", scope="modal", matches_elsewhere=1)
    loc = Locator(_Client(check), {"object_name": "spinner"})
    with pytest.raises(AssertionError, match="another visible window"):
        expect(loc, timeout_s=0).to_be_hidden()
    with pytest.raises(AssertionError):
        expect(loc, timeout_s=0).to_have_count(0)
    with pytest.raises(AssertionError):
        expect(loc, timeout_s=0).to_be_visible()  # 探す場所の外なので、見えたことにもしない


def test_a_closed_modal_is_hidden_even_if_qgis_is_not_active() -> None:
    check = _missing("no_root_widget", scope="modal", matches_elsewhere=0)
    loc = Locator(_Client(check), {"object_name": "login_btn"})
    expect(loc, timeout_s=0).to_be_hidden()
    expect(loc, timeout_s=0).to_have_count(0)
