"""`for_python/`: プラグインだけで、QGIS の外の Python から pytest とスクリプトが使えること。

qgis-puppeteer 系を何も入れていない環境を作って確かめる。pytest は、この環境に
入っているものを `.pth` で見せる（ダウンロードしない）。
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

import pytest
from conftest import PLUGIN_DIR
from qgis_puppeteer._version import __version__

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

REPO = PLUGIN_DIR.parent.parent
# pytest が要るもの（import 名でなく配布物の名前）
PYTEST_PARTS = (
    "pytest",
    "pluggy",
    "iniconfig",
    "packaging",
    "pygments",
    "colorama",
    # Python 3.10
    "tomli",
    "exceptiongroup",
    "typing_extensions",
)


class Environment:
    """何も入っていない Python 環境と、空白と ASCII でない字の入ったフォルダのプラグイン。

    日本語とハングルを混ぜ、どの Windows の文字コードでも全部は書けない名前にする。
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self.plugin = root / "プロファイル 한글 1" / "qgis_puppeteer"
        shutil.copytree(PLUGIN_DIR, self.plugin, ignore=shutil.ignore_patterns("__pycache__"))
        windows = sys.platform == "win32"
        # `python -m venv` と同じ。Linux の Python 3.10 には、写すと起動しないものがある
        venv.create(root / "venv", with_pip=False, symlinks=not windows)
        self.python = root / "venv" / ("Scripts/python.exe" if windows else "bin/python")
        self.site = Path(self.run("-c", "import sysconfig; print(sysconfig.get_path('purelib'))"))
        for name in PYTEST_PARTS:
            try:
                files = importlib.metadata.files(name) or []
            except importlib.metadata.PackageNotFoundError:
                continue
            for top in {f.parts[0] for f in files} - {"..", "__pycache__"}:
                source = Path(str(importlib.metadata.distribution(name).locate_file(top)))
                copy = shutil.copytree if source.is_dir() else shutil.copyfile
                copy(source, self.site / top)

    def call(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "PYTEST", "QPU"))}
        return subprocess.run(
            [str(self.python), *args],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env={**env, "PYTHONIOENCODING": "utf-8"},
            cwd=cwd or self.root,
            timeout=60,
        )

    def run(self, *args: str, cwd: Path | None = None) -> str:
        r = self.call(*args, cwd=cwd)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.strip()

    def setup(self, *args: str) -> subprocess.CompletedProcess[str]:
        return self.call("-I", str(self.plugin / "for_python" / "qgis_puppeteer_setup.py"), *args)


@pytest.fixture(scope="module")
def shared(tmp_path_factory: pytest.TempPathFactory) -> Environment:
    return Environment(tmp_path_factory.mktemp("for_python"))


@pytest.fixture
def environment(shared: Environment) -> Environment:
    (shared.site / "qgis_puppeteer.pth").unlink(missing_ok=True)
    return shared


def test_scripts_and_pytest_use_the_plugins_parts(environment: Environment) -> None:
    assert environment.call("-c", "import qgis_puppeteer").returncode != 0
    done = environment.setup()
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("Connected ")
    assert "pip install" not in done.stdout  # pytest はある

    code = (
        "import json, qgis_puppeteer, pytest_qgis_puppeteer as p, qgis_puppeteer.client as c;"
        "from qgis_puppeteer import AutomationClient;"
        "assert AutomationClient is c.AutomationClient;"
        "print(json.dumps([qgis_puppeteer.__file__, p.__file__]))"
    )
    for mode in (["-X", "utf8=0"], ["-X", "utf8=1"]):  # .pth の文字コードによらない
        files = json.loads(environment.run(*mode, "-c", code))
        assert [Path(f).parent for f in files] == [
            environment.plugin,
            environment.plugin / "for_python" / "pytest_qgis_puppeteer",
        ]
    # 隣のプラグインは見えない
    (environment.plugin.parent / "neighbour_plugin.py").write_text("", encoding="utf-8")
    assert environment.call("-c", "import qgis_puppeteer, neighbour_plugin").returncode != 0

    tests = environment.root / "tests"
    tests.mkdir()
    (tests / "pytest.ini").write_text("[pytest]\nqgis_startup_timeout = 5\n", encoding="utf-8")
    (tests / "test_a.py").write_text("def test_a(qgis): pass\n", encoding="utf-8")
    fixtures = environment.run("-m", "pytest", "--fixtures", "-q", cwd=tests)
    assert "\nqgis " in fixtures and "\nqgis_process " in fixtures
    version = environment.run(
        "-c", "import importlib.metadata as m; print(m.version('pytest-qgis-puppeteer'))"
    )
    assert version == __version__


def test_running_it_again_and_removing(environment: Environment) -> None:
    for _ in range(2):
        done = environment.setup()
        assert done.returncode == 0, done.stderr
    assert environment.setup("--remove").stdout.startswith("Disconnected ")
    assert environment.call("-c", "import qgis_puppeteer").returncode != 0
    assert environment.setup("--remove").stdout.startswith("Not connected")


def test_refuses_when_pip_has_its_own_copy(environment: Environment) -> None:
    info = environment.site / "qgis_puppeteer-0.0.1.dist-info"
    info.mkdir()
    try:
        (info / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: qgis-puppeteer\nVersion: 0.0.1\n", encoding="utf-8"
        )
        done = environment.setup()
    finally:
        shutil.rmtree(info)
    assert done.returncode != 0
    assert "pip uninstall qgis-puppeteer" in done.stderr
    assert not (environment.site / "qgis_puppeteer.pth").exists()


def test_the_name_tag_matches_the_package() -> None:
    """同期スクリプトの作る名札が、本物のパッケージと同じ入口と要件を言う。"""
    project = tomllib.loads(
        (REPO / "packages/pytest-qgis-puppeteer/pyproject.toml").read_text(encoding="utf-8")
    )["project"]
    [info] = (PLUGIN_DIR / "for_python").glob("*.dist-info")
    [tag] = importlib.metadata.distributions(path=[str(info.parent)])
    assert (tag.metadata["Name"], tag.version) == (project["name"], project["version"])
    assert {e.name: e.value for e in tag.entry_points} == project["entry-points"]["pytest11"]
