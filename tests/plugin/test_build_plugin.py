"""`scripts/build_plugin.py` が、コミットした中身だけで、上げられる zip を作ること。"""

from __future__ import annotations

import importlib.util
import subprocess
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

from tests.plugin.conftest import PLUGIN_DIR

SCRIPT = PLUGIN_DIR.parents[1] / "scripts" / "build_plugin.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("build_plugin", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_plugin = _load_script()


def _git(repo: Path, *args: str) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    subprocess.run(["git", "-C", str(repo), *identity, *args], check=True, capture_output=True)


def _commit_all(repo: Path) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "x")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """小さなプラグインが 1 つ入った git リポジトリ。metadata.txt は本物。"""
    repo = tmp_path / "repo"
    plugin = repo / "plugins" / "qgis_puppeteer"
    plugin.mkdir(parents=True)
    (plugin / "__init__.py").write_bytes(b"a = 1\nb = 2\n")
    (plugin / "LICENSE").write_bytes(b"license\n")
    (plugin / "metadata.txt").write_bytes((PLUGIN_DIR / "metadata.txt").read_bytes())
    (repo / ".gitignore").write_bytes(b"__pycache__/\n")
    (repo / "README.md").write_bytes(b"not in the zip\n")
    _git(tmp_path, "init", "-q", str(repo))
    # Windows の git の既定。zip の改行は、これに左右されない
    _git(repo, "config", "core.autocrlf", "true")
    _commit_all(repo)
    return repo


def test_zip_holds_the_committed_plugin_folder(repo: Path, tmp_path: Path) -> None:
    cache = repo / "plugins" / "qgis_puppeteer" / "__pycache__"
    cache.mkdir()
    (cache / "x.cpython-312.pyc").write_bytes(b"x")

    path = build_plugin.build(repo, tmp_path / "dist")

    version = build_plugin._metadata((PLUGIN_DIR / "metadata.txt").read_text("utf-8"))["version"]
    assert path == tmp_path / "dist" / f"qgis_puppeteer-{version}.zip"
    with zipfile.ZipFile(path) as archive:
        assert {n for n in archive.namelist() if not n.endswith("/")} == {
            "qgis_puppeteer/__init__.py",
            "qgis_puppeteer/LICENSE",
            "qgis_puppeteer/metadata.txt",
        }
        assert archive.read("qgis_puppeteer/__init__.py") == b"a = 1\nb = 2\n"


@pytest.mark.parametrize("name", ["__init__.py", "new.py"])
def test_uncommitted_change_stops_the_build(repo: Path, tmp_path: Path, name: str) -> None:
    (repo / "plugins" / "qgis_puppeteer" / name).write_bytes(b"c = 3\n")
    with pytest.raises(SystemExit, match=name):
        build_plugin.build(repo, tmp_path / "dist")
    assert not (tmp_path / "dist").exists()


def test_zip_that_the_site_rejects_is_not_kept(repo: Path, tmp_path: Path) -> None:
    (repo / "plugins" / "qgis_puppeteer" / "LICENSE").unlink()
    _commit_all(repo)
    with pytest.raises(SystemExit, match="LICENSE: missing"):
        build_plugin.build(repo, tmp_path / "dist")
    assert list((tmp_path / "dist").iterdir()) == []


def test_find_problems_names_each_problem(tmp_path: Path) -> None:
    path = tmp_path / "bad.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("README.md", "")
        archive.writestr("qgis_puppeteer/__init__.py", "")
        archive.writestr("qgis_puppeteer/LICENSE", "")
        archive.writestr("qgis_puppeteer/__pycache__/a.cpython-312.pyc", "")
        archive.writestr("qgis_puppeteer/metadata.txt", "[general]\nname=x\nversion=\n")
    problems = build_plugin.find_problems(path)
    assert "README.md: outside qgis_puppeteer/" in problems
    assert "qgis_puppeteer/__pycache__/a.cpython-312.pyc: not allowed in a plugin" in problems
    assert "metadata.txt: no version" in problems
    assert "metadata.txt: no name" not in problems
