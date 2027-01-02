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
from qgis_puppeteer.selector_match import selector_problem
from qgis_puppeteer.waiting import WaitUntil

# qgis_wait_for の既定と上限（秒）、確かめる間隔。既定と間隔は pytest の expect と同じ。
WAIT_FOR_DEFAULT_TIMEOUT_S: float = 5.0

WAIT_FOR_MAX_TIMEOUT_S: float = 120.0

WAIT_FOR_POLL_INTERVAL_S: float = 0.25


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
    started = time.monotonic()
    deadline = Deadline(timeout_s)
    observed: dict[str, Any] = {}

    async def ask(command: str, params: dict[str, Any]) -> Any:
        return await client.call(command, params, instance=target, timeout_s=deadline.to_answer())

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

    state: dict[str, Any] = {}
    what = waiting.fact_of(until)
    try:
        async for _ in deadline.polls_async(WAIT_FOR_POLL_INTERVAL_S):
            if selector is not None:
                state = await ask("qgis_inspect_widget", {"selector": selector})
                matched = waiting.evaluate(until, state, expected)
                observed = _observed(what, state)
            else:
                params = {"max_depth": 8, "include_invisible": False, "include_main_window": False}
                window = waiting.read_window(until, await ask("qgis_snapshot_ui", params))
                matched = waiting.evaluate_window(until, window, title_contains)
                kind = "modal" if until.startswith("modal") else "popup"
                observed = {kind: waiting.window_summary(window)}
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
    if selector is None:
        return timed_out("")
    if waiting.undecided_by_ambiguity(state, what):
        found = waiting.ambiguity(state)
        message = (
            f"the selector, or the parent or window it names, matched {found['match_count']} "
            "widgets; add index or narrow the selector"
        )
        return error_result(
            {"error": {"code": "selector_ambiguous", "message": message, "details": found}}
        )
    reason = waiting.why_unknown(state, what)
    return timed_out("" if reason is None else f": {reason}")


def _observed(what: str, state: dict[str, Any]) -> dict[str, Any]:
    """結果に添える、最後に見たもの。"""
    if what == "count":
        return {"count": state.get("count")}
    if what in ("visible", "enabled", "actionable", "editable"):
        return {k: v for k, v in state.items() if k not in ("success", "geometry")}
    seen = waiting.read(state, what)
    found = state.get("status") == "found"
    return {"found": found, "value": None if seen is waiting.UNKNOWN else seen}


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
                    "checked / unchecked（チェックの状態が無い部品と、一部だけチェックの部品"
                    '（checked が "partial"）は、どちらも満たさない）。'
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
                    "modal_closed / popup / popup_closed 以外では必須。"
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
        見たものを details.observed に返す。selector が複数の見えている widget に
        当たったままなら、code=selector_ambiguous（count を除く）。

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
