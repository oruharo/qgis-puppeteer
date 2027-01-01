"""`plugins/qgis_puppeteer/` にライブラリ本体の写しを置く。

QGIS プラグインのフォルダ名は `qgis_puppeteer` で、QGIS はそれを
`import qgis_puppeteer` する。つまりプラグインフォルダは `qgis_puppeteer`
パッケージそのものでなければならない。リポジトリ上では

- 正: `packages/qgis-puppeteer/src/qgis_puppeteer/`（ライブラリ、Apache-2.0）
- 正: `plugins/qgis_puppeteer/` のうちプラグイン固有のもの（`OWNED`、GPL）
- 写し: `plugins/qgis_puppeteer/` の残り全部（このスクリプトが作る）

`for_python/` は、QGIS の外の Python（pytest や利用者のスクリプト）に見せるフォルダ
（ADR-0008 D7）。入口の 2 つのファイルはプラグイン側が正で、

- `for_python/pytest_qgis_puppeteer/` は `packages/pytest-qgis-puppeteer` の写し
- `for_python/pytest_qgis_puppeteer-<版>.dist-info/` は、pytest がプラグインとして
  見つけるための名札で、このスクリプトが作る

とし、`plugins/qgis_puppeteer/` をそのまま QGIS のプラグインディレクトリへ
コピーできる完成形として commit しておく。写しを手で編集しないこと。

usage (repo root):

    python scripts/sync_plugin.py           # 写しを更新
    python scripts/sync_plugin.py --check   # ずれていたら exit 1（CI 用）
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "packages" / "qgis-puppeteer" / "src" / "qgis_puppeteer"
DST = REPO / "plugins" / "qgis_puppeteer"
# プラグイン側が正のもの（写しの対象外。トップレベルの名前）
OWNED = frozenset({"qgis_plugin", "for_python", "metadata.txt", "icon.png", "LICENSE", "README.md"})
PYTEST_NAME = "pytest_qgis_puppeteer"
PYTEST_SRC = REPO / "packages" / "pytest-qgis-puppeteer" / "src" / PYTEST_NAME
FOR_PYTHON = DST / "for_python"
FOR_PYTHON_OWNED = frozenset({"qgis_puppeteer.py", "qgis_puppeteer_setup.py"})
IGNORED_DIRS = frozenset({"__pycache__"})


def _files(root: Path, *, skip: frozenset[str] = frozenset()) -> dict[str, bytes]:
    """``root`` の中のファイル。``skip`` はトップレベルの名前。"""
    found: dict[str, bytes] = {}
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if not path.is_file() or IGNORED_DIRS & set(rel.parts) or rel.parts[0] in skip:
            continue
        found[rel.as_posix()] = path.read_bytes()
    return found


def _normalized(content: bytes) -> bytes:
    # 改行は checkout の設定（autocrlf）で変わるので、中身の比較からは外す
    return content.replace(b"\r\n", b"\n")


def _for_python() -> dict[str, bytes]:
    """`for_python/` のうち、このスクリプトが作るもの。"""
    found = {f"{PYTEST_NAME}/{rel}": content for rel, content in _files(PYTEST_SRC).items()}
    version = re.search(r'__version__ = "(.+)"', (SRC / "_version.py").read_text(encoding="utf-8"))
    if version is None:
        raise SystemExit("[sync_plugin] no __version__ in _version.py")
    info = f"{PYTEST_NAME}-{version[1]}.dist-info"
    found[f"{info}/METADATA"] = (
        f"Metadata-Version: 2.1\nName: {PYTEST_NAME.replace('_', '-')}\nVersion: {version[1]}\n"
    ).encode()
    found[f"{info}/entry_points.txt"] = (
        f"[pytest11]\nqgis_puppeteer = {PYTEST_NAME}.plugin\n".encode()
    )
    return found


def main(argv: list[str]) -> int:
    check = "--check" in argv
    clash = OWNED & {p.name for p in SRC.iterdir()}
    if clash:
        print(f"[sync_plugin] library must not contain plugin-owned names: {sorted(clash)}")
        return 1

    src = _files(SRC)
    src |= {f"{FOR_PYTHON.name}/{rel}": content for rel, content in _for_python().items()}
    dst = _files(DST, skip=OWNED)
    for rel, content in _files(FOR_PYTHON, skip=FOR_PYTHON_OWNED).items():
        dst[f"{FOR_PYTHON.name}/{rel}"] = content
    stale = sorted(set(dst) - set(src))
    changed = sorted(
        rel
        for rel, content in src.items()
        if rel not in dst or _normalized(dst[rel]) != _normalized(content)
    )

    if check:
        for rel in changed:
            print(f"[sync_plugin] out of date: plugins/qgis_puppeteer/{rel}")
        for rel in stale:
            print(f"[sync_plugin] stale:       plugins/qgis_puppeteer/{rel}")
        if changed or stale:
            print("[sync_plugin] run `python scripts/sync_plugin.py` and commit the result")
            return 1
        print(f"[sync_plugin] ok ({len(src)} files)")
        return 0

    for rel in changed:
        target = DST / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(src[rel])
        print(f"[sync_plugin] copied  {rel}")
    for rel in stale:
        (DST / rel).unlink()
        print(f"[sync_plugin] removed {rel}")
    if not changed and not stale:
        print(f"[sync_plugin] already up to date ({len(src)} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
