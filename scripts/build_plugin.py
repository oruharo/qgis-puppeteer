"""plugins.qgis.org に上げるプラグインの zip を `dist/` に作る。

zip の中身は、いまのコミット（HEAD）の `plugins/qgis_puppeteer/`。作業フォルダから
集めないので、`__pycache__` や手元だけのファイルは入らず、どのコミットの版かも分かる
（zip のコメントにコミットの ID が入る）。コミットしていない変更があれば作らない。

できた zip は、サイトがアップロードのときに見る決まりに照らして確かめる。中身の検査
（Bandit と detect-secrets）は `scripts/scan_plugin.py`、版の番号が揃っているかは
テストが見る。

- サイトの決まり: https://plugins.qgis.org/docs/publish と、サイトのソースの
  ``qgis-app/plugins/validator.py``
- サイトは tracker・repository・homepage の URL が開けるかも見る。ここでは見ない

usage (repo root):

    uv run python scripts/build_plugin.py    # dist/qgis_puppeteer-<版>.zip
"""

from __future__ import annotations

import configparser
import subprocess
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PACKAGE = "qgis_puppeteer"
MAX_SIZE = 25_000_000
REQUIRED_FILES = ("__init__.py", "metadata.txt", "LICENSE")
REQUIRED_METADATA = (
    "name",
    "description",
    "version",
    "qgisMinimumVersion",
    "author",
    "email",
    "about",
    "tracker",
    "repository",
    "homepage",
)
FORBIDDEN_NAMES = {"__MACOSX", ".git", "__pycache__"}


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo / "plugins"), *args],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    if done.returncode != 0:
        sys.exit(f"[build_plugin] git {args[0]} failed:\n{done.stderr}")
    return done.stdout


def _metadata(text: str) -> dict[str, str]:
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # pyright: ignore[reportAttributeAccessIssue]  # 大文字小文字を残す
    parser.read_string(text)
    return dict(parser["general"])


def find_problems(path: Path) -> list[str]:
    """サイトが受け付けない点を返す。無ければ空。"""
    problems: list[str] = []
    if path.stat().st_size > MAX_SIZE:
        problems.append(f"larger than {MAX_SIZE} bytes")
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        for name in names:
            parts = name.split("/")
            if parts[0] != PACKAGE or len(parts) == 1:
                problems.append(f"{name}: outside {PACKAGE}/")
            if FORBIDDEN_NAMES.intersection(parts) or ".pyc" in name or ".." in name:
                problems.append(f"{name}: not allowed in a plugin")
        missing = [f for f in REQUIRED_FILES if f"{PACKAGE}/{f}" not in names]
        problems += [f"{PACKAGE}/{f}: missing" for f in missing]
        if "metadata.txt" not in missing:
            metadata = _metadata(archive.read(f"{PACKAGE}/metadata.txt").decode("utf-8"))
            problems += [
                f"metadata.txt: no {key}" for key in REQUIRED_METADATA if not metadata.get(key)
            ]
    return problems


def build(repo: Path, out_dir: Path) -> Path:
    """`repo` の HEAD から zip を作り、その場所を返す。作れない・出せないときは止まる。"""
    changed = _git(repo, "status", "--porcelain", "--", PACKAGE)
    if changed:
        sys.exit(f"[build_plugin] commit these first (the zip is made from HEAD):\n{changed}")
    version = _metadata(_git(repo, "show", f"HEAD:plugins/{PACKAGE}/metadata.txt"))["version"]
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir.resolve() / f"{PACKAGE}-{version}.zip"
    # plugins/ で動かすと、zip の中が `qgis_puppeteer/…` になる。改行は、どの OS で
    # 作っても LF のままにする
    _git(
        repo,
        *("-c", "core.autocrlf=false", "-c", "core.eol=lf"),
        *("archive", "--format=zip", "-o", str(path), "HEAD", PACKAGE),
    )
    problems = find_problems(path)
    if problems:
        path.unlink()  # 上げられない zip を残さない
        sys.exit("[build_plugin] plugins.qgis.org would reject this:\n" + "\n".join(problems))
    return path


def main() -> int:
    path = build(REPO, REPO / "dist")
    commit = _git(REPO, "rev-parse", "--short", "HEAD").strip()
    print(f"[build_plugin] {path} ({path.stat().st_size / 1000:.0f} KB, commit {commit})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
