"""
Python Code Executor with 3-Tier Permission System

This module provides safe Python code execution with:
- Level 0: Whitelist (always allowed)
- Level 1: Session permission (allowed for current session)
- Level 2: Confirmation required (ask before execution)
"""

from __future__ import annotations

import io
import logging
import traceback
from contextlib import redirect_stderr, redirect_stdout
from typing import Any

from qgis.gui import QgisInterface

from qgis_puppeteer.errors import add_details, failure, is_failure

from .code_analyzer import CodeAnalyzer
from .code_result import run_code
from .kept_contexts import keep_if_referenced
from .permission_manager import PermissionManager

logger = logging.getLogger("qgis_puppeteer.python_executor")

# 信頼モードの実行記録を書く QgsMessageLog のタグ（ログパネルのタブ名）
AUDIT_LOG_TAG = "QGIS Puppeteer"

# Global permission manager instance
_permission_manager: PermissionManager | None = None


def get_permission_manager() -> PermissionManager:
    """Get the global permission manager instance.

    Returns:
        PermissionManager instance
    """
    global _permission_manager
    if _permission_manager is None:
        _permission_manager = PermissionManager()
    return _permission_manager


def execute_python(code: str, iface: QgisInterface | None = None) -> dict:
    """Execute Python code with 3-tier permission system.

    Args:
        code: Python code to execute
        iface: QGIS interface instance (optional, for GUI mode)

    Returns:
        Dictionary with execution results:
        - success: Whether execution was successful
        - requires_confirmation: Whether confirmation is required
        - risk_level: Risk level of the code
        - stdout: Standard output
        - stderr: Standard error
        - result_set: Whether the code assigned ``_result`` (False = side-effect
          only call, no value captured).
        - result: The captured value when JSON-serializable; otherwise None.
          A value is captured only via an explicit ``_result = ...`` assignment.
        - result_serializable: True if ``result`` holds the real value; False if
          the value could not be JSON-serialized (see ``result_repr``).
        - result_repr / result_type: repr and type name of the value, only when
          not serializable (diagnostics; ``result`` stays None in that case).
        On failure: :mod:`qgis_puppeteer.errors` (``python_error``; ``details`` holds
        traceback, stdout and stderr).
        - permission_level: Permission level used
    """
    # Get permission manager
    pm = get_permission_manager()

    # Check permission
    permission = pm.check_permission(code)

    # Analyze code
    analysis = CodeAnalyzer.analyze(code)

    # If confirmation required, return analysis and wait for user decision
    if permission == "confirm":
        return {
            "success": False,
            "requires_confirmation": True,
            "risk_level": analysis["risk_level"],
            "analysis": analysis,
            "permission_level": "confirm",
            "message": "Code requires confirmation before execution",
            "code": code,
        }

    # Permission granted, execute code
    return _execute_code_internal(code, iface, permission, analysis)


def execute_with_permission(
    code: str,
    permission_choice: str,
    iface: QgisInterface | None = None,
) -> dict:
    """Execute code after user has made permission choice.

    Args:
        code: Python code to execute
        permission_choice: User's choice ("once", "session", "always", "cancel")
        iface: QGIS interface instance (optional)

    Returns:
        Dictionary with execution results. ``"always"`` を whitelist のファイルに残せ
        なかったときは、実行はして（許可はこの QGIS が動いている間だけ有効）、
        ``whitelist_error`` に理由を入れる。
    """
    if permission_choice == "cancel":
        return {
            "success": False,
            "cancelled": True,
            "message": "Execution cancelled by user",
        }

    # Get permission manager
    pm = get_permission_manager()

    # Apply permission choice
    whitelist_error = None
    if permission_choice == "always":
        whitelist_error = pm.add_to_whitelist(code)
        permission_level = "whitelist"
        if whitelist_error is not None:
            pm.add_to_session(code)
            permission_level = "session"
    elif permission_choice == "session":
        pm.add_to_session(code)
        permission_level = "session"
    elif permission_choice == "once":
        permission_level = "once"
    else:
        return failure("invalid_argument", f"Invalid permission choice: {permission_choice}")

    # Analyze and execute
    analysis = CodeAnalyzer.analyze(code)
    result = _execute_code_internal(code, iface, permission_level, analysis)
    if whitelist_error is not None:
        note = f"the permission was not saved and ends with this QGIS: {whitelist_error}"
        if is_failure(result):
            return add_details(result, whitelist_error=note)
        result["whitelist_error"] = note
    return result


def _execute_code_internal(
    code: str,
    iface: QgisInterface | None,
    permission_level: str,
    analysis: dict,
) -> dict:
    """Internal method to execute code.

    Args:
        code: Python code to execute
        iface: QGIS interface instance (optional)
        permission_level: Permission level used
        analysis: Code analysis results

    Returns:
        Dictionary with execution results
    """
    # 実行の辞書への参照は、この list だけにする（理由は kept_contexts）
    box = [_prepare_context(iface)]
    try:
        return _run_in_context(code, box, permission_level, analysis)
    finally:
        # 例外も、ここでは片付いている（traceback が辞書を参照しない）
        keep_if_referenced(box)


def _run_in_context(
    code: str, box: list[dict[str, Any]], permission_level: str, analysis: dict
) -> dict:
    """``box`` の辞書の中でコードを走らせ、結果か例外を dict にして返す。"""
    if get_permission_manager().trusted_mode:
        _log_trusted_exec(code)

    # Capture stdout/stderr
    stdout_buffer = io.StringIO()
    stderr_buffer = io.StringIO()

    try:
        with redirect_stdout(stdout_buffer), redirect_stderr(stderr_buffer):
            # exec 単一モードで実行し、明示 `_result` の捕捉状態と JSON 安全な
            # result フィールド群を得る（構文依存の魔法は持たない）。詳細は code_result。
            result_fields = run_code(code, box[0])

        out = {
            "success": True,
            "stdout": stdout_buffer.getvalue(),
            "stderr": stderr_buffer.getvalue(),
            "permission_level": permission_level,
            "risk_level": analysis["risk_level"],
        }
        out.update(result_fields)
        return out

    except BaseException as e:
        # SystemExit（sys.exit()）や KeyboardInterrupt も、そのコードの失敗にする。外へ
        # 抜けると、QGIS が終わるか、呼び出し側が答えの無いまま時間切れまで待つ
        return failure(
            "python_error",
            _error_text(e),
            traceback=traceback.format_exc(),
            stdout=stdout_buffer.getvalue(),
            stderr=stderr_buffer.getvalue(),
            permission_level=permission_level,
            risk_level=analysis["risk_level"],
        )


def _error_text(error: BaseException) -> str:
    if isinstance(error, SystemExit):
        return f"the code called sys.exit() (SystemExit: {error}); QGIS keeps running"
    if isinstance(error, Exception):
        return str(error)
    # KeyboardInterrupt などは文を持たないので、型の名前が無いと何が起きたか分からない
    return f"{type(error).__name__}: {error}"


def _log_trusted_exec(code: str) -> None:
    """信頼モードで確認なしに走るコードを QgsMessageLog に残す（先頭 200 文字）。

    人が見るのは QGIS のログパネル、pytest では失敗時の qgis_messages.jsonl。
    重さは NoLevel：pytest の QGIS は常に信頼モードなので、Info にすると
    ``qgis_fail_on_message_level = info`` のテストが execute_python のたびに
    落ちる。NoLevel は ``min_level`` の判定に掛からない。通知も出さない。
    """
    from qgis.core import Qgis, QgsMessageLog

    try:
        QgsMessageLog.logMessage(
            f"[trusted mode] exec: {code[:200]}", AUDIT_LOG_TAG, Qgis.MessageLevel.NoLevel, False
        )
    except Exception:  # noqa: BLE001 - 記録に失敗してもコードの実行は止めない
        logger.exception("Could not write the trusted mode record to QgsMessageLog")


def _prepare_context(iface: QgisInterface | None) -> dict[str, Any]:
    """Prepare execution context with QGIS objects.

    Args:
        iface: QGIS interface instance (optional)

    Returns:
        Dictionary with execution context
    """
    from qgis.core import (
        QgsCoordinateReferenceSystem,
        QgsExpression,
        QgsFeature,
        QgsFeatureRequest,
        QgsGeometry,
        QgsPointXY,
        QgsProject,
        QgsVectorLayer,
    )

    context = {
        # QGIS Core
        "QgsProject": QgsProject,
        "QgsVectorLayer": QgsVectorLayer,
        "QgsFeature": QgsFeature,
        "QgsGeometry": QgsGeometry,
        "QgsPointXY": QgsPointXY,
        "QgsFeatureRequest": QgsFeatureRequest,
        "QgsCoordinateReferenceSystem": QgsCoordinateReferenceSystem,
        "QgsExpression": QgsExpression,
        # Built-ins
        "print": print,
        "len": len,
        "str": str,
        "int": int,
        "float": float,
        "list": list,
        "dict": dict,
        "set": set,
        "tuple": tuple,
        "range": range,
        "enumerate": enumerate,
        "zip": zip,
        "map": map,
        "filter": filter,
        "sorted": sorted,
        "sum": sum,
        "min": min,
        "max": max,
        "abs": abs,
        "round": round,
    }

    # Add iface if available (GUI mode)
    if iface is not None:
        context["iface"] = iface

    return context
