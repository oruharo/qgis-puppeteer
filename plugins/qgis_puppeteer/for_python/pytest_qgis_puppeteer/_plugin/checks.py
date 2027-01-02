"""テストの間に出た、QGIS のメッセージと捕まらなかった例外を調べる。"""

from __future__ import annotations

import logging
import time
import warnings
from dataclasses import dataclass
from typing import Any

import pytest
from qgis_puppeteer.protocol import error_code_value

from pytest_qgis_puppeteer import _message_check
from pytest_qgis_puppeteer._plugin.state import (
    CALL_FAILED_KEY,
    CONFIG_ATTR_REPORTED,
    EXCEPTIONS_CLEARED_KEY,
    EXCEPTIONS_UNREACHABLE_KEY,
    UNCHECKED_KEY,
    SessionQgis,
    answered_instances,
    silent_of,
    try_get_automation_client,
)
from pytest_qgis_puppeteer._routing import (
    Target,
    Targets,
    get_default,
    quick_calls,
    unanswered_call,
)
from pytest_qgis_puppeteer.automation_client import (
    E2EAutomationClient,
    QgisUnusedDialogHandlerWarning,
    _unused_message,
)

logger = logging.getLogger(__name__)


def release_dialog_handlers(item: pytest.Item, client: E2EAutomationClient) -> None:
    """テスト中に ``register_dialog_handler`` で登録した handler を外す（#40）。

    次のテストに持ち越さない。使われずに残っていた ``once`` の handler は
    :class:`QgisUnusedDialogHandlerWarning` で知らせる（落ちたテストは途中で止まった
    かもしれないので、知らせない）。
    """
    # 応答しなかった QGIS にも、1 度は短く送る。残すと、あとのテストの確認に勝手に答える
    with quick_calls(client, silent_of(item), insist=True):
        unused = client._release_dialog_handlers()
    if not unused or item.stash.get(CALL_FAILED_KEY, False):
        return
    for entry in unused:
        warnings.warn(
            QgisUnusedDialogHandlerWarning(f"{item.nodeid}: {_unused_message(entry, 'the test')}"),
            stacklevel=1,
        )


def release_kept_handlers(item: pytest.Item, client: Any, session: Any) -> bool:
    """前のテストで外せなかった dialog handler を、テスト本体の前に外す。

    Returns:
        False なら、session の QGIS が応答せず、残ったまま（起こし直せば消える）。
    """
    kept = getattr(client, "_kept_dialog_handlers", set)
    if not kept():
        return True
    silent = silent_of(item)
    with quick_calls(client, silent):
        client._release_dialog_handlers(kept_only=True)
    left = kept()
    if not left:
        return True
    logger.warning(
        "%s: a dialog handler registered by an earlier test is still in QGIS %s and may answer "
        "the dialogs of this test",
        item.nodeid,
        ", ".join(sorted(str(name) for name in left)),
    )
    session_id = getattr(getattr(session, "worker", None), "instance_id", None)
    if not isinstance(session, SessionQgis):
        return True  # 起こし直せない（dev モードなど）
    # 切れているだけの QGIS は、応答しないのとは違う（ここでは起こし直さない）
    return not any(name in silent for name in left if name in (None, session_id))


def _unexpected_messages(
    item: pytest.Item, client: Any, level: str, *, instance: str | None = None
) -> list[dict[str, Any]]:
    """call 中に記録された ``level`` 以上のメッセージから、許可リスト分を除く。"""
    messages = read_messages(client, Target(instance), min_level=level)
    rules = _message_check.rules_from_ini(
        item.config.getini("qgis_message_allowlist")
    ) + _message_check.rules_from_markers(item)
    return _message_check.unexpected(messages, rules)


def format_uncaught_exceptions(
    excs: list[dict[str, Any]], *, when: str = "during the call phase"
) -> str:
    """Worker 由来の例外レコード列を pytest の longrepr 用テキストに整形する。"""
    lines = [f"Worker recorded {len(excs)} uncaught exception(s) {when}:"]
    for i, e in enumerate(excs, 1):
        ts = e.get("ts", "<no-ts>")
        thread = e.get("thread", "<no-thread>")
        exc_type = e.get("type", "<unknown>")
        message = e.get("message", "")
        tb = e.get("traceback", "") or ""
        lines.append("")
        where = f"{thread}, QGIS {e['instance']}" if e.get("instance") else thread
        lines.append(f"--- [{i}] {exc_type} @ {ts} ({where}) ---")
        if message:
            lines.append(message)
        if tb:
            lines.append(tb.rstrip())
    return "\n".join(lines)


# これ以上の重さのメッセージは、Worker が別のバッファにも取っている
# （`qgis_puppeteer.qgis_tools.message_recorder`）
_SEVERE_LEVEL = "warning"


def read_messages(
    client: Any, target: Target, *, min_level: str | None = None
) -> list[dict[str, Any]]:
    """メッセージの記録を、軽いものにあふれて消えた警告も含めて読む。

    Worker は重いメッセージを別にも取っていて、``min_level`` に ``warning`` 以上を付けて
    聞いたときだけそちらを返す。付けずに聞くと、後から出た大量の軽いメッセージに
    押し出されたものが見えない。
    """
    wanted = {} if min_level is None else {"min_level": min_level}
    messages = client.get_recent_messages(**wanted, **target.options())
    if min_level not in (None, "info"):
        return messages
    known = {m.get("seq") for m in messages}
    more = [
        m
        for m in client.get_recent_messages(min_level=_SEVERE_LEVEL, **target.options())
        if m.get("seq") is not None and m.get("seq") not in known
    ]
    return sorted([*more, *messages], key=lambda m: m["seq"]) if more else messages


class QgisCheckSkippedWarning(UserWarning):
    """QGIS に聞けず、テストのあとの検査（未捕捉例外、メッセージ）ができなかった。

    検査していないだけで、テストが通ったことは変わらない。``-W
    error::pytest_qgis_puppeteer.plugin.QgisCheckSkippedWarning`` で失敗にもできる。
    """


def note_unanswered(item: pytest.Item, excinfo: pytest.ExceptionInfo[Any] | None) -> None:
    """テスト自身の呼び出しに応答しなかった QGIS を覚える。このテストでは、もう聞かない。"""
    client = try_get_automation_client(item)
    if client is None:
        return
    silent = silent_of(item)
    recorder = client.get_recorder() if hasattr(client, "get_recorder") else None
    if recorder is not None and any(a.error is None for a in recorder.actions()):
        # 始めに聞けなかった QGIS も、そのあとテストには応答した
        for name in answered_instances(client):
            silent.answered(name)
        silent.allow_again()
    unanswered, instance = unanswered_call(excinfo.value) if excinfo is not None else (False, None)
    if unanswered:
        silent.add(instance if instance is not None else get_default(client))


# QGIS がもう居ないことを表すコード。``instance_lost`` は、送ったあとで切れた
_QGIS_GONE_CODES = ("instance_not_found", "instance_disconnected", "instance_lost")


def _error_code(exc: BaseException) -> str | None:
    code = getattr(exc, "code", None)
    return None if code is None else error_code_value(code)


def add_unchecked(item: pytest.Item, setting: str, reason: str) -> None:
    """検査できなかった理由を積む。テストの報告を作るときに、まとめて知らせる。"""
    stash = getattr(item, "stash", None)
    if stash is None:
        logger.warning("%s: %s: %s", setting, item.nodeid, reason)
        return
    if UNCHECKED_KEY not in stash:
        stash[UNCHECKED_KEY] = []
    if (setting, reason) not in stash[UNCHECKED_KEY]:
        stash[UNCHECKED_KEY].append((setting, reason))


class QgisExceptionOutsideTestWarning(UserWarning):
    """テスト本体の外（QGIS の起動、fixture の準備と後片付け）で、未捕捉例外が記録された。

    どのテストのせいかを決められないので、テストは落とさない。``-W
    error::pytest_qgis_puppeteer.plugin.QgisExceptionOutsideTestWarning`` で失敗にもできる。
    """


def _reported(config: pytest.Config) -> set[tuple[Any, ...]]:
    found = getattr(config, CONFIG_ATTR_REPORTED, None)
    if found is None:
        found = set()
        setattr(config, CONFIG_ATTR_REPORTED, found)
    return found


def _not_reported(item: pytest.Item, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """前に報告していない記録。返したものは、報告したことにする。

    pytest の ``subtests`` では、1 つのテストの本体の間に何度も調べる。QGIS の記録は
    次のテストまで残るので、そのままだと同じ 1 件で後の subtest が全部落ちる。
    """
    seen = _reported(item.config)
    fresh = []
    for record in records:
        # 通し番号は QGIS ごとで、起こし直すと 1 に戻るので、時刻なども見る
        key = tuple(record.get(k) for k in ("seq", "ts", "type", "message", "thread"))
        if key not in seen:
            seen.add(key)
            fresh.append(record)
    return fresh


def clear_exceptions_before_call(
    item: pytest.Item, client: Any, targets: Targets
) -> list[dict[str, Any]]:
    """未捕捉例外の記録を消し、消せた QGIS を覚える（終わりに居なければ落ちたと分かる）。

    Returns:
        消した記録のうち、まだどこにも報告していないもの（起動や fixture の間に出た）。
    """
    cleared: set[str] = set()
    unreachable: set[str] = set()
    outside: list[dict[str, Any]] = []
    several = len(targets.ask) > 1
    for target in targets.ask:
        try:
            left = client.get_recent_exceptions(**target.options())
            if left:
                client.clear_recent_exceptions(**target.options())
                fresh = _not_reported(item, left)
                outside += [{**e, "instance": target.instance} for e in fresh] if several else fresh
        except Exception as exc:  # noqa: BLE001 - 通信失敗で test を落とすのは過剰
            logger.debug(
                "clear_recent_exceptions() failed before %s call", item.nodeid, exc_info=True
            )
            if _error_code(exc) in _QGIS_GONE_CODES:
                unreachable |= target.names
        else:
            cleared |= target.names
    stash = getattr(item, "stash", None)
    if stash is not None:
        stash[EXCEPTIONS_CLEARED_KEY] = cleared
        stash[EXCEPTIONS_UNREACHABLE_KEY] = unreachable
    return outside


def warn_exceptions_outside_test(item: pytest.Item, excs: list[dict[str, Any]], mask: Any) -> None:
    """本体の外で出た例外を、pytest の最後の警告のまとめに出す。"""
    if excs:
        when = "before this test's body: while QGIS started, or in fixtures"
        text = mask(format_uncaught_exceptions(excs, when=when))
        warnings.warn(QgisExceptionOutsideTestWarning(f"{item.nodeid}: {text}"), stacklevel=1)


def clear_messages_before_call(item: pytest.Item, client: Any, targets: Targets) -> None:
    """メッセージの記録を消す。"""
    for target in targets.ask:
        try:
            client.clear_recent_messages(**target.options())
        except Exception as exc:  # noqa: BLE001
            # 頼まれて有効にした判定なので、黙らない。消せていないと前の
            # テストのメッセージで落ちうる
            logger.warning(
                "clear_recent_messages() failed before %s call; messages from "
                "earlier tests may be counted",
                item.nodeid,
                exc_info=True,
            )
            if _error_code(exc) not in _QGIS_GONE_CODES:
                add_unchecked(
                    item,
                    "qgis_fail_on_message_level",
                    "could not clear the messages recorded before the test, so they may be "
                    f"counted: {type(exc).__name__}: {exc}",
                )


@dataclass
class _UncaughtCheck:
    """テストのあとに未捕捉例外を照会した結果。"""

    exceptions: list[dict[str, Any]]
    # 照会できなかった理由
    problems: list[str]
    # テストの間に落ちた（切れた）QGIS
    lost: list[str]


def check_uncaught_exceptions(item: pytest.Item, client: Any, targets: Targets) -> _UncaughtCheck:
    """テストの間に QGIS が記録した未捕捉例外を集め、落ちた QGIS を見つける。

    テストの始めに居た QGIS（と、テストが宛先にした QGIS）が居なくなっていたら、
    `_probe_gone_qgis` で、落ちたのか閉じたのかを見分ける。pytest の側から止めた
    QGIS（起こし直し、``spawn_qgis`` の終わり）は数えない。
    """
    from pytest_qgis_puppeteer.spawn import was_stopped

    stash = getattr(item, "stash", None)
    watched: set[str] = stash.get(EXCEPTIONS_CLEARED_KEY, set()) if stash is not None else set()
    unreachable: set[str] = (
        stash.get(EXCEPTIONS_UNREACHABLE_KEY, set()) if stash is not None else set()
    )
    result = _UncaughtCheck(
        exceptions=[],
        problems=[f"QGIS {name} is not responding" for name in sorted(targets.unresponsive)],
        lost=[],
    )
    several = len(targets.ask) > 1
    checked = set(targets.unresponsive)
    gone: set[str] = set()
    for target in targets.ask:
        try:
            excs = client.get_recent_exceptions(**target.options())
        except Exception as exc:  # noqa: BLE001 - 取得失敗だけではテストを落とさない
            if _error_code(exc) in _QGIS_GONE_CODES:
                # 始めから居なかったなら、このテストのせいではない
                gone |= target.names
                continue
            result.problems.append(f"{type(exc).__name__}: {exc}")
            checked |= target.names
        else:
            excs = _not_reported(item, excs)
            result.exceptions += (
                [{**e, "instance": target.instance} for e in excs] if several else excs
            )
            checked |= target.names
    for name in sorted((watched | gone) - checked):
        if was_stopped(name):
            continue
        if name in unreachable:
            result.problems.append(f"QGIS {name} was already gone before the test")
            continue
        _probe_gone_qgis(item, client, name, result)
    return result


def _probe_gone_qgis(item: pytest.Item, client: Any, name: str, result: _UncaughtCheck) -> None:
    """居なくなった QGIS が、落ちたのか、ふつうに閉じたのかを Hub に聞いて ``result`` に足す。

    急に切れた QGIS は、Hub がしばらく覚えている（``instance_disconnected``）。ふつうに
    閉じた QGIS は別れの挨拶を送るので、すぐ忘れられる（``instance_not_found``）。
    閉じることを確かめるテストでもそうなるので、後の方は落とさずに知らせるだけにする。
    """
    code: str | None = None
    for attempt in range(2):
        if attempt:
            # 切れた直後は、別れの挨拶がまだ Hub に届いていないことがある
            time.sleep(0.3)
        try:
            result.exceptions += _not_reported(item, client.get_recent_exceptions(instance=name))
            return
        except Exception as exc:  # noqa: BLE001
            code = _error_code(exc)
            if code not in _QGIS_GONE_CODES:
                result.problems.append(f"{type(exc).__name__}: {exc}")
                return
    if code == "instance_not_found":
        result.problems.append(
            f"QGIS {name} is not connected to the Hub any more (did it close during the test?)"
        )
    else:
        result.lost.append(name)


def check_messages(
    item: pytest.Item, client: Any, targets: Targets, level: str
) -> list[dict[str, Any]]:
    """判定に引っかかるメッセージを、QGIS ごとに集める。"""
    bad: list[dict[str, Any]] = []
    several = len(targets.ask) > 1
    for target in targets.ask:
        try:
            found = _unexpected_messages(item, client, level, instance=target.instance)
        except Exception as exc:  # noqa: BLE001 - 取得失敗でテストは落とさない
            # ただし黙って素通りにもしない。Worker が古くてコマンドを持たない等で
            # 判定が毎回できていないのに、緑に見え続けるのを避ける
            logger.debug("qgis_fail_on_message_level check failed", exc_info=True)
            add_unchecked(item, "qgis_fail_on_message_level", f"{type(exc).__name__}: {exc}")
            continue
        found = _not_reported(item, found)
        bad += [{**m, "instance": target.instance} for m in found] if several else found
    for name in sorted(targets.unresponsive):
        add_unchecked(item, "qgis_fail_on_message_level", f"QGIS {name} is not responding")
    return bad


def format_lost_qgis(lost: list[str]) -> str:
    return (
        f"QGIS was lost during the test ({', '.join(lost)}): its connection to the Hub dropped "
        "without QGIS closing normally, so it probably crashed or was killed. "
        "If the test kills QGIS on purpose, start that QGIS with `with spawn_qgis(...)` in "
        "the test."
    )
