"""テストのあとに QGIS に残ったもの（ダイアログ・レイヤなど）を調べる。"""

from __future__ import annotations

import logging
import warnings
from collections.abc import Iterator
from typing import Any

import pytest

from pytest_qgis_puppeteer import _leftover
from pytest_qgis_puppeteer._plugin.settings import is_dev_mode
from pytest_qgis_puppeteer._plugin.state import (
    CALL_FAILED_KEY,
    LEFTOVER_BASELINE_KEY,
    secrets_of,
    silent_of,
    targets_of,
)
from pytest_qgis_puppeteer._routing import Target, quick_calls

logger = logging.getLogger(__name__)


def _leftover_items(item: pytest.Item) -> tuple[list[str], list[str]] | None:
    """残った状態を見るテストなら ``(失敗の項目, 警告の項目)``（#28）。

    dev モード、項目を選んでいない、``fresh_qgis``（その QGIS は捨てる）のテストは
    見ない。
    """
    if is_dev_mode() or item.get_closest_marker("fresh_qgis") is not None:
        return None
    fail, warn = _leftover.configured_items(item.config)
    if not (fail or warn):
        return None
    return fail, warn


def _read_leftover_state(client: Any, items: list[str], target: Target) -> dict[str, Any]:
    result = client.call("qgis_get_leftover_state", {"items": items}, **target.options())
    if not isinstance(result, dict) or not result.get("success"):
        raise RuntimeError(f"qgis_get_leftover_state failed: {result!r}")
    return result["state"]


def take_leftover_baseline(item: pytest.Item, client: Any) -> None:
    """テストの始めの状態を、QGIS ごとに読んでおく（#28）。読めない QGIS は見ない。"""
    items = _leftover_items(item)
    if items is None or client is None:
        return
    fail, warn = items
    targets = targets_of(item, client)
    states: list[tuple[Target, dict[str, Any]]] = []
    with quick_calls(client, silent_of(item)):
        for target in targets.ask:
            try:
                states.append((target, _read_leftover_state(client, fail + warn, target)))
            except Exception as exc:  # noqa: BLE001 - 古い plugin などでは読めない
                _warn_leftover_unreadable(item, "before", exc)
    for name in sorted(targets.unresponsive):
        _warn_leftover_unreadable(item, "before", RuntimeError(f"QGIS {name} is not responding"))
    item.stash[LEFTOVER_BASELINE_KEY] = {"client": client, "states": states}


def _find_leftovers(
    item: pytest.Item,
    client: Any,
    states: list[tuple[Target, dict[str, Any]]],
    names: list[str],
) -> dict[str, list[str]] | None:
    """始めに読んだ QGIS を読み直し、残ったものを項目ごとに集める。1 つも読めなければ None。"""
    from pytest_qgis_puppeteer.spawn import was_stopped

    found_all: dict[str, list[str]] = {}
    read = False
    with quick_calls(client, silent_of(item)):
        for target, baseline in states:
            if target.instance is not None and was_stopped(target.instance):
                continue  # テストの間に pytest の側から止めた。残りようがない
            try:
                after = _read_leftover_state(client, list(baseline), target)
            except Exception as exc:  # noqa: BLE001
                _warn_leftover_unreadable(item, "after", exc)
                continue
            read = True
            where = f" (QGIS {target.instance})" if len(states) > 1 else ""
            for name in names:
                found = _leftover.leftovers(name, baseline[name], after[name])
                if found:
                    found_all.setdefault(name, []).extend(f"{line}{where}" for line in found)
    return found_all if read else None


def _warn_leftover_unreadable(item: pytest.Item, when: str, exc: BaseException) -> None:
    """状態を読めなかったことを知らせる。黙ると、検査が効いていないのに緑に見える。

    テストの名前を入れないので、同じ理由の警告は pytest が 1 つにまとめ、テストの一覧を
    付けて出す。
    """
    logger.debug("qgis_leftover: %s %s", when, item.nodeid, exc_info=exc)
    warnings.warn(
        _leftover.QgisLeftoverWarning(
            secrets_of(item).mask(
                f"qgis_leftover: could not read the QGIS state {when} the test, so it was not "
                f"checked: {exc}"
            )
        ),
        stacklevel=1,
    )


@pytest.fixture(autouse=True)
def _qgis_leftover_check(request: pytest.FixtureRequest) -> Iterator[None]:
    """fixture の後片付けが終わったあとに、残った状態を見る（#28）。

    plugin の autouse fixture は最初に準備され、最後に片付けられるので、ここの後半は
    ほかの function の fixture の後片付けのあとに走る。始め（call の直前）に無かった
    のに残ったものを、``qgis_leftover_fail`` の項目ならエラー（teardown）、
    ``qgis_leftover_warn`` の項目なら警告にする。``qgis_leftover_expected`` の印の
    項目は知らせず、印を付けたのに残らなかったら警告にする（#31）。
    """
    yield
    item = request.node
    taken = item.stash.get(LEFTOVER_BASELINE_KEY, None)
    items = _leftover_items(item)
    if taken is None or items is None:
        return
    fail, warn = items
    call_failed = item.stash.get(CALL_FAILED_KEY, False)
    if call_failed:
        # call で落ちたテストは、残った状態でもう 1 つエラーを重ねない（落ちれば
        # 窓などが残るのはふつう）。知らせるだけにする
        fail, warn = [], fail + warn
    found_all = _find_leftovers(item, taken["client"], taken["states"], fail + warn)
    if found_all is None:
        return
    secrets = secrets_of(item)
    found_all = {name: [secrets.mask(line) for line in found] for name, found in found_all.items()}
    expected = {
        name: reason
        for name, reason in _leftover.expected_items(item).items()
        if name in fail + warn  # 見ていない項目の印は何もしない
    }
    known = {name: found_all[name] for name in expected if name in found_all}
    if known:
        logger.info(
            "qgis_leftover: expected leftovers (not reported) %s",
            _leftover.format_leftovers(item.nodeid, known),
        )
    # 落ちたテストは途中で止まったかもしれないので、「残らなかった」とは言わない
    unmet = {} if call_failed else {n: r for n, r in expected.items() if n not in found_all}
    if unmet:
        warnings.warn(
            _leftover.QgisLeftoverWarning(_leftover.format_unmet(item.nodeid, unmet)),
            stacklevel=1,
        )
    failed = {n: found for n, found in found_all.items() if n in fail and n not in expected}
    warned = {n: found for n, found in found_all.items() if n in warn and n not in expected}
    if warned:
        warnings.warn(
            _leftover.QgisLeftoverWarning(_leftover.format_leftovers(item.nodeid, warned)),
            stacklevel=1,
        )
    if failed:
        pytest.fail(_leftover.format_leftovers(item.nodeid, failed), pytrace=False)
