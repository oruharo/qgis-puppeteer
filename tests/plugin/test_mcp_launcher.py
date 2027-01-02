"""`qgis_plugin/mcp_launcher.py`：Claude の設定に書く固定の起動ファイル（ADR-0008 D4・D5）。"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from qgis_puppeteer.qgis_plugin import mcp_launcher
from qgis_puppeteer.qgis_plugin.mcp_launcher import LauncherTarget

ODD_FOLDERS = ["plain", "地図 と空白", "100%PATH% & (x86) 'q'", "한국어 中文简体"]


def _install(folder: Path, version: str = "0.1.0", python: str = sys.executable) -> LauncherTarget:
    """``folder`` に、自分の引数を書き出すだけの偽の gateway を置く。"""
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "_mcp_bootstrap.py"
    script.write_text(
        "import json, sys\nprint(json.dumps([__file__, sys.argv[1:], sys.flags.isolated]))\n"
        "sys.exit(7)\n"
    )
    return LauncherTarget(python=python, script=str(script), version=version)


# Windows の端末の文字コード。日本語の既定、UTF-8、英語の既定
CONSOLES = [932, 65001, 437] if sys.platform == "win32" else [0]
# 自分だけの（見えない）端末の文字コードを変えて、残りの引数を動かす
_IN_CONSOLE = """
import ctypes, subprocess, sys
kernel32 = ctypes.windll.kernel32
assert kernel32.SetConsoleCP(int(sys.argv[1])) and kernel32.SetConsoleOutputCP(int(sys.argv[1]))
code = subprocess.run(sys.argv[2:]).returncode
print(kernel32.GetConsoleOutputCP(), file=sys.stderr)
sys.exit(code)
"""


def _run(path: Path, *args: str, console: int) -> tuple[int, list[object], str]:
    """起動ファイルを動かす。終わったあとの端末の文字コードも返す。"""
    command, flags = [str(path), *args], 0
    if sys.platform == "win32":
        command = [sys.executable, "-c", _IN_CONSOLE, str(console), "cmd", "/c", *command]
        flags = subprocess.CREATE_NO_WINDOW
    r = subprocess.run(command, capture_output=True, timeout=60, creationflags=flags)
    assert r.stdout, r.stderr
    return r.returncode, json.loads(r.stdout), r.stderr.decode().strip()


class TestRunning:
    @pytest.mark.parametrize("console", CONSOLES)
    @pytest.mark.parametrize("name", ODD_FOLDERS)
    def test_runs_the_target_wherever_it_is(self, tmp_path: Path, name: str, console: int) -> None:
        mine = _install(tmp_path / name)
        path = tmp_path / "home" / "mcp.cmd"
        assert mcp_launcher.update_launcher(path, mine)
        code, (script, args, isolated), after = _run(path, "--x", "a b", console=console)
        assert Path(str(script)) == Path(mine.script)
        assert args == ["--x", "a b"]
        assert isolated == (1 if sys.platform == "win32" else 0)
        assert code == 7  # gateway の終了コードがそのまま返る
        assert after == (str(console) if sys.platform == "win32" else "")  # 利用者の端末を変えない

    @pytest.mark.skipif(sys.platform != "win32", reason="cmd reads the path of Python")
    @pytest.mark.parametrize("console", [932, 65001, 437])
    @pytest.mark.parametrize("name", ["地図 と空白", "한국어 中文简体"])
    def test_runs_a_python_in_such_a_folder(self, tmp_path: Path, name: str, console: int) -> None:
        folder = tmp_path / name
        folder.mkdir()
        python = Path(shutil.copy(sys.executable, folder))
        shutil.copy(Path(sys.prefix) / "pyvenv.cfg", folder)
        path = tmp_path / "mcp.cmd"
        mcp_launcher.update_launcher(path, _install(tmp_path / "plugin", python=str(python)))
        code, (_, args, _), _ = _run(path, "--x", "a b", console=console)
        assert (code, args) == (7, ["--x", "a b"])

    @pytest.mark.parametrize("name", ODD_FOLDERS)
    def test_remembers_where_it_points(self, tmp_path: Path, name: str) -> None:
        mine = _install(tmp_path / name)
        path = tmp_path / "mcp.cmd"
        mcp_launcher.update_launcher(path, mine)
        assert mcp_launcher.read_target(path) == mine


class TestPosix:
    """macOS と Linux の起動ファイル。sh があれば、Windows でも動かして確かめる。"""

    @pytest.mark.parametrize("platform", ["darwin", "linux"])
    def test_does_not_isolate_python(self, platform: str) -> None:
        """macOS の QGIS の python3 は PYTHONHOME を入れて本体を起こすので、-I では動かない。"""
        target = LauncherTarget("/Applications/QGIS.app/bin/python3", "/p q/boot.py", "1.0")
        text = mcp_launcher.render_launcher(target, platform).decode()
        assert text.startswith("#!/bin/sh\n")
        assert text.endswith("exec /Applications/QGIS.app/bin/python3 -s '/p q/boot.py' \"$@\"\n")
        assert "unset PYTHONHOME PYTHONPATH " in text

    def test_windows_still_isolates_python(self) -> None:
        target = LauncherTarget("C:\\python.exe", "C:\\boot.py", "1.0")
        assert b'" -I "' in mcp_launcher.render_launcher(target, "win32")

    @pytest.mark.skipif(shutil.which("sh") is None, reason="needs sh")
    def test_a_python_that_sets_its_own_home_works(self, tmp_path: Path) -> None:
        """利用者の PYTHON* は消え、包みの入れた PYTHONHOME は届き、フォルダの中は隠さない。"""
        plugin = _fake_plugin(tmp_path / "plugin")
        planted = tmp_path / "planted"
        planted.mkdir()
        (planted / "json.py").write_text("raise RuntimeError('planted')")
        python = tmp_path / "python3"
        home = Path(sys.base_prefix).as_posix()
        text = (
            f"#!/bin/sh\nexport PYTHONHOME={shlex.quote(home)}\n"
            f'exec {shlex.quote(Path(sys.executable).as_posix())} "$@"\n'
        )
        python.write_bytes(text.encode())
        python.chmod(0o700)
        target = LauncherTarget(python.as_posix(), (plugin / "_mcp_bootstrap.py").as_posix(), "1")
        launcher = tmp_path / "mcp"
        launcher.write_bytes(mcp_launcher.render_launcher(target, "linux"))
        env = {**os.environ, "PYTHONHOME": str(planted), "PYTHONPATH": str(planted)}
        r = subprocess.run(
            [str(shutil.which("sh")), launcher.as_posix(), "--x", "a b"],
            env=env,
            capture_output=True,
            timeout=60,
        )
        assert r.returncode == 7, r.stderr
        seen = json.loads(r.stdout)
        assert seen["args"] == ["--x", "a b"]
        assert Path(seen["home"]) == Path(home)
        assert str(planted) not in seen["path"]


def _fake_plugin(folder: Path) -> Path:
    """本物の bootstrap と、見えたものを書き出す偽の gateway を置く。

    標準ライブラリと同じ名前のモジュールも置く。これが読まれたら落ちる。
    """
    real = Path(mcp_launcher.__file__).resolve().parent.parent / "_mcp_bootstrap.py"
    (folder / "gateways").mkdir(parents=True)
    shutil.copy(real, folder)
    (folder / "__init__.py").write_text("")
    (folder / "gateways" / "__init__.py").write_text("")
    for name in ("json", "importlib", "asyncio"):
        (folder / f"{name}.py").write_text(f"raise RuntimeError('{name} of the plugin folder')")
    (folder / "gateways" / "mcp.py").write_text(
        "import asyncio, json, os, sys\n"
        "def main():\n"
        "    home = os.environ.get('PYTHONHOME')\n"
        "    seen = {'args': sys.argv[1:], 'path': sys.path, 'home': home}\n"
        "    print(json.dumps(seen))\n"
        "    return 7\n"
    )
    return folder


@pytest.mark.parametrize("flag", ["-I", "-s"])
def test_the_bootstrap_hides_its_own_folder(tmp_path: Path, flag: str) -> None:
    """-I を付けられない Python でも、プラグインのフォルダは標準ライブラリを隠さない。"""
    plugin = _fake_plugin(tmp_path / "plugin")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    r = subprocess.run(
        [sys.executable, flag, str(plugin / "_mcp_bootstrap.py")],
        env=env,
        capture_output=True,
        timeout=60,
    )
    assert r.returncode == 7, r.stderr
    assert str(plugin) not in json.loads(r.stdout)["path"]


class TestUpdating:
    """QGIS の版やプロファイルが複数あるとき、どれを指すか。"""

    def _points_at(self, path: Path) -> LauncherTarget | None:
        return mcp_launcher.read_target(path)

    def test_writes_once_and_then_leaves_it(self, tmp_path: Path) -> None:
        path, mine = tmp_path / "mcp.cmd", _install(tmp_path / "a")
        assert mcp_launcher.update_launcher(path, mine)
        assert not mcp_launcher.update_launcher(path, mine)
        assert [p.name for p in tmp_path.iterdir() if p.is_file()] == ["mcp.cmd"]

    def test_the_first_of_two_equal_versions_stays(self, tmp_path: Path) -> None:
        path = tmp_path / "mcp.cmd"
        first, second = _install(tmp_path / "a"), _install(tmp_path / "b")
        mcp_launcher.update_launcher(path, first)
        assert not mcp_launcher.update_launcher(path, second)
        assert self._points_at(path) == first

    def test_a_newer_version_takes_over_and_an_older_one_does_not(self, tmp_path: Path) -> None:
        path = tmp_path / "mcp.cmd"
        old = _install(tmp_path / "a", "0.9.0")
        new = _install(tmp_path / "b", "0.10.0")
        mcp_launcher.update_launcher(path, old)
        assert mcp_launcher.update_launcher(path, new)
        assert not mcp_launcher.update_launcher(path, old)
        assert self._points_at(path) == new

    @pytest.mark.parametrize("gone", ["script", "python"])
    def test_a_dead_target_is_replaced_even_by_an_older_version(
        self, tmp_path: Path, gone: str
    ) -> None:
        path = tmp_path / "mcp.cmd"
        python = tmp_path / "python"
        python.write_text("")
        new = _install(tmp_path / "a", "2.0.0", python=str(python))
        old = _install(tmp_path / "b", "1.0.0")
        mcp_launcher.update_launcher(path, new)
        Path(getattr(new, gone)).unlink()
        assert mcp_launcher.update_launcher(path, old)
        assert self._points_at(path) == old

    def test_its_own_plugin_may_go_back_to_an_older_version(self, tmp_path: Path) -> None:
        path = tmp_path / "mcp.cmd"
        mcp_launcher.update_launcher(path, _install(tmp_path / "a", "2.0.0"))
        older = _install(tmp_path / "a", "1.0.0")
        assert mcp_launcher.update_launcher(path, older)
        assert self._points_at(path) == older

    @pytest.mark.parametrize(
        "content",
        [b"", b"@echo hello\r\n", b"@rem qgis-puppeteer-launcher: {broken\r\n", b"\xff\xfe\x00"],
    )
    def test_a_file_it_cannot_read_is_rewritten(self, tmp_path: Path, content: bytes) -> None:
        path, mine = tmp_path / "mcp.cmd", _install(tmp_path / "a")
        path.write_bytes(content)
        assert mcp_launcher.update_launcher(path, mine)
        assert self._points_at(path) == mine

    def test_a_damaged_body_is_repaired(self, tmp_path: Path) -> None:
        path, mine = tmp_path / "mcp.cmd", _install(tmp_path / "a")
        mcp_launcher.update_launcher(path, mine)
        path.write_bytes(path.read_bytes() + b"garbage\r\n")
        assert mcp_launcher.update_launcher(path, mine)


class TestPlace:
    def test_is_outside_the_profile_on_every_system(self) -> None:
        home = Path.home()
        place = mcp_launcher.launcher_path
        appdata = str(home / "L")
        assert place({"LOCALAPPDATA": appdata}, "win32") == home / "L/qgis_puppeteer/mcp.cmd"
        assert place({}, "win32") == home / "AppData/Local/qgis_puppeteer/mcp.cmd"
        assert place({}, "darwin") == home / "Library/Application Support/qgis_puppeteer/mcp"
        assert place({}, "linux") == home / ".local/share/qgis_puppeteer/mcp"
        assert place({"XDG_DATA_HOME": "relative"}, "linux") == place({}, "linux")
        absolute = str(home / "data")
        assert place({"XDG_DATA_HOME": absolute}, "linux") == home / "data/qgis_puppeteer/mcp"

    def test_points_at_the_bootstrap_of_this_plugin(self) -> None:
        mine = mcp_launcher.own_target()
        assert mine is not None
        assert Path(mine.script).name == "_mcp_bootstrap.py"
        assert Path(mine.script).parent == Path(mcp_launcher.__file__).resolve().parent.parent

    def test_refresh_survives_a_place_it_cannot_write(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocker = tmp_path / "file"
        blocker.write_text("x")
        monkeypatch.setattr(mcp_launcher, "launcher_path", lambda: blocker / "sub" / "mcp.cmd")
        assert mcp_launcher.refresh_launcher() is None


class TestSetupTexts:
    def test_desktop_configuration_is_json_with_the_real_path(self) -> None:
        path = Path("C:/Users/山田 太郎/mcp.cmd")
        windows = json.loads(mcp_launcher.desktop_config(path, "win32"))
        assert windows["mcpServers"]["qgis-puppeteer"] == {
            "command": "cmd",
            "args": ["/c", str(path)],
        }
        linux = json.loads(mcp_launcher.desktop_config(path, "linux"))
        assert linux["mcpServers"]["qgis-puppeteer"]["command"] == str(path)

    def test_claude_code_command_quotes_the_path(self) -> None:
        text = mcp_launcher.claude_code_command(Path("/a b/mcp"), "linux")
        quoted = "'" + str(Path("/a b/mcp")) + "'"
        assert text == f"claude mcp add --scope user qgis-puppeteer -- {quoted}"

    def test_python_setup_command_names_an_existing_script(self) -> None:
        plugin = Path(mcp_launcher.__file__).resolve().parent.parent
        text = mcp_launcher.python_setup_command(plugin, "win32")
        assert text.startswith('python -I "') and text.endswith('"')
        assert Path(text.split('"')[1]).is_file()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_only_the_user_may_change_it(tmp_path: Path) -> None:
    path = tmp_path / "mcp"
    mcp_launcher.update_launcher(path, _install(tmp_path / "a"))
    assert path.stat().st_mode & 0o777 == 0o700
