"""QGIS を起こす fixture と、テストに渡す ``qgis``。"""

from __future__ import annotations

import contextlib
import logging
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pytest_qgis_puppeteer._environments import EnvironmentSpec, resolve_qgis_setting
from pytest_qgis_puppeteer._plugin.checks import release_dialog_handlers, release_kept_handlers
from pytest_qgis_puppeteer._plugin.fixtures_client import routes_of
from pytest_qgis_puppeteer._plugin.fixtures_hub import shutdown_registered_workers
from pytest_qgis_puppeteer._plugin.leftover import take_leftover_baseline
from pytest_qgis_puppeteer._plugin.restart import restart_session_qgis, wants_session_restart
from pytest_qgis_puppeteer._plugin.settings import (
    is_dev_mode,
    locate_command,
    locate_setting,
    resolve_qgis_args_with_env,
    resolve_qgis_command_with_env,
    resolve_startup_timeout,
)
from pytest_qgis_puppeteer._plugin.startup import capture_startup_messages
from pytest_qgis_puppeteer._plugin.state import (
    CONFIG_ATTR_ACTIVE_FRESH_WORKERS,
    CONFIG_ATTR_RESTART_SESSION_QGIS,
    CONFIG_ATTR_SESSION_QGIS,
    CONFIG_ATTR_STARTUP_MESSAGES,
    DEFAULT_QGIS_GRACEFUL_SHUTDOWN_TIMEOUT_S,
    ENV_QGIS_BIN,
    ENV_QGIS_COMMAND,
    STARTUP_KEY,
    UNUSED_QGIS_KEY,
    SessionQgis,
    get_active_env,
)
from pytest_qgis_puppeteer._plugin.version_check import check_plugin_fingerprint
from pytest_qgis_puppeteer._routing import get_default, usable
from pytest_qgis_puppeteer._settings import ENV_DEV_MODE, environment_table
from pytest_qgis_puppeteer.automation_client import E2EAutomationClient

logger = logging.getLogger(__name__)


@pytest.fixture(scope="session")
def qgis_process(
    pytestconfig: pytest.Config,
    automation_client: E2EAutomationClient,
) -> Iterator[SessionQgis | None]:
    """session の QGIS を spawn し、`SessionQgis` を yield する。

    QGIS 内の QGIS Puppeteer プラグインが `QPUPPETEER_HUB_FILE` env を見て
    pytest の Hub につなぎ、自前で Hub を spawn しない。teardown では Hub に
    register された Worker を `shutdown_registered_workers` で閉じる。

    ``qgis_auto_fresh_after_failure = session`` のときは、失敗の後にこの
    `SessionQgis` を `restart()` する（#11）。conftest から直接呼んでもよい。

    dev モードでは spawn も teardown もせず、None を yield する。
    """
    if is_dev_mode():
        logger.info("Dev mode: skipping QGIS spawn/teardown (using existing Worker)")
        yield None
        return

    active_env = get_active_env(pytestconfig)

    # 優先順位（ADR-0003）: CLI > 環境変数 > environments.toml の env spec > ini。
    # `qgis_command` が解決されていればそれを丸ごと使う（ホスト独自の launcher
    # 経路）。未解決なら従来の `qgis_bin + qgis_args` を使う。
    qgis_command = resolve_qgis_command_with_env(pytestconfig, active_env)
    spawn_kwargs: dict[str, Any] = {}
    if qgis_command:
        spawn_kwargs["command"] = locate_command(pytestconfig, qgis_command)
    else:
        qgis_bin = resolve_qgis_setting(
            cli_value=pytestconfig.getoption("qgis_bin", default=None),
            env_value=os.environ.get(ENV_QGIS_BIN),
            env_spec_value=active_env.qgis_bin if active_env is not None else None,
            ini_value=pytestconfig.getini("qgis_bin"),
        )
        if not qgis_bin:
            raise pytest.UsageError(
                "Neither qgis_command nor qgis_bin is configured. Set one of:\n"
                f"  - qgis_command (--qgis-command / ${ENV_QGIS_COMMAND} / "
                "[tool.pytest.ini_options] qgis_command / environments.toml) "
                "for full launch command\n"
                f"  - qgis_bin (--qgis-bin / ${ENV_QGIS_BIN} / qgis_bin ini / "
                "environments.toml) for direct executable spawn"
            )
        qgis_bin = locate_setting(pytestconfig, qgis_bin, option="qgis_bin", env_var=ENV_QGIS_BIN)
        if not Path(qgis_bin).is_file():
            raise pytest.UsageError(f"qgis_bin does not exist: {qgis_bin}")
        spawn_kwargs["qgis_bin"] = qgis_bin
        spawn_kwargs["args"] = resolve_qgis_args_with_env(pytestconfig, active_env)

    # ADR-0004 Phase 4: spawn / register 待機 / drain thread / graceful kill /
    # dangling worker last-resort をすべて spawn_qgis に委譲。重複ロジックを排除し、
    # session worker でも stdout/stderr が capture される副次効果がある（diagnostic
    # bundle 拡張で活用可能）。
    from pytest_qgis_puppeteer.spawn import spawn_qgis

    user_env = dict(active_env.env) if (active_env is not None and active_env.env) else None
    register_timeout_s = resolve_startup_timeout(pytestconfig)

    def spawn_session() -> contextlib.AbstractContextManager[Any]:
        # 起こすたびに利用側の準備（新しいプロファイルなど）を聞く（#29）
        kind = "restart" if session.start_count > 0 else "session"
        kwargs, env = _with_spawn_extras(pytestconfig, kind, spawn_kwargs, user_env)
        return spawn_qgis(
            automation_client=automation_client,
            env=env,
            register_timeout_s=register_timeout_s,
            graceful_shutdown_timeout_s=DEFAULT_QGIS_GRACEFUL_SHUTDOWN_TIMEOUT_S,
            label="qgis_process",
            **kwargs,
        )

    session = SessionQgis(spawn_session)
    try:
        session.start()
        try:
            yield session
        finally:
            # session 中に fresh_qgis 等で別途 register された Worker が残っていれば
            # ここで一括掃除（spawn_qgis 自身は自分の Worker しか閉じないため）。
            shutdown_registered_workers(automation_client)
    finally:
        session.stop()


def _with_spawn_extras(
    config: pytest.Config,
    kind: str,
    spawn_kwargs: dict[str, Any],
    env: dict[str, str] | None,
) -> tuple[dict[str, Any], dict[str, str] | None]:
    """``pytest_qgis_before_spawn`` の足す引数と環境変数を、起動の設定に足す（#29）。

    ``args`` は ``qgis_bin`` の ``args`` の後ろに、``command`` があればその後ろに
    つなぐ。元の ``spawn_kwargs`` / ``env`` は変えない（起こし直しのたびに聞くため）。
    """
    extra_args, extra_env = _before_spawn_extras(config, kind)
    kwargs = dict(spawn_kwargs)
    if extra_args:
        key = "command" if kwargs.get("command") is not None else "args"
        kwargs[key] = [*(kwargs.get(key) or []), *extra_args]
    if extra_env:
        # 明示した設定（環境の env、fresh_qgis の印の env）が、フックより勝つ
        overridden = sorted(k for k in extra_env if env and k in env)
        if overridden:
            logger.info(
                "pytest_qgis_before_spawn (%s): %s kept from the environment / marker",
                kind,
                overridden,
            )
        env = {**extra_env, **(env or {})}
    return kwargs, env


def _before_spawn_extras(config: pytest.Config, kind: str) -> tuple[list[str], dict[str, str]]:
    """``pytest_qgis_before_spawn`` を呼び、足す引数と環境変数を集める（#29）。"""
    hook = getattr(config, "hook", None)
    if hook is None or not hasattr(hook, "pytest_qgis_before_spawn"):
        return [], {}
    args: list[str] = []
    env: dict[str, str] = {}
    for result in hook.pytest_qgis_before_spawn(config=config, kind=kind):
        if result is None:
            continue
        if not isinstance(result, dict) or set(result) - {"args", "env"}:
            raise pytest.UsageError(
                "pytest_qgis_before_spawn must return None or a dict with 'args' and/or "
                f"'env', not {result!r}"
            )
        more_args = result.get("args") or []
        more_env = result.get("env") or {}
        if not isinstance(more_args, (list, tuple)) or not all(
            isinstance(a, str) for a in more_args
        ):
            raise pytest.UsageError(
                f"pytest_qgis_before_spawn: 'args' must be a list of str, not {more_args!r}"
            )
        try:
            more_env = environment_table("pytest_qgis_before_spawn: 'env'", more_env)
        except ValueError as exc:
            raise pytest.UsageError(str(exc)) from exc
        for name, value in more_env.items():
            if name in env and env[name] != value:
                raise pytest.UsageError(
                    f"pytest_qgis_before_spawn: two hooks set {name} to different values "
                    f"({env[name]!r} and {value!r})"
                )
            env[name] = value
        args.extend(more_args)
    if args or env:
        # 環境変数は値を出さない（鍵などを入れることがある）
        logger.info(
            "pytest_qgis_before_spawn (%s): extra args %s, extra env %s",
            kind,
            args,
            sorted(env),
        )
    return args, env


@pytest.fixture(scope="session")
def hub_ready(
    pytestconfig: pytest.Config,
    automation_client: E2EAutomationClient,
    qgis_process: SessionQgis | None,
) -> str:
    """Worker が登録され、**コマンドを処理できる**ようになるまで待つ。

    register 直後の QGIS はプロジェクト読み込みで GUI スレッドが塞がっている
    ことがあるので、一覧に載るだけでは足りない（`wait_for_ready` 参照）。
    重いプロジェクトでは ini の ``qgis_startup_timeout`` を伸ばすこと。
    """
    timeout_s = resolve_startup_timeout(pytestconfig)
    # 先に起きた module の QGIS ではなく、session の QGIS を待つ
    session_id = getattr(getattr(qgis_process, "worker", None), "instance_id", None)
    instance_id = automation_client.wait_for_ready(session_id, timeout_s=timeout_s)
    check_plugin_fingerprint(automation_client, instance_id)
    return instance_id


def _resolve_fresh_qgis_spawn(
    config: pytest.Config,
    active_env: EnvironmentSpec | None,
    *,
    extra_args: list[str],
    extra_env: dict[str, str],
) -> tuple[list[str] | None, str | None, list[str], dict[str, str]]:
    """`fresh_qgis` marker の spawn パラメータを active env と合成する（ADR-0003）。

    合成ルール（ADR-0003 §fresh_qgis 合成ルール）:

    - ``qgis_args``: env の args に ``fresh_qgis(args=...)`` を **append**
    - ``env`` table: env の env table に ``fresh_qgis(env=...)`` を shallow merge
      （同一キーは fresh_qgis 優先）
    - ``qgis_command`` 指定 env では args が command 末尾に append される（host
      launcher 側で未知 arg を QGIS に転送する責務）
    - ``qgis_bin`` / ``qgis_python`` は env / 既存設定から解決（``fresh_qgis`` で
      の上書きは不可）

    Returns:
        ``(command, qgis_bin, args, env_vars)``: ``command`` が non-None ならそれが
        起動コマンド全体、それ以外なら ``qgis_bin + args``。``env_vars`` は spawn 時
        に追加で merge する env（base ENV + helper inject の上に乗る）。
    """
    qgis_command = resolve_qgis_command_with_env(config, active_env)
    if qgis_command:
        # ADR-0003 ルール: qgis_command 指定下では fresh_qgis args を末尾に append
        # （host launcher の責務として未知 arg を QGIS へ転送する）
        merged_command = locate_command(config, qgis_command) + list(extra_args)
        env_vars = dict(active_env.env) if active_env else {}
        env_vars.update(extra_env)
        return (merged_command, None, [], env_vars)

    qgis_bin = resolve_qgis_setting(
        cli_value=config.getoption("qgis_bin", default=None),
        env_value=os.environ.get(ENV_QGIS_BIN),
        env_spec_value=active_env.qgis_bin if active_env is not None else None,
        ini_value=config.getini("qgis_bin"),
    )
    if not qgis_bin:
        raise pytest.UsageError("fresh_qgis: neither qgis_command nor qgis_bin is configured")

    base_args = resolve_qgis_args_with_env(config, active_env)
    merged_args = list(base_args) + list(extra_args)
    env_vars = dict(active_env.env) if active_env else {}
    env_vars.update(extra_env)
    located = locate_setting(config, str(qgis_bin), option="qgis_bin", env_var=ENV_QGIS_BIN)
    return (None, located, merged_args, env_vars)


@pytest.fixture
def qgis(
    request: pytest.FixtureRequest,
    pytestconfig: pytest.Config,
    automation_client: E2EAutomationClient,
    hub_ready: str,
    qgis_process: SessionQgis | None,
) -> Iterator[E2EAutomationClient]:
    """テスト用 AutomationClient を供給する function-scope fixture。

    通常は session の ``automation_client`` を、session の QGIS に向けて返す。テストが
    使うほかの fixture（``spawn_qgis_fixture(yield_client=True)`` など）が
    ``use_instance`` で決めた宛先があれば、そちらに向ける。``@pytest.mark.fresh_qgis``
    が付いた test では、その test だけ別 QGIS を spawn してそちらに routing する
    （ADR-0002 §10.4 / ADR-0003 §fresh_qgis 合成ルール）。

    ``qgis_auto_fresh_after_failure = session`` で前のテストが失敗していれば、
    先に session の QGIS を起こし直す（#11）。
    """
    del hub_ready  # session worker が register 済みであることを要求するだけ
    marker = request.node.get_closest_marker("fresh_qgis")
    reason = None
    if getattr(pytestconfig, CONFIG_ATTR_RESTART_SESSION_QGIS, False):
        reason = "prior test failed"
    elif wants_session_restart(pytestconfig, request.node, fresh=marker is not None):
        reason = "marked qgis_restart_before"
        setattr(pytestconfig, CONFIG_ATTR_RESTART_SESSION_QGIS, True)
    elif marker is None and not release_kept_handlers(
        request.node, automation_client, qgis_process
    ):
        reason = "a dialog handler of an earlier test could not be removed"
        setattr(pytestconfig, CONFIG_ATTR_RESTART_SESSION_QGIS, True)
    if reason is not None:
        # 起こし直しはこのテストの操作ではないので、操作記録に入れない
        with automation_client.unrecorded():
            restart_session_qgis(pytestconfig, qgis_process, request.node.nodeid, reason=reason)
    if isinstance(qgis_process, SessionQgis):
        qgis_process.follow(automation_client)
        setattr(pytestconfig, CONFIG_ATTR_SESSION_QGIS, qgis_process)
    session_id = getattr(getattr(qgis_process, "worker", None), "instance_id", None)
    if marker is None:
        instance_id = session_id
        key = instance_id or "session"
        before = get_default(automation_client)
        messages = capture_startup_messages(
            pytestconfig,
            automation_client,
            key=key,
            description=f"session QGIS ({key})",
            instance=instance_id,
            ready_instance_id=instance_id,
            kind="restart" if getattr(qgis_process, "start_count", 1) > 1 else "session",
        )
        if isinstance(qgis_process, SessionQgis) and qgis_process.startup_messages is None:
            qgis_process.startup_messages = messages
        request.node.stash[STARTUP_KEY] = key
        requested = routes_of(pytestconfig).requested(request.fixturenames)
        target = requested if requested is not None else instance_id
        if target is not None:
            automation_client.use_instance(target)
        # 残った状態の検査の「始め」（#28）。テストの fixture は qgis に依存するので、
        # その準備より前に読める。fixture が作って片付けたものを「消えた」と出さない
        take_leftover_baseline(request.node, automation_client)
        try:
            yield automation_client
        finally:
            try:
                # テストの fixture の後片付け（qgis に依存するので先に済む）のあとに外す（#40）
                release_dialog_handlers(request.node, automation_client)
            finally:
                automation_client.use_instance(usable(before))
        return

    # dev mode 下で fresh_qgis は意味を成さない（既存 QGIS を再起動できない）
    if is_dev_mode():
        pytest.skip(
            f"@pytest.mark.fresh_qgis is incompatible with dev mode "
            f"({ENV_DEV_MODE}=1). Disable dev mode to run this test."
        )

    extra_args = list(marker.kwargs.get("args") or [])
    extra_env = environment_table("fresh_qgis: env", marker.kwargs.get("env") or {})
    register_timeout_s = float(
        marker.kwargs.get("register_timeout_s") or resolve_startup_timeout(pytestconfig)
    )

    active_env = get_active_env(pytestconfig)
    command, qgis_bin, args, env_vars = _resolve_fresh_qgis_spawn(
        pytestconfig, active_env, extra_args=extra_args, extra_env=extra_env
    )

    # spawn_qgis を context manager として使う（teardown も任せる）
    from pytest_qgis_puppeteer.spawn import spawn_qgis

    saved_default = get_default(automation_client)
    if session_id is not None:
        request.node.stash[UNUSED_QGIS_KEY] = frozenset({session_id})
    label = _fresh_label(request.node)
    launch: dict[str, Any] = (
        {"command": command} if command is not None else {"qgis_bin": qgis_bin, "args": args}
    )
    launch, env_vars = _with_spawn_extras(pytestconfig, "fresh", launch, env_vars)
    spawn_kwargs: dict[str, Any] = {
        "automation_client": automation_client,
        "env": env_vars,
        "register_timeout_s": register_timeout_s,
        "label": label,
        **launch,
    }

    with spawn_qgis(**spawn_kwargs) as worker:
        # ADR-0004 P2: active worker を tracking して diag bundle に spawn logs を入れる。
        # makereport(call) は fixture teardown より先に走るので、ここで register すれば
        # 失敗時に worker.captured_stdout()/captured_stderr() 経由で snapshot を取れる。
        active_fresh: dict[str, Any] | None = getattr(
            pytestconfig, CONFIG_ATTR_ACTIVE_FRESH_WORKERS, None
        )
        if active_fresh is None:
            active_fresh = {}
            setattr(pytestconfig, CONFIG_ATTR_ACTIVE_FRESH_WORKERS, active_fresh)
        active_fresh[request.node.nodeid] = worker
        # ラベルはテスト名を縮めたものになりうるので、どのテストの QGIS かを残す（#13）
        logger.info(
            "fresh_qgis: %s runs on instance_id=%s (label=%s, pid=%d)",
            request.node.nodeid,
            worker.instance_id,
            worker.label,
            worker.pid,
        )
        # 準備（pytest_qgis_ready）が失敗しても、宛先を戻してから QGIS を止める。
        # 戻さないと、あとのテストが全部、止めた QGIS に送る
        try:
            automation_client.use_instance(worker.instance_id)
            capture_startup_messages(
                pytestconfig,
                automation_client,
                key=worker.instance_id,
                description=f"fresh QGIS for {request.node.nodeid} (label={worker.label})",
                instance=worker.instance_id,
                ready_instance_id=worker.instance_id,
                kind="fresh",
            )
            request.node.stash[STARTUP_KEY] = worker.instance_id
            yield automation_client
        finally:
            try:
                # fresh の QGIS が止まる前に外す（#40）
                release_dialog_handlers(request.node, automation_client)
            finally:
                automation_client.use_instance(usable(saved_default))
                active_fresh.pop(request.node.nodeid, None)


@pytest.fixture
def qgis_startup_messages(
    request: pytest.FixtureRequest, qgis: E2EAutomationClient
) -> list[dict[str, Any]]:
    """そのテストが動く QGIS の、起動の間に出た QgsMessageLog のメッセージ。

    起動から、その QGIS を初めて使うテストの準備までに出たもの（古い順、
    ``get_recent_messages()`` と同じ形）。起動の間の処理が出したログを確かめる
    ときに使う。dev モードでは空。QGIS Puppeteer プラグインが読み込まれる前の
    メッセージは入らない。
    """
    del qgis
    key = request.node.stash.get(STARTUP_KEY, None)
    store = getattr(request.config, CONFIG_ATTR_STARTUP_MESSAGES, None) or {}
    return list(store.get(key, []))


def _fresh_label(item: pytest.Item) -> str:
    """fresh_qgis の QGIS に付けるラベル（#13）。

    ふつうは ``fresh-<テスト名>``。パラメータの値が長くて Hub の上限
    （``LABEL_MAX_LENGTH``）を超えるときは、値の代わりにパラメータの番号を使う
    （``fresh-test_open[2]``、パラメータが複数なら ``[2-0]``）。同じテストの別の
    ケースと同じラベルにならず、人にも何番目のケースか読める。関数名だけで
    上限を超えるときは切る。テストの完全な名前は、起動時のログと診断バンドルの
    ``fresh_qgis.json`` に残る。
    """
    from qgis_puppeteer.hub_state import LABEL_MAX_LENGTH

    label = f"fresh-{item.name}"
    if len(label) <= LABEL_MAX_LENGTH:
        return label
    base = getattr(item, "originalname", None) or item.name
    callspec = getattr(item, "callspec", None)
    if callspec is not None:
        numbers = "-".join(str(i) for i in callspec.indices.values())
        label = f"fresh-{base}[{numbers}]"
    else:
        label = f"fresh-{base}"
    return label[:LABEL_MAX_LENGTH]
