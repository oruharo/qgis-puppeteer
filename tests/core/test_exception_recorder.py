"""``qgis_tools.exception_recorder`` の pure-python ユニットテスト。

Qt も QGIS も触らない（``sys.excepthook`` の機能だけを使う）。
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from types import TracebackType

import pytest
from qgis_puppeteer.qgis_tools import exception_recorder as er


@pytest.fixture(autouse=True)
def _reset_module_state() -> Iterator[None]:
    """各テスト後に hook を巻き戻し、buffer / installed flag をクリアする。

    モジュール変数を外から書き戻す形になるが、test 間の独立性を保つために必要。
    """
    saved_hook = sys.excepthook
    er.clear()
    yield
    er.release()
    sys.excepthook = saved_hook
    er.clear()


def _trigger(exc: BaseException) -> None:
    """``sys.excepthook`` 経由で例外を投げて recorder が拾うかを試す。"""
    try:
        raise exc
    except BaseException:  # noqa: BLE001 - excepthook の呼び方として明示
        sys.excepthook(*sys.exc_info())  # type: ignore[arg-type]


def test_install_is_idempotent() -> None:
    assert er.install_excepthook() is True
    assert er.is_installed() is True
    # 2 回目は False
    assert er.install_excepthook() is False


def test_records_uncaught_exception() -> None:
    er.install_excepthook()
    _trigger(ValueError("boom"))
    items = er.get_recent()
    assert len(items) == 1
    rec = items[0]
    assert rec["type"] == "ValueError"
    assert rec["message"] == "boom"
    assert "ValueError" in rec["traceback"]
    assert "ts" in rec and "thread" in rec


def test_clear_empties_buffer() -> None:
    er.install_excepthook()
    _trigger(RuntimeError("a"))
    _trigger(RuntimeError("b"))
    assert len(er.get_recent()) == 2
    er.clear()
    assert er.get_recent() == []


def test_get_recent_limit_returns_tail() -> None:
    er.install_excepthook()
    for i in range(5):
        _trigger(ValueError(f"e{i}"))
    items = er.get_recent(limit=2)
    assert [r["message"] for r in items] == ["e3", "e4"]


def test_ringbuffer_drops_old_entries() -> None:
    er.install_excepthook()
    # MAXLEN を超えるまで投げる（heavy だが 200 程度なので OK）
    n = er.size_limit() + 5
    for i in range(n):
        _trigger(ValueError(f"v{i}"))
    items = er.get_recent()
    assert len(items) == er.size_limit()
    # 先頭は drop されているはず
    assert items[0]["message"] != "v0"
    assert items[-1]["message"] == f"v{n - 1}"


def test_previous_hook_is_chained() -> None:
    """install すると previous hook が chain 呼び出しされる。"""
    called: list[str] = []

    def prev_hook(
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_tb: TracebackType | None,
    ) -> None:
        called.append(f"{exc_type.__name__}:{exc_value}")

    sys.excepthook = prev_hook
    er.install_excepthook()
    _trigger(KeyError("x"))
    # recorder 側に積まれて、かつ previous hook も呼ばれている
    assert len(er.get_recent()) == 1
    assert called == ["KeyError:'x'"]


def test_size_limit_returns_int() -> None:
    assert isinstance(er.size_limit(), int)
    assert er.size_limit() > 0


def test_every_record_has_its_own_number() -> None:
    """粗い時計では、続けて出た同じ例外の時刻が同じになる。"""
    for _ in range(3):
        er.record("ValueError", "boom")
    first = [r["seq"] for r in er.get_recent()]
    assert first == [first[0], first[0] + 1, first[0] + 2]
    er.clear()
    er.record("ValueError", "boom")
    assert er.get_recent()[0]["seq"] == first[-1] + 1


def test_a_limit_of_zero_returns_nothing() -> None:
    er.record("ValueError", "boom")
    assert er.get_recent(limit=0) == []


def test_dropped_says_that_old_records_are_gone() -> None:
    for _ in range(er.size_limit()):
        er.record("ValueError", "boom")
    assert er.dropped() is False
    er.record("ValueError", "one more")
    assert er.dropped() is True
    er.clear()
    assert er.dropped() is False
