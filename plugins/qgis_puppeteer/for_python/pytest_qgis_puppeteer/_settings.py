"""設定の値を読む。書き間違いは、黙って既定や「切」にせずに断る。

ここの関数は ``ValueError`` を出す。pytest の設定（ini、CLI、環境変数、marker）では、
呼ぶ側が ``pytest.UsageError`` にして、テストを回す前に止める。
"""

from __future__ import annotations

import math
import os
import shlex
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ENV_DEV_MODE = "QPUPPETEER_E2E_USE_RUNNING_QGIS"

_ON = ("true", "yes", "on", "1")
_OFF = ("false", "no", "off", "0")


def parse_bool(name: str, raw: Any, *, default: bool, also: Sequence[str] = ()) -> bool:
    """入・切の設定。空なら ``default``。``also`` はエラーに添える、ほかに書ける値。"""
    value = "" if raw is None else str(raw).strip().lower()
    if not value:
        return default
    if value in _ON:
        return True
    if value in _OFF:
        return False
    others = "".join(f", {word!r}" for word in also)
    raise ValueError(
        f"{name} must be 'true' or 'false' (or yes/no, on/off, 1/0){others}, got {raw!r}"
    )


def parse_seconds(name: str, raw: Any, *, default: float) -> float:
    """待つ秒数。空なら ``default``。0 より大きい数だけを受ける。"""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    try:
        value = math.nan if isinstance(raw, bool) else float(raw)
    except (TypeError, ValueError):
        value = math.nan
    if not (math.isfinite(value) and value > 0):
        raise ValueError(f"{name} must be a number of seconds greater than 0, got {raw!r}")
    return value


def split_command_line(name: str, text: str) -> list[str]:
    """shell と同じ書き方の 1 つの文字列を、引数の list にする。

    Windows では ``\\`` をそのままの字として読む（``C:\\data`` が ``C:data`` にならないように）。
    """
    lexer = shlex.shlex(text, posix=True, punctuation_chars=False)
    lexer.whitespace_split = True
    lexer.commenters = ""
    if sys.platform == "win32":
        lexer.escape = ""
    try:
        return list(lexer)
    except ValueError as exc:  # 引用符が閉じていない、など
        raise ValueError(f"{name}: cannot split {text!r} into arguments: {exc}") from None


def dev_mode_enabled() -> bool:
    """起動中の QGIS を使う dev モードか。"""
    return parse_bool(ENV_DEV_MODE, os.environ.get(ENV_DEV_MODE), default=False)


def argument_list(name: str, value: Any) -> list[str]:
    """引数の list。1 つの文字列は断る（1 文字ずつの引数になってしまう）。"""
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError(
            f'{name} must be a list of strings, such as ["--profile", "test"], got {value!r}'
        )
    found = []
    for part in value:
        if isinstance(part, bool) or not isinstance(part, (str, os.PathLike, int, float)):
            raise ValueError(f"{name} must be a list of strings, but it contains {part!r}")
        found.append(str(part))
    return found


def environment_table(name: str, value: Any) -> dict[str, str]:
    """足す環境変数。パス（``tmp_path`` など）は文字にする。

    値は（鍵などを入れることがあるので）エラーに出さない。
    """
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must map variable names to strings, got {type(value).__name__}")
    found: dict[str, str] = {}
    for key, item in value.items():
        text = os.fspath(item) if isinstance(item, os.PathLike) else item
        if not isinstance(key, str) or not isinstance(text, str):
            raise ValueError(
                f"{name} must map variable names to strings; the value of {key!r} is "
                f"{type(item).__name__}"
            )
        found[key] = text
    return found


def locate_program(name: str, value: str, folders: Sequence[Path]) -> str:
    """起こすプログラムを絶対パスにする。

    相対パスは ``folders`` を順に探す。そのまま渡すと、Windows では ``/`` 区切りの
    ``.bat`` が見つからず、pytest を流したフォルダによっても変わるため。フォルダの
    付かない名前（``python`` など）は、``folders`` に無ければ PATH に任せる。
    """
    path = Path(value)
    if path.is_absolute():
        return value
    suffixes = ("", ".exe") if sys.platform == "win32" else ("",)
    for folder in folders:
        for suffix in suffixes:
            candidate = folder / (value + suffix)
            if candidate.is_file():
                return os.path.abspath(candidate)
    if path.name == value:
        return value
    looked = " or ".join(str(folder) for folder in dict.fromkeys(folders))
    raise ValueError(f"{name}: {value} does not exist under {looked}")


_FRESH_ARGUMENTS = ("args", "env", "register_timeout_s")


def check_marker_arguments(item: Any) -> None:
    """``fresh_qgis`` と ``qgis_restart_before`` の引数の書き間違いを断る。"""
    for mark in item.iter_markers("fresh_qgis"):
        where = f"{item.nodeid}: @pytest.mark.fresh_qgis"
        if mark.args:
            raise ValueError(
                f"{where} takes keyword arguments only, such as fresh_qgis(args=[...]), "
                f"got {mark.args[0]!r}"
            )
        unknown = [key for key in mark.kwargs if key not in _FRESH_ARGUMENTS]
        if unknown:
            raise ValueError(
                f"{where}: unknown argument(s) {', '.join(unknown)} "
                f"(allowed: {', '.join(_FRESH_ARGUMENTS)})"
            )
        if mark.kwargs.get("args") is not None:
            argument_list(f"{where}: args", mark.kwargs["args"])
        if mark.kwargs.get("env") is not None:
            environment_table(f"{where}: env", mark.kwargs["env"])
        parse_seconds(
            f"{where}: register_timeout_s", mark.kwargs.get("register_timeout_s"), default=1.0
        )
    for mark in item.iter_markers("qgis_restart_before"):
        if mark.args or mark.kwargs:
            raise ValueError(f"{item.nodeid}: @pytest.mark.qgis_restart_before takes no arguments")
