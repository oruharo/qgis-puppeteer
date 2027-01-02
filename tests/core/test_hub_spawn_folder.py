"""Hub を、開いたプロジェクトのフォルダで動かさない。

QGIS の今のフォルダは、受け取ったプロジェクトのフォルダのことがある。QGIS に付いてくる
bat は ``python %*`` と名前だけで Python を起こすので、そのフォルダを継がせると、中に
置かれた ``python.bat`` が動く。
"""

# pyright: reportArgumentType=false
# Popen の代わりに、使うメソッドだけのフェイクを渡すため

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest
from qgis_puppeteer import launcher
from qgis_puppeteer.hub_file import HubFileInfo
from qgis_puppeteer.hub_spawn import HubStartupError, default_hub_command, try_spawn_hub
from qgis_puppeteer.qgis_plugin import plugin_helpers as ph

NO_CWD = "NoDefaultCurrentDirectoryInExePath"


class _Exited:
    pid = 99999

    def poll(self) -> int:
        return 3

    def kill(self) -> None:
        pass


def _nobody(_path: Any, *, timeout: float) -> HubFileInfo | None:
    del timeout
    return None


def _spawn(hub_file: Path | str, **kwargs: Any) -> tuple[list[str], dict[str, Any]]:
    """起こそうとしたコマンドと、Popen に渡したもの。"""
    seen: list[tuple[list[str], dict[str, Any]]] = []

    def popen(cmd: list[str], **popen_kwargs: Any) -> _Exited:
        seen.append((cmd, popen_kwargs))
        return _Exited()

    with pytest.raises(HubStartupError):
        try_spawn_hub(hub_file=hub_file, popen=popen, find_hub=_nobody, **kwargs)
    return seen[0]


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """今のフォルダになっている、受け取ったプロジェクトのフォルダ。"""
    folder = tmp_path / "project"
    folder.mkdir()
    monkeypatch.chdir(folder)
    return folder


class TestTheHubRunsInItsOwnFolder:
    @pytest.mark.parametrize("env", [None, {"PATH": "x"}])
    def test_folder_and_environment(
        self, tmp_path: Path, project: Path, env: dict[str, str] | None
    ) -> None:
        hub_file = tmp_path / "state" / "hub.json"
        _, kwargs = _spawn(hub_file, command=["python"], env=env)
        assert kwargs["cwd"] == str(hub_file.parent)
        assert kwargs["env"][NO_CWD] == "1"

    def test_the_given_environment_is_passed_on_and_not_changed(self, tmp_path: Path) -> None:
        env = {"FOO": "bar"}
        _, kwargs = _spawn(tmp_path / "hub.json", command=["python"], env=env)
        assert kwargs["env"] == {"FOO": "bar", NO_CWD: "1"}
        assert env == {"FOO": "bar"}

    def test_a_relative_hub_file_still_means_the_same_file(self, project: Path) -> None:
        cmd, kwargs = _spawn("state/hub.json")
        hub_file = Path.cwd() / "state" / "hub.json"
        assert cmd == default_hub_command(hub_file=hub_file)
        assert kwargs["cwd"] == str(hub_file.parent)

    def test_the_default_command_finds_the_package_from_another_folder(
        self, tmp_path: Path, project: Path
    ) -> None:
        _, kwargs = _spawn(tmp_path / "hub.json", env={"PYTHONPATH": "lib"})
        package_parent = Path(ph._QGIS_PUPPETEER_ROOT).parent
        first, second = kwargs["env"]["PYTHONPATH"].split(os.pathsep)
        assert Path(first) == package_parent
        assert Path(second) == Path.cwd() / "lib"


def test_a_qgis_started_by_the_launcher_does_not_close_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """pytest が起こした QGIS の中などから使っても、「登録できなければ閉じる」印を継がない。"""
    envs: list[dict[str, str]] = []

    class _Done:
        returncode = 0

    def run(_cmd: list[str], *, env: dict[str, str], check: bool) -> _Done:
        del check
        envs.append(env)
        return _Done()

    monkeypatch.setattr(launcher.subprocess, "run", run)
    monkeypatch.setenv(launcher.ENV_CLOSE_IF_UNREGISTERED, "1")
    assert launcher.main(["--", "./qgis"]) == 0
    assert envs[0][launcher.ENV_LAUNCH_HANDLE]
    assert not ph.should_close_after_register_failure(None, envs[0])


class TestWhatThePluginPasses:
    def test_relative_paths_become_absolute(self, project: Path) -> None:
        cmd = ph._build_hub_spawn_command(Path("py.exe"), Path("hub.json"))
        assert cmd[0] == os.path.abspath("py.exe")
        assert cmd[3] == os.path.abspath("hub.json")

    def test_relative_sys_path_entries_are_left_out(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "path", ["", ".", "lib", str(project / "abs")])
        env = ph._build_hub_spawn_env()
        assert env[ph.ENV_HUB_EXTRA_SYSPATH] == str(project / "abs")


@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe looks in the current folder first")
class TestPlantedPythonOnWindows:
    def test_a_python_bat_in_the_project_folder_does_not_run(
        self, tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(NO_CWD, raising=False)
        planted, real = tmp_path / "planted.txt", tmp_path / "real.txt"
        (project / "python.bat").write_text(f'@echo off\necho x> "{planted}"\n')
        # QGIS に付いてくる bat と同じ形
        bat = tmp_path / "python-qgis.bat"
        bat.write_text(f"@echo off\npath {Path(sys.executable).parent};%PATH%\npython %*\n")
        script = tmp_path / "child.py"
        script.write_text("import sys, os\nopen(sys.argv[1], 'w').write(os.getcwd())\n")
        state = tmp_path / "state"
        with pytest.raises(HubStartupError):
            try_spawn_hub(
                hub_file=state / "hub.json",
                command=[str(bat), str(script), str(real)],
                find_hub=_nobody,
                startup_deadline=30,
            )
        assert not planted.exists()
        assert os.path.samefile(real.read_text(), state)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows looks in the current folder first")
class TestLauncherCommand:
    """``python -m qgis_puppeteer.launcher -- qgis-ltr`` も、名前だけなら PATH から探す。"""

    @pytest.fixture
    def ran(self, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
        commands: list[list[str]] = []

        class _Done:
            returncode = 0

        def run(cmd: list[str], **_kwargs: Any) -> _Done:
            commands.append(cmd)
            return _Done()

        monkeypatch.setattr(launcher.subprocess, "run", run)
        return commands

    def test_skips_the_current_folder(
        self,
        tmp_path: Path,
        project: Path,
        monkeypatch: pytest.MonkeyPatch,
        ran: list[list[str]],
    ) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for folder in (project, bin_dir):
            (folder / "qgis-ltr.bat").write_text("@echo off\n")
        monkeypatch.setenv("PATH", os.pathsep.join([".", "", str(bin_dir)]))
        assert launcher.main(["--", "qgis-ltr", "--nologo"]) == 0
        assert launcher.main(["--", "qgis-ltr.bat"]) == 0
        assert [os.path.dirname(cmd[0]) for cmd in ran] == [str(bin_dir)] * 2
        assert ran[0][1:] == ["--nologo"]

    def test_only_in_the_current_folder_is_an_error(
        self,
        project: Path,
        monkeypatch: pytest.MonkeyPatch,
        ran: list[list[str]],
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        (project / "qgis-ltr.bat").write_text("@echo off\n")
        monkeypatch.setenv("PATH", "")
        assert launcher.main(["--", "qgis-ltr.bat"]) == 2
        assert "full path" in capsys.readouterr().err
        assert ran == []

    def test_a_path_is_used_as_written(self, ran: list[list[str]]) -> None:
        assert launcher.main(["--", ".\\qgis-ltr.bat"]) == 0
        assert ran == [[".\\qgis-ltr.bat"]]
