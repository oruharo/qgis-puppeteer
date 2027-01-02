"""設定を読む（コマンドラインのオプション > 環境変数 > 設定ファイル）。"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

import pytest

from pytest_qgis_puppeteer import _message_check
from pytest_qgis_puppeteer._environments import EnvironmentSpec
from pytest_qgis_puppeteer._plugin.state import (
    DEFAULT_WORKER_REGISTER_TIMEOUT_S,
    ENV_QGIS_ARGS,
    ENV_QGIS_COMMAND,
)
from pytest_qgis_puppeteer._settings import (
    ENV_DEV_MODE,
    dev_mode_enabled,
    locate_program,
    parse_bool,
    parse_seconds,
    split_command_line,
)


def _resolve_setting(
    config: pytest.Config, *, cli_key: str, env_key: str, ini_key: str
) -> str | None:
    """CLI > env > ini の優先順位で文字列設定を引き出す。空文字列も None 扱い。"""
    cli_val = config.getoption(cli_key, default=None)
    if cli_val:
        return str(cli_val)
    env_val = os.environ.get(env_key)
    if env_val:
        return env_val
    ini_val = config.getini(ini_key)
    if ini_val:
        return str(ini_val)
    return None


def resolve_qgis_args(config: pytest.Config) -> list[str]:
    """QGIS 起動引数を CLI / env / ini から解決して list で返す。"""
    cli_val = config.getoption("qgis_args", default=None)
    if cli_val:
        return _split_setting("--qgis-args", cli_val)
    env_val = os.environ.get(ENV_QGIS_ARGS)
    if env_val:
        return _split_setting(ENV_QGIS_ARGS, env_val)
    ini_val = config.getini("qgis_args")
    if isinstance(ini_val, list):
        return [str(x) for x in ini_val]
    return []


def resolve_qgis_command(config: pytest.Config) -> list[str]:
    """`qgis_command` 設定（QGIS 起動コマンド全体）を CLI / env / ini から解決。

    空 list を返したら未設定（呼び出し側は `qgis_bin + qgis_args` 経路に進む）。

    後方互換のため env spec を見ない。env spec 込みで解決したい場合は
    ``resolve_qgis_command_with_env`` を使う。
    """
    cli_val = config.getoption("qgis_command", default=None)
    if cli_val:
        return (
            _split_setting("--qgis-command", cli_val) if isinstance(cli_val, str) else list(cli_val)
        )
    env_val = os.environ.get(ENV_QGIS_COMMAND)
    if env_val:
        return _split_setting(ENV_QGIS_COMMAND, env_val)
    ini_val = config.getini("qgis_command")
    if isinstance(ini_val, list) and ini_val:
        return [str(x) for x in ini_val]
    return []


def resolve_qgis_command_with_env(
    config: pytest.Config, active_env: EnvironmentSpec | None
) -> list[str]:
    """`qgis_command` を CLI > env > env_spec > ini で解決（ADR-0003）。

    既存の ``resolve_qgis_command`` に env spec の値を挟んだ拡張。CLI / env が
    未指定で env spec が ``qgis_command`` を持っていればそれを使う。
    """
    cli_val = config.getoption("qgis_command", default=None)
    if cli_val:
        return (
            _split_setting("--qgis-command", cli_val) if isinstance(cli_val, str) else list(cli_val)
        )
    env_val = os.environ.get(ENV_QGIS_COMMAND)
    if env_val:
        return _split_setting(ENV_QGIS_COMMAND, env_val)
    if active_env is not None and active_env.qgis_command:
        return list(active_env.qgis_command)
    ini_val = config.getini("qgis_command")
    if isinstance(ini_val, list) and ini_val:
        return [str(x) for x in ini_val]
    return []


def resolve_qgis_args_with_env(
    config: pytest.Config, active_env: EnvironmentSpec | None
) -> list[str]:
    """`qgis_args` を CLI > env > env_spec > ini で解決（ADR-0003）。

    ``--qgis-args=""`` と env の ``qgis_args = []`` は、「引数なしで起こす」（ini の値を
    使わない）。空の環境変数は、設定していないのと同じ。
    """
    cli_val = config.getoption("qgis_args", default=None)
    if cli_val is not None:
        return _split_setting("--qgis-args", cli_val)
    env_val = os.environ.get(ENV_QGIS_ARGS)
    if env_val:
        return _split_setting(ENV_QGIS_ARGS, env_val)
    if active_env is not None and active_env.qgis_args is not None:
        return list(active_env.qgis_args)
    ini_val = config.getini("qgis_args")
    if isinstance(ini_val, list):
        return [str(x) for x in ini_val]
    return []


def is_dev_mode() -> bool:
    return dev_mode_enabled()


def locate_setting(config: pytest.Config, value: str, *, option: str, env_var: str) -> str:
    """設定に書いたプログラムの相対パスを、絶対パスにする。

    ini と ``qgis_environments.toml`` は pytest の rootdir から、CLI 引数と環境変数は
    pytest を起動したフォルダから数える。そこに無ければ、もう一方も探す。
    """
    folders = [Path(str(config.rootpath)), Path.cwd()]
    if config.getoption(option, default=None) or os.environ.get(env_var):
        folders.reverse()
    try:
        return locate_program(option, value, folders)
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc


def locate_command(config: pytest.Config, command: Sequence[str]) -> list[str]:
    """``qgis_command`` の先頭（起こすプログラム）を絶対パスにする。"""
    program = locate_setting(config, command[0], option="qgis_command", env_var=ENV_QGIS_COMMAND)
    return [program, *command[1:]]


def _split_setting(name: str, text: str) -> list[str]:
    try:
        return split_command_line(name, text)
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc


def bool_setting(config: pytest.Config, name: str, *, also: Sequence[str] = ()) -> bool | None:
    """入・切の ini。空なら None。"""
    raw = config.getini(name)
    if raw is None or str(raw).strip() == "":
        return None
    try:
        return parse_bool(name, raw, default=False, also=also)
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc


def resolve_startup_timeout(config: pytest.Config) -> float:
    """``qgis_startup_timeout``（QGIS が使える状態になるまで待つ秒数）。"""
    try:
        return parse_seconds(
            "qgis_startup_timeout",
            config.getini("qgis_startup_timeout"),
            default=DEFAULT_WORKER_REGISTER_TIMEOUT_S,
        )
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc


def hub_address(config: pytest.Config) -> str | None:
    """``--qgis-hub-address`` の値（無ければ None）。

    Hub ファイルの ``addresses`` の代わりにつなぐ宛先。dev モードだけで使える
    （pytest が起こす Hub は自分の機械の 127.0.0.1 にいるので、宛先を変える意味が無い）。

    Raises:
        pytest.UsageError: ``host:port`` でない・dev モードでない
    """
    from qgis_puppeteer.hub_probe import split_address

    address = config.getoption("qgis_hub_address", default=None)
    if address is None:
        return None
    try:
        split_address(address)
    except ValueError as exc:
        raise pytest.UsageError(f"--qgis-hub-address: {exc}") from exc
    if not is_dev_mode():
        raise pytest.UsageError(
            f"--qgis-hub-address is for dev mode ({ENV_DEV_MODE}=1), where the tests "
            "use a Hub that is already running. Without it, pytest starts its own Hub."
        )
    return address


def resolve_fail_on_uncaught_exception(config: pytest.Config) -> bool:
    """``qgis_fail_on_uncaught_exception`` ini を bool で解釈する（既定 ON）。

    silent failure 根絶のための基本機能なので opt-out 方式（既定 True）。受ける値は
    `resolve_diag_capture_screenshots` と同じ。書き間違いで判定が黙って切れないように、
    それ以外は ``UsageError``。
    """
    return bool_setting(config, "qgis_fail_on_uncaught_exception") is not False


def resolve_fail_on_message_level(config: pytest.Config) -> str | None:
    """``qgis_fail_on_message_level`` を解釈する（既定 None = 無効）。"""
    return _message_check.parse_fail_level(config.getini("qgis_fail_on_message_level"))
