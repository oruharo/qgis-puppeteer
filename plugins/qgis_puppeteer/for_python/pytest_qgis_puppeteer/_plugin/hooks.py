"""pytest の hook。順番だけを決めて、中身はほかのモジュールに任せる。"""

from __future__ import annotations

import json
import logging
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

from pytest_qgis_puppeteer import _leftover, _message_check
from pytest_qgis_puppeteer._environments import (
    EnvironmentsConfig,
    EnvironmentSpec,
    check_env_markers,
    filter_items_by_env_marker,
    find_environments_toml,
    find_unmarked_items,
    load_environments,
    parent_allows_children,
    parse_env_arg,
    resolve_active_env,
)
from pytest_qgis_puppeteer._plugin.bundle import (
    dump_diagnostic_bundle,
    resolve_diag_capture_screenshots,
)
from pytest_qgis_puppeteer._plugin.checks import (
    add_unchecked,
    check_messages,
    check_uncaught_exceptions,
    clear_exceptions_before_call,
    clear_messages_before_call,
    format_lost_qgis,
    format_uncaught_exceptions,
    note_unanswered,
    release_kept_handlers,
    warn_exceptions_outside_test,
)
from pytest_qgis_puppeteer._plugin.env_report import ensure_env_session_start, write_env_stats
from pytest_qgis_puppeteer._plugin.env_runs import (
    print_envs_and_exit,
    record_envs_not_run,
    run_envs_and_aggregate,
)
from pytest_qgis_puppeteer._plugin.leftover import take_leftover_baseline
from pytest_qgis_puppeteer._plugin.restart import resolve_auto_fresh_after_failure
from pytest_qgis_puppeteer._plugin.settings import (
    hub_address,
    is_dev_mode,
    resolve_fail_on_message_level,
    resolve_fail_on_uncaught_exception,
    resolve_qgis_args,
    resolve_qgis_command,
    resolve_startup_timeout,
)
from pytest_qgis_puppeteer._plugin.state import (
    CALL_FAILED_KEY,
    CONFIG_ATTR_ACTIVE_ENV,
    CONFIG_ATTR_ENV_CONFIG,
    CONFIG_ATTR_MERGED_JUNIT,
    CONFIG_ATTR_META_ENVS,
    CONFIG_ATTR_PRIOR_TEST_FAILED,
    CONFIG_ATTR_RESTART_SESSION_QGIS,
    CONFIG_ATTR_SESSION_QGIS,
    CONFIG_ATTR_STARTUP_PROBLEMS,
    LEFTOVER_BASELINE_KEY,
    ROUTE_AT_CALL_KEY,
    STARTUP_KEY,
    WORKEROUTPUT_STARTUP_PROBLEMS,
    get_active_env,
    secrets_of,
    silent_of,
    targets_of,
    try_get_automation_client,
    uses_automation_client,
)
from pytest_qgis_puppeteer._plugin.verdict import body_raised, report_problem, report_unchecked
from pytest_qgis_puppeteer._report_secrets import mask_report, mask_repr, secrets_in
from pytest_qgis_puppeteer._routing import get_default, quick_calls, usable
from pytest_qgis_puppeteer._settings import check_marker_arguments, dev_mode_enabled

logger = logging.getLogger(__name__)


def pytest_addhooks(pluginmanager: pytest.PytestPluginManager) -> None:
    """``pytest_qgis_ready`` / ``pytest_qgis_before_spawn`` を登録する（#19 / #29）。"""
    from pytest_qgis_puppeteer import hookspecs

    pluginmanager.add_hookspecs(hookspecs)


def pytest_configure(config: pytest.Config) -> None:
    """marker 登録 + qgis_environments.toml ロード + active env 解決。

    `qgis_environments.toml` 不在は許容（後方互換）。`--qgis-env` 指定時に toml 不在なら
    UsageError。
    """
    # 残った状態の項目の綴り違いは、テストを回す前に知らせる（#28）
    _leftover.configured_items(config)
    config.pluginmanager.register(_InterruptReport(config), "qgis_puppeteer_interrupt_report")
    config.addinivalue_line(
        "markers",
        "qgis_env(*names): assign this test to one or more QGIS environments "
        "declared in qgis_environments.toml. Tests are filtered by --qgis-env=<name>.",
    )
    config.addinivalue_line(
        "markers",
        "fresh_qgis(args=[...], env={...}): spawn a brand-new QGIS for this test "
        "only, on top of the active env's args/env. The qgis fixture is routed "
        "to the new worker via qgis_client.use_instance(...). After the "
        "test, the fresh worker is killed and routing is restored.",
    )
    config.addinivalue_line(
        "markers",
        "qgis_allow_message(pattern=None, *, tag=None, source=None): ignore matching "
        "QgsMessageLog messages for qgis_fail_on_message_level in this test. "
        "pattern is a regex searched in the message; source is 'log' or "
        "'message_bar'.",
    )
    config.addinivalue_line(
        "markers",
        "qgis_leftover_expected(*items, reason=None): this test is known to leave "
        "these qgis_leftover_fail / qgis_leftover_warn items behind; they are "
        "not reported. If none of them is left, QgisLeftoverWarning says so.",
    )
    config.addinivalue_line(
        "markers",
        "qgis_restart_before: restart the session QGIS before this test. "
        "pytest_qgis_ready is then called with kind='restart'. No effect on "
        "fresh_qgis tests, in dev mode, or with an overridden qgis_process.",
    )
    # 綴りを誤った ini で黙って判定が無効になるのを避け、起動時に止める
    try:
        _message_check.parse_fail_level(config.getini("qgis_fail_on_message_level"))
        _message_check.rules_from_ini(config.getini("qgis_message_allowlist"))
        dev_mode_enabled()
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc
    for name in ("qgis_args", "qgis_command"):
        try:
            config.getini(name)
        except ValueError as exc:  # 引用符が閉じていない（pytest が引数に分けるときに出す）
            raise pytest.UsageError(f"{name}: cannot split the value: {exc}") from exc
    resolve_diag_capture_screenshots(config)
    resolve_auto_fresh_after_failure(config)
    resolve_fail_on_uncaught_exception(config)
    resolve_startup_timeout(config)
    resolve_qgis_args(config)
    resolve_qgis_command(config)
    hub_address(config)

    rootpath = Path(str(config.rootpath))
    toml_path = find_environments_toml(rootpath)
    envs_config: EnvironmentsConfig | None = None
    if toml_path is not None:
        try:
            envs_config = load_environments(toml_path)
        except ValueError as exc:
            raise pytest.UsageError(f"qgis_environments.toml: {exc}") from exc
        logger.info(
            "Loaded qgis_environments.toml: %d env(s) from %s",
            len(envs_config.environments),
            toml_path,
        )
    setattr(config, CONFIG_ATTR_ENV_CONFIG, envs_config)

    # ADR-0003 Phase 4: --qgis-list-envs は他 option を評価する前に処理して exit する
    if config.getoption("qgis_list_envs", default=False):
        print_envs_and_exit(envs_config)
        return  # 実際は pytest.exit で帰ってこないが defensive

    # ADR-0003 Phase 2: --qgis-env 値をモード判定（none/single/multi/all）
    cli_env_raw = config.getoption("qgis_env", default=None)
    try:
        mode, names = parse_env_arg(cli_env_raw)
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc

    # toml 不在 + --qgis-env 指定（任意モード）→ error
    if envs_config is None:
        if mode != "none":
            raise pytest.UsageError(
                f"--qgis-env={cli_env_raw!r} was given but qgis_environments.toml was not "
                f"found under {rootpath}"
            )
        setattr(config, CONFIG_ATTR_META_ENVS, None)
        setattr(config, CONFIG_ATTR_ACTIVE_ENV, None)
        return

    # multi / all → meta-parent モード。env 名を確定して flag を立てるだけ。
    # 実際の子 invocation 起動は pytest_sessionfinish で行う（ADR-0003 Approach (b)）。
    if mode in ("multi", "all"):
        if mode == "all":
            env_names: tuple[str, ...] = tuple(e.name for e in envs_config.environments)
        else:
            env_names = names
            available = {e.name for e in envs_config.environments}
            unknown = [n for n in env_names if n not in available]
            if unknown:
                avail = ", ".join(sorted(available))
                raise pytest.UsageError(
                    f"--qgis-env: unknown environment(s) {unknown!r} (available: {avail})"
                )
        setattr(config, CONFIG_ATTR_META_ENVS, env_names)
        setattr(config, CONFIG_ATTR_ACTIVE_ENV, None)
        logger.info(
            "Meta-parent mode: will dispatch %d env(s) sequentially: %s",
            len(env_names),
            ", ".join(env_names),
        )
        return

    # single / none → Phase 1 経路
    setattr(config, CONFIG_ATTR_META_ENVS, None)
    cli_single_name = names[0] if mode == "single" else None
    active_env = resolve_active_env(envs_config, cli_env_name=cli_single_name)
    setattr(config, CONFIG_ATTR_ACTIVE_ENV, active_env)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """``--qgis-env=<name>`` に基づき item を絞り込む。

    `qgis_environments.toml` 不在時は no-op（後方互換）。`strategy="fail"` で marker 無し
    item があれば UsageError。定義に無い env を挙げた marker も UsageError。

    Phase 2 meta-parent モードでは親 invocation で **全 item を deselect** する
    （実テストは ``pytest_sessionfinish`` で env ごとに子 invocation を立てて回す）。
    """
    # 残った状態の印の綴り違いは、テストを回す前に知らせる（#31）
    for item in items:
        _leftover.expected_items(item)
        # ほかの印の書き間違いも同じ。黙って捨てると、頼んだのと違う QGIS で緑になる
        try:
            check_marker_arguments(item)
            _message_check.rules_from_markers(item)
        except ValueError as exc:
            raise pytest.UsageError(str(exc)) from exc

    envs_config: EnvironmentsConfig | None = getattr(config, CONFIG_ATTR_ENV_CONFIG, None)
    if envs_config is not None:
        # 書き間違えた印のテストは黙って抜けるので、回す前に止める
        check_env_markers(items, envs_config)

    # Phase 2: meta-parent では親が 1 件も走らないようにする
    meta_envs: tuple[str, ...] | None = getattr(config, CONFIG_ATTR_META_ENVS, None)
    if meta_envs is not None:
        if items:
            config.hook.pytest_deselected(items=list(items))
            items[:] = []
        return

    if envs_config is None:
        return  # toml 無し → 全 item をそのまま通す
    active_env: EnvironmentSpec | None = getattr(config, CONFIG_ATTR_ACTIVE_ENV, None)

    strategy = envs_config.default.strategy
    if strategy == "fail":
        unmarked = find_unmarked_items(items)
        if unmarked:
            names = ", ".join(item.nodeid for item in unmarked[:5])
            more = "" if len(unmarked) <= 5 else f" (and {len(unmarked) - 5} more)"
            raise pytest.UsageError(
                f"[default_environment] strategy='fail' but the following tests "
                f"have no @pytest.mark.qgis_env marker: {names}{more}"
            )

    selected, deselected = filter_items_by_env_marker(
        items, active_env=active_env, strategy=strategy
    )
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = selected


def pytest_sessionstart(session: pytest.Session) -> None:
    """ADR-0003 Phase 3: child 側で session 開始時刻を ``_env_stats.json`` 用に記録する。

    meta-parent では active_env が None なので何もしない。single-env / meta-child の
    両方で呼ばれるが、 ``ensure_env_session_start`` は冪等。
    """
    config = session.config
    if get_active_env(config) is None:
        return
    ensure_env_session_start(config)


@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """meta-parent モードで env ごとの子 invocation を順次起動し、exit code を集約する。

    ADR-0003 Approach (b) §"親 invocation の finalize 注意点":

    - ``pytest_configure`` で ``sys.exit`` してしまうと親の ``pytest_unconfigure`` が
      skip され、cov / cacheprovider の finalize が漏れる
    - 対策: ``pytest_configure`` では flag を立てるだけ、子 invocation は
      ``pytest_sessionfinish`` で起動、最後に ``session.exitstatus`` を上書き
    - ``tryfirst=True`` で他 plugin より先に走らせ、子 invocation 完了後に親側の
      finalize 群（pytest-cov 等）が動くようにする

    Phase 3: child 側では active_env が解決されている場合に ``_env_stats.json`` を
    書き出す（meta-parent / single-env 共通）。meta-parent 自身では env stats は
    書かない（単に dispatch 役）。

    meta-parent 以外（single-env / 通常）では meta-dispatch 部分は no-op。

    pytest-xdist の worker では、どちらもしない（親が 1 回だけする）。起動の間の
    メッセージの問題だけ、親に渡す（`pytest_testnodedown`）。
    """
    del exitstatus  # session.exitstatus を直接書き換えるので未使用
    config = session.config
    if _is_xdist_worker(config):
        problems = getattr(config, CONFIG_ATTR_STARTUP_PROBLEMS, None)
        if problems:
            # 渡せるのは基本の型だけなので、文字列にする
            config.workeroutput[WORKEROUTPUT_STARTUP_PROBLEMS] = json.dumps(  # pyright: ignore[reportAttributeAccessIssue]
                problems, default=str
            )
        return
    meta_envs: tuple[str, ...] | None = getattr(config, CONFIG_ATTR_META_ENVS, None)

    # #15: QGIS の起動の間に判定に引っかかったメッセージがあれば、テストが全部
    # 通っていても session を失敗にする（中身は pytest_terminal_summary が出す）
    if (
        not meta_envs
        and getattr(config, CONFIG_ATTR_STARTUP_PROBLEMS, None)
        and session.exitstatus == pytest.ExitCode.OK
    ):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED

    # Phase 3: child 側 (single-env / meta-child) で _env_stats.json を書き出す
    if not meta_envs:
        try:
            write_env_stats(config, exitstatus=session.exitstatus)
        except Exception:  # noqa: BLE001 - stats dump は best-effort
            logger.warning("Failed to write _env_stats.json", exc_info=True)
        return

    if not parent_allows_children(
        session.exitstatus,
        continue_on_collection_errors=bool(
            getattr(config.option, "continue_on_collection_errors", False)
        ),
    ):
        # Ctrl+C や collection の失敗で親が終わった。子の結果で上書きせず、そのまま返す
        logger.warning(
            "Meta-parent: pytest stopped with exit code %d before running the envs; not run: %s",
            session.exitstatus,
            ", ".join(meta_envs),
        )
        record_envs_not_run(config, meta_envs, exitstatus=session.exitstatus)
        return

    aggregated = run_envs_and_aggregate(config, meta_envs)
    session.exitstatus = aggregated


def _is_xdist_worker(config: pytest.Config) -> bool:
    """pytest-xdist が並列実行のために起こした pytest か（``workerinput`` を持つ）。"""
    return hasattr(config, "workerinput")


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: Any, error: Any) -> None:
    """pytest-xdist の worker から、起動の間のメッセージの問題を受け取る（親の側）。

    worker の終了コードと最後のまとめは画面に出ないので、親で失敗にして出す。
    """
    del error
    raw = (getattr(node, "workeroutput", None) or {}).get(WORKEROUTPUT_STARTUP_PROBLEMS)
    if not raw:
        return
    worker = getattr(getattr(node, "gateway", None), "id", "?")
    problems: list[dict[str, Any]] = getattr(node.config, CONFIG_ATTR_STARTUP_PROBLEMS, [])
    problems += [{**p, "qgis": f"{p['qgis']} on xdist worker {worker}"} for p in json.loads(raw)]
    setattr(node.config, CONFIG_ATTR_STARTUP_PROBLEMS, problems)


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config: pytest.Config) -> None:
    """複数の env を回した親で、まとめた JUnit XML を書き出す。

    pytest 自身の junitxml は ``pytest_sessionfinish`` で、親の（テストが 0 件の）
    レポートを同じパスに書く。それより後の ``pytest_unconfigure`` で上書きする。
    """
    merged = getattr(config, CONFIG_ATTR_MERGED_JUNIT, None)
    if merged is None:
        return
    path, tree = merged
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tree.write(path, encoding="utf-8", xml_declaration=True)
    except OSError:
        logger.warning("Failed to write the merged JUnit XML to %s", path, exc_info=True)
        return
    logger.info("Wrote the JUnit XML of %d env(s) to %s", len(tree.getroot()), path)


def pytest_terminal_summary(terminalreporter: Any, exitstatus: int, config: pytest.Config) -> None:
    """QGIS の起動の間に判定に引っかかったメッセージを、最後のまとめに出す（#15）。"""
    del exitstatus
    problems = getattr(config, CONFIG_ATTR_STARTUP_PROBLEMS, None)
    if not problems:
        return
    terminalreporter.section("QGIS startup messages", sep="=", red=True, bold=True)
    for problem in problems:
        terminalreporter.line(problem["qgis"] + ":")
        text = _message_check.format_messages(
            problem["messages"], problem["level"], phase="while QGIS started", markers=False
        )
        for line in text.splitlines():
            terminalreporter.line("  " + line)
    terminalreporter.line(
        "No test failed because of these, but the session exit status is set to failed."
    )


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, Any, None]:
    """test の call phase 直前に Worker 側の例外バッファをクリアする（ADR-0002 §17）。

    setup/teardown phase の Qt slot 例外までは追わない（teardown は次テストにキャリー
    オーバーされ、setup は通常 pytest が直接握る）。call phase の責任 boundary を
    クリーンに切るためにここで clear する。
    """
    client = try_get_automation_client(item)
    stash = getattr(item, "stash", None)
    if client is not None and stash is not None:
        stash[ROUTE_AT_CALL_KEY] = get_default(client)
        if "qgis" not in getattr(item, "fixturenames", ()):
            # qgis fixture を使うテストは、その準備で済ませている
            session = getattr(item.config, CONFIG_ATTR_SESSION_QGIS, None)
            if not release_kept_handlers(item, client, session):
                setattr(item.config, CONFIG_ATTR_RESTART_SESSION_QGIS, True)
    if not is_dev_mode():
        clear_exceptions = resolve_fail_on_uncaught_exception(item.config)
        clear_messages = resolve_fail_on_message_level(item.config) is not None
        if client is not None and (clear_exceptions or clear_messages):
            targets = targets_of(item, client)
            with quick_calls(client, silent_of(item)):
                outside = (
                    clear_exceptions_before_call(item, client, targets) if clear_exceptions else []
                )
                if clear_messages:
                    clear_messages_before_call(item, client, targets)
            warn_exceptions_outside_test(item, outside, secrets_of(item).mask)
        if stash is not None and LEFTOVER_BASELINE_KEY not in stash:
            # qgis fixture を使わず qgis_client だけを使うテストは、ここで読む
            take_leftover_baseline(item, client)
    yield


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item) -> None:
    """本体が ``use_instance`` で変えた宛先を、fixture の後片付けの前に戻す。

    fixture の後片付けが、準備したのと同じ QGIS に届くように。
    """
    client = try_get_automation_client(item)
    stash = getattr(item, "stash", None)
    if client is None or stash is None or ROUTE_AT_CALL_KEY not in stash:
        return
    if hasattr(client, "use_instance"):
        client.use_instance(usable(stash[ROUTE_AT_CALL_KEY]))


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo
) -> Generator[None, Any, None]:
    outcome = yield
    report = outcome.get_result()
    excinfo = getattr(call, "excinfo", None)
    # パスワード欄に入れた値を、報告と診断バンドルに出さない
    secrets = secrets_of(item, excinfo)
    mask_report(report, secrets)
    note_unanswered(item, excinfo)
    raised = body_raised(call, report)
    if report.when == "teardown" and raised and uses_automation_client(item):
        # QGIS を使ったテストの後片付けの失敗（残った状態、#28、や fixture の後片付けの
        # エラー）も、QGIS の状態が分からなくなるので、起こし直しの「落ちた」に数える
        _flag_restart_after_failure(item)
    elif report.when == "setup" and raised and STARTUP_KEY in item.stash:
        # qgis fixture が済んだあとの準備の失敗も同じ（途中まで触った QGIS が残る）。
        # QGIS の起動そのものの失敗は数えない（起こし直しても同じことになる）
        _flag_restart_after_failure(item)
    if report.when != "call":
        return
    if getattr(item, "stash", None) is not None:
        item.stash[CALL_FAILED_KEY] = raised

    # ADR-0002 §17 / Roadmap "Qt 未捕捉例外 → fail 連動": call が pass / fail 関わらず
    # Worker に積まれた未捕捉例外を取り、1 件でもあれば fail に格上げする。
    promoted_to_failed = False
    lost = False
    check_exceptions = resolve_fail_on_uncaught_exception(item.config)
    # #5: QgsMessageLog のメッセージで落とす（opt-in）。流れは例外と同じ。
    message_level = resolve_fail_on_message_level(item.config)
    client = try_get_automation_client(item)
    if client is not None and not is_dev_mode() and (check_exceptions or message_level):
        targets = targets_of(item, client)
        problems: list[tuple[str, str]] = []
        with quick_calls(client, silent_of(item)):
            if check_exceptions:
                check = check_uncaught_exceptions(item, client, targets)
                lost = bool(check.lost)
                if check.lost:
                    problems.append(("QGIS lost", format_lost_qgis(check.lost)))
                for reason in check.problems:
                    add_unchecked(item, "qgis_fail_on_uncaught_exception", reason)
                if check.exceptions:
                    problems.append(
                        (
                            "Worker uncaught exceptions",
                            format_uncaught_exceptions(check.exceptions),
                        )
                    )
            if message_level is not None:
                bad = check_messages(item, client, targets, message_level)
                if bad:
                    problems.append(
                        ("Worker log messages", _message_check.format_messages(bad, message_level))
                    )
        for title, message in problems:
            message = secrets.mask(message)  # QGIS が例外やメッセージに書いていることがある
            promoted_to_failed |= report_problem(item, call, report, title, message)
    report_unchecked(item, call, report)

    if report.failed:
        dump_diagnostic_bundle(item, report=report, call=call, secrets=secrets)
    if report.failed or raised or lost:
        # ADR-0002 §17.5: 失敗連鎖防止の自動 fresh_qgis を opt-in なら flag を立てる。
        # 次テストの ``pytest_runtest_setup`` で flag を読んで fresh_qgis marker を
        # 動的付与する。XFAIL になった本体の失敗でも、QGIS の状態は分からなくなる。
        _flag_restart_after_failure(item)
    # promoted_to_failed は将来 telemetry に使う想定（現状は info ログのみ）
    if promoted_to_failed:
        logger.info(
            "Test %s was reported as failed because of uncaught exceptions, logged messages "
            "or a lost QGIS",
            item.nodeid,
        )


class _InterruptReport:
    """Ctrl+C の表示（``--full-trace``）にも、パスワード欄に入れた値を出さない。"""

    def __init__(self, config: pytest.Config) -> None:
        self._config = config

    @pytest.hookimpl(trylast=True)
    def pytest_keyboard_interrupt(self, excinfo: pytest.ExceptionInfo[BaseException]) -> None:
        reporter = self._config.pluginmanager.get_plugin("terminalreporter")
        # pytest が最後に表示する分。公開の窓口は無い
        memo = getattr(reporter, "_keyboardinterrupt_memo", None)
        if memo is not None:
            mask_repr(memo, secrets_in(excinfo.value))


def _flag_restart_after_failure(item: pytest.Item) -> None:
    """``qgis_auto_fresh_after_failure`` に従い、次のテストの前に起こし直す印を立てる。"""
    mode = resolve_auto_fresh_after_failure(item.config)
    if mode == "test":
        setattr(item.config, CONFIG_ATTR_PRIOR_TEST_FAILED, True)
    elif mode == "session" and item.get_closest_marker("fresh_qgis") is None:
        # fresh_qgis のテストは session の QGIS を使っていないので、起こし直さない
        setattr(item.config, CONFIG_ATTR_RESTART_SESSION_QGIS, True)


def pytest_runtest_setup(item: pytest.Item) -> None:
    """ADR-0002 §17.5: 直前テストが call で failed していた場合、現テストへ
    動的に ``fresh_qgis`` marker を付与する（失敗連鎖防止）。

    setup phase は qgis fixture の setup より前に走るので、ここで marker を足せば
    fixture 側の ``request.node.get_closest_marker("fresh_qgis")`` が反応する。
    既に marker が付いていれば no-op（重複付与は問題ないが冗長）。

    flag は読んだら必ずクリアする（連続失敗時に毎回 fresh するが、特定 test を
    永続 fresh にするのは avoiding side-effect）。
    """
    config = item.config
    # qgis_allow_message の正規表現の誤りは、判定時（makereport）ではなく
    # ここで test の setup エラーとして出す
    if resolve_fail_on_message_level(config) is not None:
        _message_check.rules_from_markers(item)
    if not getattr(config, CONFIG_ATTR_PRIOR_TEST_FAILED, False):
        return
    setattr(config, CONFIG_ATTR_PRIOR_TEST_FAILED, False)
    if item.get_closest_marker("fresh_qgis") is not None:
        return  # 既に明示 marker あり、二重付与しない
    item.add_marker(pytest.mark.fresh_qgis)
    logger.info(
        "Auto-fresh: prior test failed, marking %s with @pytest.mark.fresh_qgis",
        item.nodeid,
    )
