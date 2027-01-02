"""環境（``qgis_environments.toml``）ごとに、子の pytest を起こす。"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

import pytest

from pytest_qgis_puppeteer._environments import (
    EnvironmentsConfig,
    aggregate_exit_codes,
    inject_maxfail,
    is_hard_exit_code,
    strip_env_args,
)
from pytest_qgis_puppeteer._plugin.env_report import (
    EnvJunitEntry,
    child_junit_path,
    empty_env_stats,
    forget_child_stats,
    merge_env_junit_reports,
    read_child_stats,
    requested_junit_path,
    why_not_run,
    write_summary_json,
)
from pytest_qgis_puppeteer._plugin.state import CONFIG_ATTR_MERGED_JUNIT, ENV_META_CHILD

logger = logging.getLogger(__name__)


def print_envs_and_exit(envs_config: EnvironmentsConfig | None) -> None:
    """``--qgis-list-envs`` 用に env 一覧を stdout に出して exit 0 する。

    pytest 外部からも grep / shell completion で読みやすい形式（``name<TAB>description``）。
    description が空の env は名前のみを出す。qgis_environments.toml が無ければ何も出さない。
    """
    lines: list[str] = []
    for env in envs_config.environments if envs_config is not None else ():
        if env.description:
            lines.append(f"{env.name}\t{env.description}")
        else:
            lines.append(env.name)
    output = "\n".join(lines) + "\n" if lines else ""
    sys.stdout.write(output)
    sys.stdout.flush()
    pytest.exit(reason="--qgis-list-envs", returncode=0)


def _build_child_argv(parent_args: Sequence[str], *, env_name: str) -> list[str]:
    """親 invocation の argv から ``--qgis-env=...`` を除去し、``--qgis-env=<env_name>`` を append。

    親の argv は ``config.invocation_params.args`` から取れる（pytest 公式 API）。
    """
    stripped = strip_env_args(parent_args)
    return [*stripped, f"--qgis-env={env_name}"]


def run_envs_and_aggregate(config: pytest.Config, env_names: Sequence[str]) -> int:
    """env 名のリストを順に子 invocation で回し、exit code を 1 つに集約する。

    env ごとに session を分けるのは、fixture の状態を混ぜないため。

    hard error（0/1/5 以外）を見たら break して即時伝播。それ以外は最後まで回して
    ``aggregate_exit_codes`` で集約する。各子の結果と最終集約コードは log にも残す。

    失敗の数は全部の env で足して数える:

    - 各子の ``_env_stats.json`` を読み、累計 fail を ``--maxfail`` と比較
    - 累計が ``--maxfail`` に達したら break。残 env は ``skipped_reason`` 付きで
      ``summary.json`` に記録
    - 全 env 完了後 ``outputs/summary.json`` を書き出す
    """
    parent_args = tuple(config.invocation_params.args)
    results: list[tuple[str, int]] = []
    env_results: list[dict[str, Any]] = []
    parent_started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # ``config.option.maxfail`` は argparse-parsed 値。0 = 無制限。
    parent_maxfail = int(getattr(config.option, "maxfail", 0) or 0)
    cumulative_fails = 0

    # --junit-xml があれば、子には env ごとのファイルへ書かせ、最後に親が 1 つにまとめる
    junit_target = requested_junit_path(config)

    # 子側で「自分は meta-parent から呼ばれた」と分かるよう env 変数で marker
    saved_meta_child = os.environ.get(ENV_META_CHILD)
    os.environ[ENV_META_CHILD] = "1"
    try:
        skipped_envs: list[str] = []
        for idx, name in enumerate(env_names):
            # maxfail 累計チェック（直前 env 完了後の判定）
            if parent_maxfail > 0 and cumulative_fails >= parent_maxfail:
                logger.warning(
                    "Meta-parent: cumulative fails %d reached --maxfail=%d; "
                    "skipping remaining env(s): %s",
                    cumulative_fails,
                    parent_maxfail,
                    ", ".join(env_names[idx:]),
                )
                skipped_envs = list(env_names[idx:])
                for skipped in skipped_envs:
                    env_results.append(
                        empty_env_stats(
                            skipped,
                            exitcode=0,
                            reason="not_run_due_to_cumulative_maxfail",
                        )
                    )
                break

            child_argv = _build_child_argv(parent_args, env_name=name)
            if parent_maxfail > 0:
                remaining = parent_maxfail - cumulative_fails
                # remaining > 0 はループ先頭の guard で保証
                child_argv = inject_maxfail(child_argv, remaining)
            forgotten = forget_child_stats(config, name)
            if junit_target is not None:
                child_junit = child_junit_path(config, name)
                with contextlib.suppress(OSError):
                    child_junit.unlink()  # 前の回のものを、この回の結果と取り違えない
                # 最後に足した値が、親の引数や ini の addopts の --junit-xml より勝つ
                child_argv = [*child_argv, f"--junit-xml={child_junit}"]

            logger.info(
                "Meta-parent: dispatching env=%s (cumulative_fails=%d) argv=%s",
                name,
                cumulative_fails,
                child_argv,
            )
            try:
                rc = pytest.main(child_argv)
            except SystemExit as exc:
                # pytest.main は通常 int を return するが、念のため SystemExit も拾う
                rc = int(exc.code) if exc.code is not None else 0
            rc_int = int(rc)
            results.append((name, rc_int))

            # 子が書いた _env_stats.json を読み、累計 fail / env_results を更新
            child_stats = read_child_stats(config, name) if forgotten else None
            if child_stats is None:
                # stats 不在 → exit code から推定（fail を 1 件以上と仮定するのは過剰
                # なので、child の counts が見えないままにする。maxfail 累計には影響しない）
                child_stats = empty_env_stats(name, exitcode=rc_int, reason="env_stats_missing")
            else:
                child_stats["exitcode"] = rc_int
            env_results.append(child_stats)
            counts = child_stats.get("counts", {}) or {}
            cumulative_fails += int(counts.get("failed", 0)) + int(counts.get("errored", 0))

            logger.info(
                "Meta-parent: env=%s finished exit=%d cumulative_fails=%d",
                name,
                rc_int,
                cumulative_fails,
            )
            if is_hard_exit_code(rc_int):
                logger.warning(
                    "Meta-parent: hard exit code %d from env=%s, aborting remaining envs",
                    rc_int,
                    name,
                )
                # hard error 時は残 env を skipped_reason 付きで記録
                for skipped in env_names[idx + 1 :]:
                    env_results.append(
                        empty_env_stats(skipped, exitcode=0, reason="not_run_due_to_hard_exit")
                    )
                break
    finally:
        if saved_meta_child is None:
            os.environ.pop(ENV_META_CHILD, None)
        else:
            os.environ[ENV_META_CHILD] = saved_meta_child

    strict = bool(getattr(config.option, "qgis_env_strict", False))
    aggregated = aggregate_exit_codes(results, strict=strict)
    logger.info(
        "Meta-parent: aggregated exit code = %d (strict=%s) from %d env(s): %s",
        aggregated,
        strict,
        len(results),
        ", ".join(f"{n}={c}" for n, c in results) or "<none>",
    )

    # outputs/summary.json を最後に書き出す
    try:
        write_summary_json(
            config,
            env_results=env_results,
            aggregated_exit=aggregated,
            started_at=parent_started_at,
        )
    except Exception:  # noqa: BLE001 - summary 書き出し失敗で test 結果を変えない
        logger.warning("Failed to write summary.json", exc_info=True)

    if junit_target is not None:
        entries = [
            EnvJunitEntry(
                env_name=str(r["env_name"]),
                path=child_junit_path(config, str(r["env_name"])),
                exitcode=int(r.get("exitcode", 0)),
                not_run_reason=why_not_run(r),
            )
            for r in env_results
        ]
        try:
            merged = merge_env_junit_reports(entries)
        except Exception:  # noqa: BLE001 - JUnit のまとめに失敗しても test 結果は変えない
            logger.warning("Failed to merge the JUnit XML of the envs", exc_info=True)
        else:
            setattr(config, CONFIG_ATTR_MERGED_JUNIT, (junit_target, merged))
    return aggregated


def record_envs_not_run(
    config: pytest.Config, env_names: Sequence[str], *, exitstatus: int
) -> None:
    """親が子を回す前に終わったことを ``summary.json`` に書く（前の回のものを残さない）。"""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        write_summary_json(
            config,
            env_results=[
                empty_env_stats(name, exitcode=0, reason="not_run_due_to_parent_exit")
                for name in env_names
            ],
            aggregated_exit=exitstatus,
            started_at=now,
        )
    except Exception:  # noqa: BLE001 - summary 書き出し失敗で test 結果を変えない
        logger.warning("Failed to write summary.json", exc_info=True)
