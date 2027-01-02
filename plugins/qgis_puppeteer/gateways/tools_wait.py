"""``qgis_wait_for``：QGIS の画面が条件を満たすまで待つツール。"""

from __future__ import annotations

import time
from typing import Annotated, Any, Optional

from qgis_puppeteer import waiting
from qgis_puppeteer.client import AutomationClient, RequestError
from qgis_puppeteer.deadline import Deadline
from qgis_puppeteer.gateways._mcp_server import CallToolResult, Context, Field
from qgis_puppeteer.gateways.calls import (
    QUERY_HINT,
    InstanceArg,
    ToolDecorator,
    ToolResult,
    resolve_target,
    with_client,
)
from qgis_puppeteer.gateways.connection import gateway_of
from qgis_puppeteer.gateways.results import error_result, format_result, request_error_result
from qgis_puppeteer.protocol import error_code_value
from qgis_puppeteer.selector_match import live_only_keys, selector_problem
from qgis_puppeteer.waiting import WaitUntil

# qgis_wait_for の既定と上限（秒）、確かめる間隔。既定と間隔は pytest の expect と同じ。
WAIT_FOR_DEFAULT_TIMEOUT_S: float = 5.0

WAIT_FOR_MAX_TIMEOUT_S: float = 120.0

WAIT_FOR_POLL_INTERVAL_S: float = 0.25


def _invalid_selector_result(check: dict[str, Any]) -> CallToolResult | None:
    """QGIS が selector の書き間違いで断った ``qgis_check_actionability`` を tool error にする。

    その結果も ``exists`` / ``visible`` は False なので、そのまま読むと「消えた」「0 件」と
    みなしてしまう。
    """
    diagnostics = check.get("diagnostics") or {}
    if diagnostics.get("reason") != "invalid_selector":
        return None
    message = str(diagnostics.get("message") or "invalid selector")
    return error_result({"error": {"code": "invalid_selector", "message": message}})


async def _wait_for(
    client: AutomationClient,
    target: str | None,
    until: str,
    selector: dict[str, Any] | None,
    expected: Any,
    title_contains: str | None,
    timeout_s: float,
) -> str | CallToolResult:
    """``qgis_wait_for`` の本体。条件を満たすか時間切れまで QGIS に問い合わせ続ける。

    判定は :mod:`qgis_puppeteer.waiting`。QGIS 側の business error（RequestError）は
    呼び出し側で tool error にする。時間切れは TimeoutError にしない（`with_client` が
    接続切れと取り違えるので、ここで結果にする）。引数の組み合わせは
    ``waiting.validate`` を通っている（selector が無いのは窓の条件だけ）。
    """
    if selector is not None and until in waiting.NODE_CONDITIONS:
        keys = live_only_keys(selector)
        if keys:
            return error_result(
                {
                    "error": {
                        "code": "invalid_params",
                        "message": (
                            f"selector keys {keys} are not in snapshots, and until={until!r} "
                            "reads the widget from a snapshot; pick it by object_name, class, "
                            "title or text instead"
                        ),
                    }
                }
            )

    started = time.monotonic()
    deadline = Deadline(timeout_s)
    observed: dict[str, Any] = {}

    async def ask(command: str, params: dict[str, Any]) -> Any:
        timeout_ms = int(deadline.to_answer() * 1000)
        return await client.call(command, params, instance=target, timeout_ms=timeout_ms)

    def timed_out(reason: str) -> CallToolResult:
        details: dict[str, Any] = {"until": until, "timeout_s": timeout_s}
        if expected is not None:
            details["expected"] = expected
        if title_contains is not None:
            details["title_contains"] = title_contains
        details["observed"] = observed
        message = f"until={until!r} was not met within {timeout_s}s{reason}"
        return error_result(
            {"error": {"code": "wait_timeout", "message": message, "details": details}}
        )

    snapshot_params = {"max_depth": 8, "include_invisible": False}
    try:
        async for _ in deadline.polls_async(WAIT_FOR_POLL_INTERVAL_S):
            if selector is not None and until in waiting.CHECK_CONDITIONS | waiting.NODE_CONDITIONS:
                check = await ask("qgis_check_actionability", {"selector": selector})
                refused = _invalid_selector_result(check)
                if refused is not None:
                    return refused
                if waiting.is_ambiguous(check):
                    diagnostics = check.get("diagnostics") or {}
                    return error_result(
                        {
                            "error": {
                                "code": "selector_ambiguous",
                                "message": (
                                    f"selector matched {diagnostics.get('match_count')} widgets; "
                                    "add index or narrow the selector"
                                ),
                                "details": {
                                    "match_count": diagnostics.get("match_count"),
                                    "candidates": diagnostics.get("candidates"),
                                },
                            }
                        }
                    )
                if until in waiting.CHECK_CONDITIONS:
                    observed = {k: v for k, v in check.items() if k != "geometry"}
                    matched = waiting.evaluate_check(until, check)
                else:
                    snapshot = await ask(
                        "qgis_snapshot_ui", {**snapshot_params, "include_main_window": True}
                    )
                    found, value = waiting.read_node(until, snapshot, selector)
                    observed = {"found": found, "value": value}
                    matched = waiting.evaluate_node(until, value, expected, found=found)
            elif selector is not None and until in waiting.COUNT_CONDITIONS:
                check = await ask(
                    "qgis_check_actionability", {"selector": waiting.count_selector(selector)}
                )
                refused = _invalid_selector_result(check)
                if refused is not None:
                    return refused
                count = waiting.count_from_check(check)
                observed = {"count": count}
                matched = count == expected
            else:
                snapshot = await ask(
                    "qgis_snapshot_ui", {**snapshot_params, "include_main_window": False}
                )
                window = waiting.read_window(until, snapshot)
                observed = {
                    "modal" if until.startswith("modal") else "popup": waiting.window_summary(
                        window
                    )
                }
                matched = waiting.evaluate_window(until, window, title_contains)

            if matched:
                return format_result(
                    {
                        "ok": True,
                        "until": until,
                        "waited_s": round(time.monotonic() - started, 2),
                        "observed": observed,
                    }
                )
    except RequestError as e:
        if error_code_value(e.code) != "instance_timeout":
            raise
        return timed_out("; QGIS did not answer in the meantime, so it is busy or hung")
    return timed_out("")


def register(tool: ToolDecorator) -> None:
    @tool(title="状態が変わるまで待つ", annotations=QUERY_HINT)
    async def qgis_wait_for(
        ctx: Context,
        until: Annotated[
            WaitUntil,
            Field(
                description=(
                    "待つ条件。selector の widget が visible / hidden（見えない・無い）/ "
                    "enabled / disabled（あって無効。無ければ満たさない）/ actionable"
                    "（押せる）/ editable（値を入れられる）"
                    "になる。count は見えている widget の数が expected になる（0 で全部"
                    "閉じた。複数に当たる selector でよい）。text / text_contains は"
                    "文字が expected と一致する / を含む。value は値が expected になる。"
                    "checked / unchecked（チェックの状態が無い部品はどちらも満たさない）。"
                    "row_count は表・ツリー・リストの行数が expected。"
                    "text から row_count までは widget が無ければ満たさない"
                    "（observed.found=false）。"
                    "modal / modal_closed、popup / popup_closed はモーダルの窓・"
                    "ポップアップのメニューが出る / 閉じる（selector は付けない）。"
                )
            ),
        ],
        selector: Annotated[
            Optional[dict[str, Any]],
            Field(
                description=(
                    "対象ウィジェットの指定（qgis_click_widget と同じ形）。modal / "
                    "modal_closed / popup / popup_closed 以外では必須。text / "
                    "text_contains / value / checked / unchecked / row_count は "
                    "snapshot で探すので window / class_inherits は使えない。"
                )
            ),
        ] = None,
        expected: Annotated[
            Any,
            Field(
                description=(
                    "比べる値。count と row_count は数、text と text_contains は文字、"
                    "value は qgis_fill / qgis_select に入れるのと同じ形の値。"
                    "ほかの条件では付けない。"
                )
            ),
        ] = None,
        title_contains: Annotated[
            Optional[str],
            Field(
                description=(
                    "modal / popup で、題名にこれを含む窓・メニューだけを待つ。省くとどれでもよい。"
                )
            ),
        ] = None,
        timeout_s: Annotated[
            float,
            Field(description="待つ上限秒。", gt=0, le=WAIT_FOR_MAX_TIMEOUT_S),
        ] = WAIT_FOR_DEFAULT_TIMEOUT_S,
        instance: InstanceArg = None,
    ) -> ToolResult:
        """QGIS の UI が条件を満たすまで待つ。

        qgis_snapshot_ui を呼び直して確かめる代わりに使う。条件は 0.25 秒ごとに
        確かめ、満たせば ok と待った秒数、最後に見たもの（observed）を返す。
        timeout_s までに満たさなければ isError と code=wait_timeout で、最後に
        見たものを details.observed に返す。selector が複数の widget に当たって
        1 つに決まらないと、待たずに code=selector_ambiguous（count を除く）。

        wait=false で押したボタンが窓を開く・閉じるのを待つ、処理が終わって
        ボタンが押せるようになるのを待つ、といった使い方をする。条件の意味は
        pytest の expect(locator).to_*() と同じなので、記録（qgis_record_*）
        から pytest に書き起こすときはそちらに置き換えられる。
        """
        if selector is not None:
            problem = selector_problem(selector)
            if problem is not None:
                return error_result({"error": {"code": "invalid_selector", "message": problem}})
        problem = waiting.validate(until, selector, expected, title_contains)
        if problem is not None:
            return error_result({"error": {"code": "invalid_params", "message": problem}})
        gateway = gateway_of(ctx)
        target = resolve_target(gateway, instance)

        async def op(client: AutomationClient) -> str | CallToolResult:
            try:
                return await _wait_for(
                    client, target, until, selector, expected, title_contains, timeout_s
                )
            except RequestError as e:
                return request_error_result(e)
            except ValueError as e:  # selector の書き間違い。待っても直らない
                return error_result({"error": {"code": "invalid_selector", "message": str(e)}})

        return await with_client(gateway, op)
