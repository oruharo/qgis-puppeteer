"""`plugins/qgis_puppeteer/` を、QGIS のプラグインリポジトリと同じ道具で検査する。

plugins.qgis.org はアップロードされた版を Bandit と detect-secrets で検査し、
指摘が 1 件でもあると（警告の規則でも）その版を止める。アップロードの前に
気づけるよう、同じ検査をここで行う。

- 検査の内容: https://plugins.qgis.org/docs/security-scanning
- 指摘は、まずコードを直して消す。意図した使い方で直しようがないものだけ、理由の
  コメントを添えて、その行に ``# nosec <規則>`` を付ける

usage (repo root):

    uv run python scripts/scan_plugin.py    # 指摘があれば exit 1
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / "plugins" / "qgis_puppeteer"
# リポジトリ側で切られている規則（subprocess の import。使い方は B603 などが見る）
SKIPPED_BANDIT_RULES = "B404"


def _run_json(*args: str) -> dict[str, Any]:
    """道具を動かし、標準出力の JSON を返す。JSON が出なければ止まる。"""
    done = subprocess.run(
        [sys.executable, "-m", *args],
        cwd=PLUGIN,
        env={**os.environ, "PYTHONUTF8": "1"},
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    try:
        report: dict[str, Any] = json.loads(done.stdout)
    except json.JSONDecodeError:
        sys.exit(f"[scan_plugin] {args[0]} failed (exit {done.returncode}):\n{done.stderr}")
    return report


def _bandit() -> list[str]:
    report = _run_json("bandit", "-r", ".", "-s", SKIPPED_BANDIT_RULES, "-f", "json", "--quiet")
    found = [
        f"{r['filename']}:{r['line_number']}: {r['test_id']} {r['issue_text']}"
        for r in report["results"]
    ]
    # 読めなかったファイルは検査されていないので、指摘と同じに扱う
    return found + [f"{e['filename']}: not scanned: {e['reason']}" for e in report["errors"]]


def _detect_secrets() -> list[str]:
    report = _run_json(
        "detect_secrets",
        "scan",
        "--all-files",
        "--exclude-files",
        r"metadata\.txt",
        "--exclude-files",
        "__pycache__",
        ".",
    )
    return [
        f"{path}:{secret['line_number']}: {secret['type']}"
        for path, secrets in report["results"].items()
        for secret in secrets
    ]


def main() -> int:
    findings = _bandit() + _detect_secrets()
    for finding in findings:
        print(finding)
    if findings:
        print(f"[scan_plugin] {len(findings)} finding(s); plugins.qgis.org would block this")
        return 1
    print("[scan_plugin] ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
