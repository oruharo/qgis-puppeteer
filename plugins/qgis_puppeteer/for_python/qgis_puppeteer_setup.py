"""Let a Python environment outside QGIS use the parts in this plugin.

Run it once with the Python that runs your tests or scripts:

    python -I <plugin folder>/for_python/qgis_puppeteer_setup.py            # connect
    python -I <plugin folder>/for_python/qgis_puppeteer_setup.py --remove   # disconnect

It writes one file, `qgis_puppeteer.pth`, which makes that environment read this
folder. Nothing is copied or downloaded, so updating the QGIS plugin updates the
pytest side too. pytest then finds the `qgis` fixture by itself.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import io
import sys
import sysconfig
from pathlib import Path

HERE = Path(__file__).resolve().parent
PTH_NAME = "qgis_puppeteer.pth"
MINIMUM_PYTEST = (8, 4)


def pth_line(folder: Path) -> str:
    """`.pth` に書く 1 行。

    `.pth` を読むときの文字コードは Python の版と設定で変わる。ASCII でないパスは、
    どれでも同じに読める import の行にする。
    """
    text = str(folder)
    return text if text.isascii() else f"import sys; sys.path.append({text!a})"


def installed_copies() -> list[str]:
    """この環境に pip などで入っている、別の qgis-puppeteer の配布物。"""
    found = []
    for name in ("qgis-puppeteer", "pytest-qgis-puppeteer"):
        for dist in importlib.metadata.distributions(name=name):
            # このプラグインや、前につないだ別のプラグインのものは数えない
            if Path(str(dist.locate_file(""))).name != HERE.name and name not in found:
                found.append(name)
    return found


def connect(site_packages: Path) -> str:
    """つなぐ。利用者に見せる文を返す。

    Raises:
        SystemExit: つなぐと困る環境だった、または書けなかった
    """
    if importlib.util.find_spec("qgis") is not None and sys.prefix == sys.base_prefix:
        raise SystemExit(
            "This is the Python that QGIS uses. Run this with the Python of your own "
            "environment (for example a venv); QGIS itself needs no setup."
        )
    copies = installed_copies()
    if copies:
        raise SystemExit(
            f"{' and '.join(copies)} is already installed here and would be used instead of "
            f"the plugin's. Uninstall it first: python -m pip uninstall {' '.join(copies)}"
        )
    target = site_packages / PTH_NAME
    try:
        target.write_text(pth_line(HERE) + "\n", encoding="ascii")
    except OSError as e:
        raise SystemExit(
            f"Cannot write {target}: {e}\nUse an environment of your own (venv)."
        ) from e
    lines = [f"Connected {sys.executable}", f"to {HERE}"]
    try:
        version = importlib.metadata.version("pytest")
    except importlib.metadata.PackageNotFoundError:
        version = ""
    if tuple(int(n) for n in version.split(".")[:2] if n.isdigit()) < MINIMUM_PYTEST:
        need = ".".join(map(str, MINIMUM_PYTEST))
        lines.append(f'To write tests, also install pytest: python -m pip install "pytest>={need}"')
    return "\n".join(lines)


def disconnect(site_packages: Path) -> str:
    """つなぐのをやめる。"""
    target = site_packages / PTH_NAME
    if not target.exists():
        return f"Not connected: {sys.executable}"
    target.unlink()
    return f"Disconnected {sys.executable}"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Let this Python environment use the parts in the QGIS Puppeteer plugin."
    )
    parser.add_argument("--remove", action="store_true", help="disconnect this environment")
    args = parser.parse_args()
    # 出力先の文字コードで書けないパスがあっても、表示のために失敗しない
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")
    if sys.version_info < (3, 10):  # noqa: UP036  # 利用者が起こす Python は選べない
        raise SystemExit("Python 3.10 or later is needed.")
    site_packages = Path(sysconfig.get_path("purelib"))
    print(disconnect(site_packages) if args.remove else connect(site_packages))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
