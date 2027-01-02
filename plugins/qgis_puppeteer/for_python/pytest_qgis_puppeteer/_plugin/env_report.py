"""環境ごとに流した結果をまとめて、表と ``summary.json`` にする。"""

from __future__ import annotations

import json
import logging
import os
import time
import xml.etree.ElementTree as ET  # nosec B405  # 読むのは自分の書いた junit xml だけ
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from pytest_qgis_puppeteer._plugin.state import (
    CONFIG_ATTR_ENV_STATS,
    DEFAULT_DIAG_DIR,
    SUMMARY_SCHEMA_VERSION,
    get_active_env,
)

logger = logging.getLogger(__name__)


def _outputs_root(config: pytest.Config) -> Path:
    """``outputs/`` のルートを ``qgis_diag_dir`` の親から推定する。

    ``qgis_diag_dir`` の既定 ``outputs/diagnostics`` から ``.parent`` で ``outputs``
    を取る。ユーザーが diag dir を絶対パスや別構成にしている場合もそれに追随する
    （例: ``/tmp/diag`` → ``/tmp``）。
    """
    diag_dir = Path(config.getini("qgis_diag_dir") or DEFAULT_DIAG_DIR)
    return diag_dir.parent


def _env_output_dir(config: pytest.Config, env_name: str) -> Path:
    """``outputs/<env_name>/`` パスを返す（ADR-0003 Phase 1 と同じ規則）。"""
    return _outputs_root(config) / env_name


def ensure_env_session_start(config: pytest.Config) -> dict[str, Any]:
    """child の session start 時刻を ``CONFIG_ATTR_ENV_STATS`` に記録する（idempotent）。

    ADR-0003 Phase 3: ``pytest_sessionstart`` で初期化、``pytest_sessionfinish`` で
    duration 計算に使う。terminalreporter から count は取得するので、ここでは時刻のみ。
    """
    stats: dict[str, Any] | None = getattr(config, CONFIG_ATTR_ENV_STATS, None)
    if stats is None:
        stats = {
            "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "started_monotonic": time.monotonic(),
        }
        setattr(config, CONFIG_ATTR_ENV_STATS, stats)
    return stats


def _collect_counts_from_terminalreporter(
    config: pytest.Config,
) -> tuple[dict[str, int], list[str]]:
    """child 側で ``terminalreporter.stats`` から outcome 別 count + failed nodeid を集める。

    pytest の terminalreporter.stats は ``{outcome_name: [TestReport, ...]}`` の辞書。
    outcome name の代表値:
    - ``"passed"`` / ``"failed"`` / ``"skipped"`` / ``"error"`` / ``"xfailed"`` / ``"xpassed"``

    failed_tests には call-phase failed と setup/teardown errored の両方の nodeid を
    重複なく入れる（ADR-0003 §"`--maxfail` 累計" の cumulative_fails と整合させる）。
    """
    counts = {
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "errored": 0,
        "xfailed": 0,
        "xpassed": 0,
    }
    failed_tests: list[str] = []
    seen: set[str] = set()
    tr = config.pluginmanager.get_plugin("terminalreporter")
    if tr is None:
        return counts, failed_tests
    stats: dict[str, list[Any]] = getattr(tr, "stats", {}) or {}

    name_map = {
        "passed": "passed",
        "failed": "failed",
        "skipped": "skipped",
        "error": "errored",
        "xfailed": "xfailed",
        "xpassed": "xpassed",
    }
    for tr_key, our_key in name_map.items():
        reports = stats.get(tr_key, []) or []
        # passed には setup/teardown phase も入る。pytest_terminalreporter の慣例:
        # stats["passed"] は call passed のみ。stats["failed"] は call failed のみ。
        # stats["error"] は setup/teardown failed。
        # 全部そのまま count しても合計は概ね正しい（pytest 標準集計と同じ）。
        if our_key in ("failed", "errored"):
            for rep in reports:
                nodeid = getattr(rep, "nodeid", None)
                if isinstance(nodeid, str) and nodeid not in seen:
                    failed_tests.append(nodeid)
                    seen.add(nodeid)
        counts[our_key] = len(reports)
    return counts, failed_tests


def write_env_stats(config: pytest.Config, *, exitstatus: int) -> None:
    """active env がある child 側で ``_env_stats.json`` を書き出す（ADR-0003 Phase 3）。"""
    active_env = get_active_env(config)
    if active_env is None:
        return
    session_meta = ensure_env_session_start(config)
    finished_monotonic = time.monotonic()
    duration_s = round(
        finished_monotonic - session_meta.get("started_monotonic", finished_monotonic),
        3,
    )
    counts, failed_tests = _collect_counts_from_terminalreporter(config)
    payload = {
        "schema_version": SUMMARY_SCHEMA_VERSION,
        "env_name": active_env.name,
        "exitcode": int(exitstatus),
        "started_at": session_meta["started_at"],
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "duration_s": duration_s,
        "counts": counts,
        "failed_tests": failed_tests,
    }
    out_dir = _env_output_dir(config, active_env.name)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "_env_stats.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    logger.info(
        "Phase 3: wrote %s (env=%s, exit=%d, counts=%s)",
        out_dir / "_env_stats.json",
        active_env.name,
        exitstatus,
        counts,
    )


@dataclass(frozen=True)
class EnvJunitEntry:
    """まとめる JUnit XML の 1 env 分。"""

    env_name: str
    # 子が書いたはずのファイル（無いこともある）
    path: Path
    exitcode: int
    # 回さなかった env の理由（``--maxfail`` の累計、前の env の hard error）。回した env は None
    not_run_reason: str | None = None


def requested_junit_path(config: pytest.Config) -> Path | None:
    """``--junit-xml`` の書き出し先（pytest の junitxml と同じ解決）。無ければ None。"""
    xmlpath = getattr(config.option, "xmlpath", None)
    if not xmlpath:
        return None
    expanded = os.path.expanduser(os.path.expandvars(str(xmlpath)))
    return Path(os.path.normpath(os.path.abspath(expanded)))


def child_junit_path(config: pytest.Config, env_name: str) -> Path:
    """複数の env を回すとき、子に書かせる JUnit XML（``outputs/<env>/junit.xml``）。"""
    return Path(os.path.abspath(_env_output_dir(config, env_name) / "junit.xml"))


def why_not_run(env_stats: dict[str, Any]) -> str | None:
    reason = env_stats.get("skipped_reason")
    if isinstance(reason, str) and reason.startswith("not_run_"):
        return reason
    return None


def merge_env_junit_reports(entries: Sequence[EnvJunitEntry]) -> ET.ElementTree[ET.Element]:
    """env ごとの JUnit XML を、env ごとの ``<testsuite>`` を並べた 1 つにまとめる。

    - ``<testsuite name>`` は env 名、``<testcase classname>`` は ``<env>::<元の classname>``
      （テスト名だけを並べる集計でも、どの env の結果か分かるように）
    - 回さなかった env は、skipped のテストを 1 件持つ testsuite
    - 回したのにファイルが無い・読めない env は、error のテストを 1 件持つ testsuite
      （黙って抜けないように）
    - ``<testsuites>`` には全体の件数と時間を書く
    """
    root = ET.Element("testsuites", name="pytest tests")
    for entry in entries:
        for suite in _env_testsuites(entry):
            root.append(suite)
    totals = dict.fromkeys(("tests", "failures", "errors", "skipped"), 0)
    total_time = 0.0
    for suite in root:
        for key in totals:
            totals[key] += int(suite.get(key) or 0)
        total_time += float(suite.get("time") or 0)
    for key, value in totals.items():
        root.set(key, str(value))
    root.set("time", f"{total_time:.3f}")
    return ET.ElementTree(root)


def _env_testsuites(entry: EnvJunitEntry) -> list[ET.Element]:
    name = entry.env_name
    if entry.not_run_reason is not None:
        return [
            _placeholder_suite(
                name,
                "skipped",
                f"env {name!r} was not run ({entry.not_run_reason})",
            )
        ]
    try:
        # 自分で起こした子の pytest が書いた junit xml だけを読む
        child_root = ET.parse(entry.path).getroot()  # nosec B314
    except (OSError, ET.ParseError) as e:
        return [
            _placeholder_suite(
                name,
                "error",
                f"env {name!r} exited with code {entry.exitcode} without a readable "
                f"JUnit XML at {entry.path} ({type(e).__name__})",
            )
        ]
    suites = [child_root] if child_root.tag == "testsuite" else child_root.findall("testsuite")
    prefix = f"{name}::"
    for suite in suites:
        suite.set("name", name)
        for testcase in suite.iter("testcase"):
            cls = testcase.get("classname") or ""
            testcase.set("classname", f"{prefix}{cls}" if cls else name)
    return suites


def _placeholder_suite(env_name: str, kind: str, message: str) -> ET.Element:
    """テストの結果が無い env の testsuite（``kind`` は ``skipped`` か ``error``）。"""
    suite = ET.Element(
        "testsuite",
        name=env_name,
        errors="1" if kind == "error" else "0",
        failures="0",
        skipped="1" if kind == "skipped" else "0",
        tests="1",
        time="0.000",
    )
    testcase = ET.SubElement(suite, "testcase", classname=env_name, name="env")
    ET.SubElement(testcase, kind, message=message)
    return suite


def forget_child_stats(config: pytest.Config, env_name: str) -> bool:
    """前の回の ``_env_stats.json`` を消す。子が書く前に止まったとき、取り違えないように。

    Returns:
        前の回のものが残っていなければ True。消せなくても、ほかの env は回す。
    """
    path = _env_output_dir(config, env_name) / "_env_stats.json"
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:  # ほかのプロセスが開いている、名前にファイル名にできない字がある
        logger.warning("Could not delete the previous %s: %s", path, exc)
        return False
    return True


def read_child_stats(config: pytest.Config, env_name: str) -> dict[str, Any] | None:
    """meta-parent が child の ``_env_stats.json`` を読む（無ければ None）。"""
    path = _env_output_dir(config, env_name) / "_env_stats.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        logger.warning("Could not parse %s", path, exc_info=True)
        return None


def empty_env_stats(env_name: str, *, exitcode: int, reason: str) -> dict[str, Any]:
    """maxfail 累計で skip された env や、stats 不在の env 用の placeholder。"""
    return {
        "schema_version": SUMMARY_SCHEMA_VERSION,
        "env_name": env_name,
        "exitcode": exitcode,
        "started_at": None,
        "finished_at": None,
        "duration_s": 0.0,
        "counts": {
            "passed": 0,
            "failed": 0,
            "skipped": 0,
            "errored": 0,
            "xfailed": 0,
            "xpassed": 0,
        },
        "failed_tests": [],
        "skipped_reason": reason,
    }


def write_summary_json(
    config: pytest.Config,
    *,
    env_results: list[dict[str, Any]],
    aggregated_exit: int,
    started_at: str,
) -> None:
    """meta-parent が ``outputs/summary.json`` を書く（ADR-0003 Phase 3）。"""
    totals: dict[str, int] = {
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "errored": 0,
        "xfailed": 0,
        "xpassed": 0,
    }
    for env_stats in env_results:
        for k, v in env_stats.get("counts", {}).items():
            totals[k] = totals.get(k, 0) + int(v)
    payload = {
        "schema_version": SUMMARY_SCHEMA_VERSION,
        "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "exit_code": int(aggregated_exit),
        "envs": env_results,
        "totals": totals,
    }
    out = _outputs_root(config) / "summary.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    logger.info("Phase 3: wrote %s (envs=%d totals=%s)", out, len(env_results), totals)
