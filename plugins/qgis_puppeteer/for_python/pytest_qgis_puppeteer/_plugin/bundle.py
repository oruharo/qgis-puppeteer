"""失敗したときの記録（スクリーンショット・画面の木・ログ）を書き出す。"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import pytest

from pytest_qgis_puppeteer._environments import EnvironmentSpec, resolve_qgis_setting
from pytest_qgis_puppeteer._plugin.checks import read_messages
from pytest_qgis_puppeteer._plugin.settings import (
    bool_setting,
    resolve_qgis_args_with_env,
    resolve_qgis_command_with_env,
)
from pytest_qgis_puppeteer._plugin.state import (
    CONFIG_ATTR_ACTIVE_FRESH_WORKERS,
    CONFIG_ATTR_HUB_STDERR_BUF,
    CONFIG_ATTR_HUB_STDOUT_BUF,
    DEFAULT_DIAG_DIR,
    ENV_QGIS_BIN,
    get_active_env,
    silent_of,
    targets_of,
    uses_automation_client,
)
from pytest_qgis_puppeteer._report_secrets import Secrets
from pytest_qgis_puppeteer._routing import Silent, Target, quick_calls

logger = logging.getLogger(__name__)


def _safe_filename(name: str) -> str:
    keep = []
    for ch in name:
        if ch.isalnum() or ch in ("-", "_", "."):
            keep.append(ch)
        else:
            keep.append("_")
    return "".join(keep).strip("_")[:120]


def resolve_diag_capture_screenshots(config: pytest.Config) -> bool:
    """``qgis_diag_capture_screenshots`` ini を bool で解釈する。

    "true"/"yes"/"1"/"on" が真、"false"/"no"/"0"/"off" が偽（pytest ini の慣例）。
    未指定 / 空文字列は **既定 True**（ON）、それ以外は ``UsageError``。
    """
    return bool_setting(config, "qgis_diag_capture_screenshots") is not False


def pending_screenshot_dir(config: pytest.Config, node: pytest.Item) -> Path:
    """B5b: per-action screenshot の pending dir を作る。

    ``<diag_root>/_pending/<safe_nodeid>_<ts>``。失敗時は同じ disk volume に置かれる
    ``<diag_root>/<bundle_dir>/screenshots`` へ rename される（atomic）。

    test ごとに timestamp を含めて衝突を避ける（同じ test を連続で回した時の race も
    防ぐ）。``_safe_filename`` で nodeid を path-safe 化。
    """
    diag_root = Path(config.getini("qgis_diag_dir") or DEFAULT_DIAG_DIR)
    active_env = get_active_env(config)
    if active_env is not None:
        diag_root = diag_root.parent / active_env.name / diag_root.name
    safe_name = _safe_filename(node.nodeid)
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    return _new_folder(diag_root / "_pending" / f"{safe_name}_{timestamp}")


def _new_folder(path: Path) -> Path:
    """``path`` を作る。もうあれば ``-2`` などを足す。

    名前は置き換えと切り詰めで縮めるので、別のテストが同じ秒に落ちると重なる。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    found, n = path, 1
    while True:
        try:
            found.mkdir()
            return found
        except FileExistsError:
            n += 1
            found = path.with_name(f"{path.name}-{n}")


def _build_diag_meta(
    item: pytest.Item,
    *,
    report: pytest.TestReport | None,
    call: pytest.CallInfo[Any] | None,
    bundle_dir: Path,
    active_env: EnvironmentSpec | None,
    instances: list[Any] | None,
) -> dict[str, Any]:
    """diagnostic bundle の meta.json 内容を組み立てる（pure 関数）。

    ADR-0002 §13 の meta.json 仕様に準拠:

    - test 識別: nodeid / safe_name / timestamp
    - environment: env_name / qgis_bin / qgis_args / qgis_command 解決値
    - 失敗情報: exception type / message
    - Worker: instance_id 一覧 + label / pid / project

    どのフィールドも best-effort で、失敗時は None / 空配列を入れる。
    """
    config = item.config
    qgis_bin = resolve_qgis_setting(
        cli_value=config.getoption("qgis_bin", default=None),
        env_value=os.environ.get(ENV_QGIS_BIN),
        env_spec_value=active_env.qgis_bin if active_env is not None else None,
        ini_value=config.getini("qgis_bin"),
    )
    qgis_command = resolve_qgis_command_with_env(config, active_env)
    qgis_args = resolve_qgis_args_with_env(config, active_env)

    exc_type: str | None = None
    exc_message: str | None = None
    if call is not None and call.excinfo is not None:
        exc_type = call.excinfo.type.__name__
        try:
            exc_message = str(call.excinfo.value)
        except Exception:  # noqa: BLE001
            exc_message = "<unrepresentable>"

    when: str | None = None
    if report is not None:
        when = report.when

    return {
        "schema_version": 1,
        "nodeid": item.nodeid,
        "bundle_dir": str(bundle_dir),
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z") or time.strftime("%Y-%m-%dT%H:%M:%S"),
        "outcome": "failed" if report and report.failed else "unknown",
        "when": when,
        "exception_type": exc_type,
        "exception_message": exc_message,
        "env_name": active_env.name if active_env is not None else None,
        "env_description": (active_env.description if active_env is not None else None),
        "qgis_bin": qgis_bin if isinstance(qgis_bin, str) else None,
        "qgis_args": list(qgis_args),
        "qgis_command": list(qgis_command) if qgis_command else [],
        "instances": [
            {
                "instance_id": getattr(i, "instance_id", None),
                "label": getattr(i, "label", None),
                "pid": getattr(i, "pid", None),
                "project": getattr(i, "project", None),
            }
            for i in (instances or [])
        ],
    }


def _dump_qgis_state(
    client: Any, folder: Path, target: Target, silent: Silent, secrets: Secrets
) -> None:
    """QGIS 1 つの画像、UI ツリー、未捕捉例外、メッセージを ``folder`` に書く（best-effort）。"""
    options = target.options()

    def screenshot() -> None:
        client.screenshot(output_path=str(folder / "screenshot.png"), **options)

    def snapshot_ui() -> None:
        snap = client.snapshot_ui(include_main_window=True, max_depth=12, **options)
        (folder / "snapshot_ui.json").write_text(
            json.dumps(secrets.mask_json(snap), ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def get_recent_exceptions() -> None:
        # ADR-0002 §17 / Roadmap "Qt 未捕捉例外"。makereport が pass→fail 格上げした
        # 場合の証拠物件。失敗オリジナルが Qt slot 例外のとき、longrepr に同じ内容を
        # 入れているが bundle にも独立 file として残す。
        excs = client.get_recent_exceptions(**options)
        if excs:
            (folder / "uncaught_exceptions.json").write_text(
                json.dumps(secrets.mask_json(excs), ensure_ascii=False, indent=2), encoding="utf-8"
            )

    def get_recent_messages() -> None:
        # #5 / ロードマップ B5c。判定を有効にしていなくても出す。判定が有効なら call
        # 直前に消去しているので call 中のもの、無効なら QGIS の起動（プラグインの
        # 読み込み）以降の直近の分（リングバッファ）。
        messages = read_messages(client, target)
        (folder / "qgis_messages.jsonl").write_text(
            "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in secrets.mask_json(messages)),
            encoding="utf-8",
        )

    folder.mkdir(parents=True, exist_ok=True)
    # 画像は描き終わりを待つので最後に（応答しない QGIS は、その前の問い合わせで分かる）
    for dump in (snapshot_ui, get_recent_exceptions, get_recent_messages, screenshot):
        if silent.covers(target):
            return  # 途中で応答しなくなった。残りも同じだけ待つことになる
        try:
            dump()
        except Exception:  # noqa: BLE001
            logger.warning("%s() failed during diagnostic dump", dump.__name__, exc_info=True)


def dump_diagnostic_bundle(
    item: pytest.Item,
    *,
    report: pytest.TestReport | None = None,
    call: pytest.CallInfo[Any] | None = None,
    secrets: Secrets | None = None,
) -> None:
    """失敗テストの Worker 状態 + メタ情報を diag dir に dump（best-effort）。

    出力ファイル（ADR-0002 §13）:

    - ``screenshot.png``: マップキャンバスの画像（``qgis_screenshot``）。
      メインウィンドウやダイアログは写らない
    - ``snapshot_ui.json``: ``qgis_snapshot_ui`` の出力
    - ``list_instances.json``: Hub に register 中の Worker 一覧
    - ``meta.json``: nodeid / env / qgis_bin / exception / instances 等
    - ``traceback.txt``: pytest report.longrepr のテキスト形
    - ``hub_stdout.log`` / ``hub_stderr.log``: Hub プロセスの直近出力
    - ``qgis_messages.jsonl``: #5。Worker が記録した QgsMessageLog のメッセージ
    - ``actions.jsonl``: B5a 追加。test 中の各 Worker call の timeline
      （schema_version=1。``ts`` / ``command`` / ``params`` / ``result`` /
      ``error`` / ``duration_ms`` / ``step_path`` / ``instance``）

    QGIS が 2 つ以上あれば、テストの宛先のものを直下に、ほかの QGIS の画像・UI ツリー・
    例外・メッセージを ``qgis-<名前>/`` に入れる。応答しない QGIS には聞かず、
    ``meta.json`` の ``not_collected`` に理由を書く。``secrets`` はどのファイルにも
    書かない。
    """
    if not uses_automation_client(item):
        return
    try:
        client = getattr(item, "funcargs", {}).get("qgis_client")
    except Exception:  # noqa: BLE001
        return
    if client is None:
        return

    secrets = secrets or Secrets()
    mask = secrets.mask
    diag_root = Path(item.config.getini("qgis_diag_dir") or DEFAULT_DIAG_DIR)
    # ADR-0003 Phase 1: artifacts を env 別に分離（outputs/<env_name>/diagnostics/...）
    active_env = get_active_env(item.config)
    if active_env is not None:
        diag_root = diag_root.parent / active_env.name / diag_root.name
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    safe_name = _safe_filename(item.nodeid)
    try:
        bundle_dir = _new_folder(diag_root / f"{safe_name}_{timestamp}")
    except OSError:
        logger.warning("Could not create a diagnostic dir in %s", diag_root, exc_info=True)
        return

    # list_instances（meta.json でも使うので一度だけ取って共有）
    instances: list[Any] = []
    try:
        instances = list(client.list_instances())
        (bundle_dir / "list_instances.json").write_text(
            json.dumps(
                secrets.mask_json(
                    [
                        {
                            "instance_id": i.instance_id,
                            "label": i.label,
                            "pid": i.pid,
                            "project": i.project,
                        }
                        for i in instances
                    ]
                ),
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception:  # noqa: BLE001
        logger.warning("list_instances() failed during diagnostic dump", exc_info=True)

    # QGIS ごとの状態。今の宛先のものはバンドルの直下、ほかの QGIS のものは qgis-<名前>/
    targets = targets_of(item, client)
    silent = silent_of(item)
    not_collected = {name: "QGIS is not responding" for name in sorted(targets.unresponsive)}
    with quick_calls(client, silent):
        for i, target in enumerate(targets.ask):
            name = targets.describe(target.instance)
            if silent.covers(target):
                not_collected[name] = "QGIS did not answer an earlier command in this test"
                continue
            folder = bundle_dir if i == 0 else bundle_dir / _safe_filename(f"qgis-{name}")
            _dump_qgis_state(client, folder, target, silent, secrets)

    # meta.json
    try:
        meta = _build_diag_meta(
            item,
            report=report,
            call=call,
            bundle_dir=bundle_dir,
            active_env=active_env,
            instances=instances,
        )
        if not_collected:
            meta["not_collected"] = not_collected
        (bundle_dir / "meta.json").write_text(
            json.dumps(secrets.mask_json(meta), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:  # noqa: BLE001
        logger.warning("meta.json failed during diagnostic dump", exc_info=True)

    # traceback.txt
    if report is not None and report.longrepr is not None:
        try:
            (bundle_dir / "traceback.txt").write_text(mask(str(report.longrepr)), encoding="utf-8")
        except Exception:  # noqa: BLE001
            logger.warning("traceback.txt failed during diagnostic dump", exc_info=True)

    # hub_stdout.log / hub_stderr.log
    for attr, filename in (
        (CONFIG_ATTR_HUB_STDOUT_BUF, "hub_stdout.log"),
        (CONFIG_ATTR_HUB_STDERR_BUF, "hub_stderr.log"),
    ):
        buf = getattr(item.config, attr, None)
        if buf is None:
            continue  # dev mode 等で qgis_hub_process が走らなかったケース
        try:
            (bundle_dir / filename).write_text(
                mask("\n".join(buf) + ("\n" if buf else "")),
                encoding="utf-8",
            )
        except Exception:  # noqa: BLE001
            logger.warning("%s failed during diagnostic dump", filename, exc_info=True)

    # ADR-0004 Phase 2: fresh_qgis で spawn 中の worker の captured stdout/stderr。
    # active dict に worker が居るのは「test 中に fresh_qgis で立てて、まだ
    # ``spawn_qgis()`` の with を抜けていない」状態。register timeout 等で setup phase
    # 失敗のケースは worker reference が無いので skip（今後 spawn 内例外への attach は
    # 別タスクで検討）。
    active_fresh: dict[str, Any] | None = getattr(
        item.config, CONFIG_ATTR_ACTIVE_FRESH_WORKERS, None
    )
    if active_fresh:
        worker = active_fresh.get(item.nodeid)
        if worker is not None:
            try:
                # どの QGIS で動いたか（ラベルはテスト名を縮めたものになりうる、#13）
                (bundle_dir / "fresh_qgis.json").write_text(
                    json.dumps(
                        {
                            "nodeid": item.nodeid,
                            "instance_id": worker.instance_id,
                            "label": worker.label,
                            "pid": worker.pid,
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
            except Exception:  # noqa: BLE001
                logger.warning("fresh_qgis.json failed during diagnostic dump", exc_info=True)
            try:
                stdout_lines = worker.captured_stdout()
                stderr_lines = worker.captured_stderr()
                (bundle_dir / "spawn_stdout.log").write_text(
                    mask("\n".join(stdout_lines) + ("\n" if stdout_lines else "")),
                    encoding="utf-8",
                )
                (bundle_dir / "spawn_stderr.log").write_text(
                    mask("\n".join(stderr_lines) + ("\n" if stderr_lines else "")),
                    encoding="utf-8",
                )
            except Exception:  # noqa: BLE001
                logger.warning("spawn_stdout/stderr failed during diagnostic dump", exc_info=True)

    # actions.jsonl（ADR-0002 §13 / B5a）。recorder が attach されていなければ skip。
    # client.get_recorder() が公開 API。空 actions の test でも空 file が生成される
    # （bundle に「ファイルが在る = 確実に試みた」と分かる方が運用が楽）。
    try:
        recorder = client.get_recorder() if hasattr(client, "get_recorder") else None
    except Exception:  # noqa: BLE001
        recorder = None
    if recorder is not None:
        try:
            recorder.dump_jsonl(bundle_dir / "actions.jsonl", mask=secrets.mask_json)
        except Exception:  # noqa: BLE001
            logger.warning("actions.jsonl failed during diagnostic dump", exc_info=True)

        # B5b: per-action screenshots を pending dir から bundle/screenshots/ へ移動。
        # actions.jsonl 内の screenshot_path は ``screenshots/<seq>.png`` の bundle
        # 相対 path として記録されているので、rename 後にそのまま整合する。
        ss_dir = recorder.screenshot_dir
        if ss_dir is not None and ss_dir.exists():
            target = bundle_dir / "screenshots"
            try:
                if not target.exists():
                    ss_dir.rename(target)  # atomic if same volume
                else:
                    # target が既に在るレアケース（手動再実行等）。中身を merge して移動。
                    import shutil

                    target.mkdir(parents=True, exist_ok=True)
                    for f in ss_dir.iterdir():
                        shutil.move(str(f), str(target / f.name))
                    shutil.rmtree(ss_dir, ignore_errors=True)
            except OSError:
                logger.warning(
                    "Could not move pending screenshots %s -> %s", ss_dir, target, exc_info=True
                )

    logger.info("Diagnostic bundle written to %s", bundle_dir)
