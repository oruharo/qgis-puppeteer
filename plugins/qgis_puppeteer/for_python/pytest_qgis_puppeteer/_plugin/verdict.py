"""調べた結果から、テストを失敗にするかどうかを決める。"""

from __future__ import annotations

import logging
import warnings
from typing import Any

import pytest

from pytest_qgis_puppeteer._plugin.checks import QgisCheckSkippedWarning
from pytest_qgis_puppeteer._plugin.state import UNCHECKED_KEY, secrets_of

logger = logging.getLogger(__name__)


def body_raised(call: Any, report: Any) -> bool:
    """テスト（か fixture）が、見込みの内外を問わず例外で落ちたか。

    ``pytest.skip()`` と ``pytest.xfail()`` は、そこでやめただけなので数えない。
    """
    if report.failed:
        return True
    excinfo = getattr(call, "excinfo", None)
    if excinfo is None or not hasattr(report, "wasxfail"):
        return False
    return not isinstance(excinfo.value, (pytest.skip.Exception, pytest.xfail.Exception))


def _xfail_names_exceptions(item: pytest.Item) -> bool:
    """効いている xfail の印が ``raises=`` を持つか（決まった例外だけを見込んでいるか）。"""
    try:
        # pytest が条件を見て選んだ印。公開の窓口は無い
        from _pytest.skipping import xfailed_key

        xfailed = item.stash.get(xfailed_key, None)
        if xfailed is not None:
            return xfailed.raises is not None
    except (ImportError, AttributeError):
        pass
    return any(mark.kwargs.get("raises") is not None for mark in item.iter_markers("xfail"))


def _can_promote(item: pytest.Item, call: Any, report: Any) -> bool:
    """この結果を、QGIS の問題で「失敗」にするか。

    xfail や skip の印は、QGIS が落ちたことまでは見込んでいないので、隠さず失敗にする。
    例外は 2 つ: ``raises=`` の無い xfail で本体が落ちたときと、``pytest.xfail()`` で
    やめたとき。どんな落ち方も見込んでいるので、XFAIL のままにする。
    """
    if report.failed:
        return False
    if report.skipped and hasattr(report, "wasxfail"):
        excinfo = getattr(call, "excinfo", None)
        if excinfo is not None and isinstance(excinfo.value, pytest.xfail.Exception):
            return False
        return _xfail_names_exceptions(item)
    return True


def _original_text(report: Any) -> str:
    """失敗に変える前の報告（見込んでいた例外、skip の理由）。無ければ空文字。"""
    longrepr = report.longrepr
    if longrepr is None or not report.skipped:
        return ""
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        return f"\n\nThe test also stopped with: {longrepr[2]}"
    return f"\n\nThe test also raised the exception its xfail mark expects:\n{longrepr}"


def report_problem(item: pytest.Item, call: Any, report: Any, title: str, message: str) -> bool:
    """テストの間の QGIS の問題を報告に入れる。

    失敗に変えられる結果なら失敗にして True。すでに失敗（や、そのままにする XFAIL）
    なら節を足す（pytest 標準の "Captured stderr" 並び）。
    """
    if not _can_promote(item, call, report):
        report.sections.append((title, message))
        return False
    report.longrepr = message + _original_text(report)
    report.outcome = "failed"
    # 残すと pytest は XPASS / XFAIL と数え、終了コードも -x も失敗にならない
    if hasattr(report, "wasxfail"):
        del report.wasxfail
    return True


def report_unchecked(item: pytest.Item, call: Any, report: Any) -> None:
    """検査できなかったことを、通ったテストでも pytest の既定の出力に出る警告で知らせる。"""
    stash = getattr(item, "stash", None)
    unchecked = stash.get(UNCHECKED_KEY, []) if stash is not None else []
    titles = {
        "qgis_fail_on_uncaught_exception": "Worker uncaught exceptions",
        "qgis_fail_on_message_level": "Worker log messages",
    }
    for setting, title in titles.items():
        reasons = [reason for name, reason in unchecked if name == setting]
        if not reasons:
            continue
        message = secrets_of(item).mask(
            f"{setting} is on but the check could not run: {'; '.join(reasons)}"
        )
        logger.warning("%s (%s)", message, item.nodeid)
        report.sections.append((title, message))
        try:
            warnings.warn(QgisCheckSkippedWarning(message), stacklevel=1)
        except QgisCheckSkippedWarning as exc:
            # -W error。ここから出すと pytest 自体が止まるので、テストの失敗にする
            report_problem(item, call, report, title, f"{type(exc).__name__}: {exc}")
    if stash is not None:
        stash[UNCHECKED_KEY] = []
