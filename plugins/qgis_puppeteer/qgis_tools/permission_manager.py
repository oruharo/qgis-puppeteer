"""Permission Manager for Python Code Execution.

This module implements a 3-tier permission system:
- Level 0: Whitelist (always allowed)
- Level 1: Session permission (allowed for current session only)
- Level 2: Confirmation required (ask every time)

ADR-0002 §9: `QPUPPETEER_TRUSTED_MODE=1` が設定されている場合は
`check_permission` が常に `"whitelist"` を返す（E2E テスト用）。
`QPUPPETEER_ALLOW_TEST_HANDLERS` とは役割分離されており、
本 env は execute_python の permission bypass のみを制御する。
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal

logger = logging.getLogger("qgis_puppeteer.permission_manager")

PermissionLevel = Literal["whitelist", "session", "confirm"]

# 信頼モード env（ADR-0002 §9）。`QPUPPETEER_ALLOW_TEST_HANDLERS`（§12.7）
# とは別系統で、execute_python の confirm フロー bypass のみを制御する。
ENV_TRUSTED_MODE = "QPUPPETEER_TRUSTED_MODE"

_REPLACE_ATTEMPTS = 10
_REPLACE_RETRY_SECONDS = 0.05


def _read_trusted_mode() -> bool:
    """`QPUPPETEER_TRUSTED_MODE=1` が設定されているか。"""
    return os.environ.get(ENV_TRUSTED_MODE) == "1"


def _write_json(path: Path, data: dict[str, Any]) -> None:
    """一時ファイルに書いてから置き換える。本人だけが読める（``mkstemp`` は 0600）。"""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".whitelist-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        for attempt in range(_REPLACE_ATTEMPTS):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                # Windows では、ほかの QGIS が読んでいる一瞬だけ置き換えられない
                if attempt == _REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(_REPLACE_RETRY_SECONDS)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


class WhitelistFileError(Exception):
    """whitelist のファイルはあるが、読めないか中身の形が違う。"""


def default_whitelist_path(
    env: Mapping[str, str] = os.environ, platform: str = sys.platform
) -> Path:
    """whitelist の既定の場所。どの QGIS・どのプロファイルからも同じ。

    QGIS を起こしたフォルダからは読まない（他人から受け取ったフォルダの許可が効いて
    しまう）。ログアウトで消えては困るので、MCP の起動ファイル（``mcp_launcher``）と
    同じ、利用者のフォルダの中の残る場所に置く。
    """
    home = Path.home()
    if platform == "win32":
        base = Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local")
    elif platform == "darwin":
        base = home / "Library" / "Application Support"
    else:
        # 相対パスは無視する（XDG の決まり）
        data_home = env.get("XDG_DATA_HOME", "")
        base = Path(data_home) if os.path.isabs(data_home) else home / ".local" / "share"
    return base / "qgis_puppeteer" / "whitelist.json"


class PermissionManager:
    """Manages code execution permissions with 3-tier system."""

    def __init__(self, whitelist_path: str | os.PathLike[str] | None = None) -> None:
        """Initialize the permission manager.

        Args:
            whitelist_path: Path to whitelist JSON file
                          (default: ``default_whitelist_path()``)
        """
        self.whitelist_path = Path(whitelist_path or default_whitelist_path())
        # 読めない理由。同じ理由を、確かめるたびにログへ書かないために覚えておく
        self._load_error: str | None = None
        self.whitelist: set[str] = self._load_whitelist()
        self.session_allowed: set[str] = set()
        # 信頼モード（ADR-0002 §9）：初期化時点の env を見て固定。
        # 途中で env を書き換えても影響しない（プロセス起動時に決まる）。
        self._trusted_mode: bool = _read_trusted_mode()
        if self._trusted_mode:
            logger.warning(
                "%s=1 detected; all code execution bypasses confirmation flow",
                ENV_TRUSTED_MODE,
            )

    def _read_file(self) -> dict[str, Any]:
        """ファイルの中身。無ければ空の dict。

        Raises:
            WhitelistFileError: 読めない、JSON でない、形が違う
        """
        try:
            # utf-8-sig: Windows のメモ帳などは、保存するときに BOM を付けることがある
            data = json.loads(self.whitelist_path.read_bytes().decode("utf-8-sig"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, RecursionError) as e:
            # ValueError: JSON の書き間違い（JSONDecodeError）と、UTF-8 でない文字
            raise WhitelistFileError(f"could not read {self.whitelist_path}: {e}") from e
        allowed = data.get("always_allowed", []) if isinstance(data, dict) else None
        if not isinstance(allowed, list) or not all(isinstance(code, str) for code in allowed):
            raise WhitelistFileError(
                f'{self.whitelist_path} must look like {{"always_allowed": ["code", ...]}}'
            )
        return data

    def _load_whitelist(self) -> set[str]:
        """Load whitelist from JSON file.

        読めなければ空にする（安全側。どのコードも確認に回る）。

        Returns:
            Set of whitelisted code patterns
        """
        try:
            data = self._read_file()
        except WhitelistFileError as e:
            if str(e) != self._load_error:
                logger.error("The whitelist is not used: %s", e)
            self._load_error = str(e)
            return set()
        self._load_error = None
        return {code.strip() for code in data.get("always_allowed", [])}

    def _update_file(self, change: Callable[[list[str]], list[str]]) -> str | None:
        """書く直前に読み直したファイルの一覧に ``change`` を当てて、書き戻す。

        ほかの QGIS や手での編集が足したもの・消したものを、覚えている一覧で上書き
        しない。一時ファイルに書いてから置き換えるので、書き損じても元が残る。読めない
        ファイルには書かない（直せば使えるものを失わせない）。

        Returns:
            書けなかった理由。書けたら None。
        """
        try:
            data = self._read_file()
        except WhitelistFileError as e:
            logger.error("The whitelist was not changed: %s", e)
            return str(e)
        data["always_allowed"] = change(data.get("always_allowed", []))
        data.setdefault("_comment", "Code patterns that are always allowed without confirmation")
        try:
            _write_json(self.whitelist_path, data)
        except (OSError, ValueError) as e:
            # ValueError: UTF-8 にできない文字（片方だけのサロゲート）
            logger.error("Failed to save whitelist to %s: %s", self.whitelist_path, e)
            return f"could not write {self.whitelist_path}: {e}"
        return None

    def check_permission(self, code: str) -> PermissionLevel:
        """Check if code is allowed to execute.

        Args:
            code: Python code to check

        Returns:
            Permission level: "whitelist", "session", or "confirm"
        """
        # 信頼モード（ADR-0002 §9）は全コードを whitelist 扱いで即実行。
        # pytest の E2E fixture で subprocess 限定で付与される想定。
        if self._trusted_mode:
            return "whitelist"

        # Normalize code (remove leading/trailing whitespace)
        normalized_code = code.strip()

        # Level 0: Check whitelist
        # 手で消した許可がその場で効かなくなるよう、毎回ファイルを読む
        self.whitelist = self._load_whitelist()
        if normalized_code in self.whitelist:
            return "whitelist"

        # Level 1: Check session permission
        if normalized_code in self.session_allowed:
            return "session"

        # Level 2: Confirmation required
        return "confirm"

    @property
    def trusted_mode(self) -> bool:
        """`QPUPPETEER_TRUSTED_MODE=1` が初期化時に設定されていたか。"""
        return self._trusted_mode

    def add_to_whitelist(self, code: str) -> str | None:
        """Add code to permanent whitelist.

        Args:
            code: Python code to whitelist

        Returns:
            ファイルに残せなかった理由。残せたら None。
        """
        normalized_code = code.strip()

        def add(allowed: list[str]) -> list[str]:
            if normalized_code in {entry.strip() for entry in allowed}:
                return allowed
            return [*allowed, normalized_code]

        error = self._update_file(add)
        self.whitelist = self._load_whitelist()
        return error

    def add_to_session(self, code: str) -> None:
        """Add code to session-only permission.

        Args:
            code: Python code to allow for this session
        """
        normalized_code = code.strip()
        self.session_allowed.add(normalized_code)

    def remove_from_whitelist(self, code: str) -> str | None:
        """Remove code from permanent whitelist.

        Args:
            code: Python code to remove

        Returns:
            ファイルから消せなかった理由。消せたら None。
        """
        normalized_code = code.strip()
        error = self._update_file(
            lambda allowed: [entry for entry in allowed if entry.strip() != normalized_code]
        )
        self.whitelist = self._load_whitelist()
        return error

    def clear_session(self) -> None:
        """Clear all session permissions."""
        self.session_allowed.clear()

    def is_whitelisted(self, code: str) -> bool:
        """Check if code is in permanent whitelist.

        Args:
            code: Python code to check

        Returns:
            True if whitelisted, False otherwise
        """
        self.whitelist = self._load_whitelist()
        return code.strip() in self.whitelist

    def is_session_allowed(self, code: str) -> bool:
        """Check if code is allowed for current session.

        Args:
            code: Python code to check

        Returns:
            True if session-allowed, False otherwise
        """
        return code.strip() in self.session_allowed

    def get_whitelist(self) -> list[str]:
        """Get all whitelisted code patterns.

        Returns:
            List of whitelisted code patterns
        """
        self.whitelist = self._load_whitelist()
        return sorted(self.whitelist)

    def get_session_allowed(self) -> list[str]:
        """Get all session-allowed code patterns.

        Returns:
            List of session-allowed code patterns
        """
        return sorted(self.session_allowed)
