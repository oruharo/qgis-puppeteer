"""設定・引数・marker の書き間違いは、テストを回す前に断る。相対パスは見つけて起こす。

黙って既定や「切」にすると、判定が効いていないのに緑になる。QGIS も Hub も使わない
（起こすところは、すぐ終わる・眠るだけの Python で確かめる）。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pytest_qgis_puppeteer import spawn
from pytest_qgis_puppeteer._plugin import fixtures_hub, settings, state
from pytest_qgis_puppeteer._settings import (
    environment_table,
    locate_program,
    parse_bool,
    parse_seconds,
    split_command_line,
)

from .test_lost_qgis import run  # noqa: F401 - fixture

pytest_plugins = ["pytester"]

windows_only = pytest.mark.skipif(sys.platform != "win32", reason=".bat は Windows だけ")


@pytest.fixture(autouse=True)
def _no_settings_from_outside(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith("QPUPPETEER_"):
            monkeypatch.delenv(name)


def _assert_refused(result: Any, *words: str) -> None:
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    shown = result.stdout.str() + result.stderr.str()
    assert "INTERNALERROR" not in shown
    for word in words:
        assert word in shown


class TestIniAndEnvironment:
    @pytest.mark.parametrize(
        "line",
        [
            "qgis_fail_on_uncaught_exception = ture",
            "qgis_diag_capture_screenshots = 2",
            "qgis_auto_fresh_after_failure = sesion",
            "qgis_startup_timeout = soon",
            "qgis_startup_timeout = 0",
            "qgis_startup_timeout = -5",
            "qgis_startup_timeout = nan",
            "qgis_args = --profile 'unclosed",
            "qgis_command = 'unclosed",
            "qgis_fail_on_message_level = sever",
            "qgis_leftover_fail = dialog",
        ],
    )
    def test_a_misspelled_value_stops_the_run(self, pytester: pytest.Pytester, line: str) -> None:
        pytester.makeini(f"[pytest]\n{line}\n")
        pytester.makepyfile("def test_x(): pass")
        _assert_refused(pytester.runpytest("-p", "no:cacheprovider"), line.split(" = ")[0])

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("QPUPPETEER_E2E_USE_RUNNING_QGIS", "ture"),
            ("QPUPPETEER_QGIS_ARGS", "--profile 'unclosed"),
            ("QPUPPETEER_QGIS_COMMAND", "'unclosed"),
        ],
    )
    def test_environment_variables_too(
        self,
        pytester: pytest.Pytester,
        monkeypatch: pytest.MonkeyPatch,
        name: str,
        value: str,
    ) -> None:
        monkeypatch.setenv(name, value)
        pytester.makepyfile("def test_x(): pass")
        _assert_refused(pytester.runpytest("-p", "no:cacheprovider"), name)

    @pytest.mark.parametrize("value", ["TRUE", " yes ", "On", "1"])
    def test_on(self, value: str) -> None:
        assert parse_bool("x", value, default=False) is True

    @pytest.mark.parametrize("value", ["FALSE", "no", " Off", "0"])
    def test_off(self, value: str) -> None:
        assert parse_bool("x", value, default=True) is False

    @pytest.mark.parametrize("value", [True, "inf", [], "1,5"])
    def test_not_a_number_of_seconds(self, value: Any) -> None:
        with pytest.raises(ValueError, match="greater than 0"):
            parse_seconds("x", value, default=1.0)

    @pytest.mark.parametrize("value", [None, "", "  "])
    def test_empty_means_the_default(self, value: Any) -> None:
        assert parse_seconds("x", value, default=7.0) == 7.0


class TestMarkers:
    @pytest.mark.parametrize(
        ("mark", "word"),
        [
            ("fresh_qgis(arg=['--x'])", "arg"),
            ("fresh_qgis(['--x'])", "keyword arguments only"),
            ("fresh_qgis(args='--profile x')", "list of strings"),
            ("fresh_qgis(args=[None])", "None"),
            ("fresh_qgis(env=['A=1'])", "env"),
            ("fresh_qgis(env={'A': 1})", "'A' is int"),
            ("fresh_qgis(register_timeout_s='soon')", "register_timeout_s"),
            ("fresh_qgis(register_timeout_s=0)", "register_timeout_s"),
            ("fresh_qgis(timeout=5)", "timeout"),
            ("qgis_restart_before(True)", "takes no arguments"),
            ("qgis_allow_message('a', 'b')", "one pattern"),
            ("qgis_allow_message('a', pattern='b')", "one pattern"),
            ("qgis_allow_message(tags='x')", "tags"),
            ("qgis_allow_message(source='logs')", "source must be one of"),
            ("qgis_allow_message('(')", "bad regex"),
            ("qgis_allow_message(tag=3)", "tag must be a string"),
            ("qgis_allow_message()", "needs a pattern"),
        ],
    )
    def test_a_misspelled_argument_stops_the_run(
        self, pytester: pytest.Pytester, mark: str, word: str
    ) -> None:
        pytester.makepyfile(f"import pytest\n@pytest.mark.{mark}\ndef test_x(): pass")
        _assert_refused(pytester.runpytest("-p", "no:cacheprovider"), "test_x", word)

    def test_an_environment_mark_without_a_name(self, pytester: pytest.Pytester) -> None:
        (pytester.path / "qgis_environments.toml").write_text(
            '[default_environment]\ndefault_name = "a"\n[[environments]]\nname = "a"\n'
        )
        pytester.makepyfile("import pytest\n@pytest.mark.qgis_env()\ndef test_x(): pass")
        _assert_refused(pytester.runpytest("-p", "no:cacheprovider"), "no environment name")

    def test_correct_ones_run(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(
            """
            import pytest

            @pytest.mark.fresh_qgis(args=["--x", 3], env={"A": "1"}, register_timeout_s=5)
            @pytest.mark.qgis_restart_before
            @pytest.mark.qgis_allow_message("a.*", source="log")
            @pytest.mark.qgis_allow_message(pattern="b", tag="T")
            def test_x(): pass

            @pytest.mark.fresh_qgis
            def test_y(): pass
            """
        )
        pytester.runpytest("-p", "no:cacheprovider").assert_outcomes(passed=2)


class TestSpawnArguments:
    @pytest.mark.parametrize(
        ("options", "word"),
        [
            ({"command": "qgis --x"}, "command must be a list"),
            ({"qgis_bin": "qgis", "args": "--x"}, "args must be a list"),
            ({"qgis_bin": "qgis", "args": [None]}, "None"),
            ({"qgis_bin": "qgis", "env": {"A": 1}}, "'A' is int"),
            ({"qgis_bin": "qgis", "register_timeout_s": 0}, "register_timeout_s"),
            ({"qgis_bin": "qgis", "register_timeout_s": "x"}, "register_timeout_s"),
        ],
    )
    def test_refused_before_anything_starts(
        self, monkeypatch: pytest.MonkeyPatch, options: dict[str, Any], word: str
    ) -> None:
        def _unexpected(*_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("started something")

        monkeypatch.setattr(subprocess, "Popen", _unexpected)
        with (
            pytest.raises(ValueError, match=word),
            spawn.spawn_qgis(automation_client=object(), **options),  # type: ignore[arg-type]
        ):
            pass
        with pytest.raises(ValueError, match=word):
            spawn.spawn_qgis_fixture(**options)

    def test_a_path_is_taken_as_its_text(self, tmp_path: Path) -> None:
        environment = TestStartedPrograms()._environment(env={"DATA": tmp_path})
        assert environment["DATA"] == str(tmp_path)

    def test_a_path_in_a_mark_or_a_hook(self, tmp_path: Path) -> None:
        assert environment_table("x", {"DATA": tmp_path, "A": "1"}) == {
            "DATA": str(tmp_path),
            "A": "1",
        }

    def test_the_value_of_a_variable_is_not_shown(self) -> None:
        with pytest.raises(ValueError, match="DB_PW") as caught:
            spawn.spawn_qgis_fixture(qgis_bin="qgis", env={"DB_PW": 918273})  # type: ignore[dict-item]
        assert "918273" not in str(caught.value)


class TestProgramPath:
    def test_looks_in_each_folder_in_turn(self, tmp_path: Path) -> None:
        first, second = tmp_path / "first", tmp_path / "second"
        for folder in (first, second):
            (folder / "tools").mkdir(parents=True)
        (second / "tools" / "start.bat").write_text("")
        found = locate_program("x", "tools/start.bat", [first, second])
        assert Path(found) == second / "tools" / "start.bat"
        assert Path(found).is_absolute()
        (first / "tools" / "start.bat").write_text("")
        assert Path(locate_program("x", "tools/start.bat", [first, second])).is_relative_to(first)

    def test_a_bare_name_is_left_to_path(self, tmp_path: Path) -> None:
        assert locate_program("x", "qgis-from-path", [tmp_path]) == "qgis-from-path"

    def test_a_missing_path_says_where_it_looked(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match=r"tools/start\.bat does not exist under") as caught:
            locate_program("qgis_bin", "tools/start.bat", [tmp_path])
        assert str(tmp_path) in str(caught.value)

    def test_a_program_that_cannot_start_is_named(self, tmp_path: Path) -> None:
        with (
            pytest.raises(FileNotFoundError, match="could not start") as caught,
            spawn.spawn_qgis(
                automation_client=type("C", (), {"hub_file": "hub.json"})(),  # type: ignore[arg-type]
                qgis_bin="tools/missing-qgis.exe",
            ),
        ):
            pass
        assert "missing-qgis.exe" in str(caught.value)
        assert str(Path.cwd()) in str(caught.value)

    @windows_only
    @pytest.mark.parametrize(
        "written", ["tools/start.bat", "tools\\start.bat", "./tools/start.bat"]
    )
    def test_a_relative_launcher_bat_runs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, written: str
    ) -> None:
        (tmp_path / "tools").mkdir()
        (tmp_path / "tools" / "start.bat").write_text("@echo ran> ran.txt\n", encoding="ascii")
        monkeypatch.chdir(tmp_path)

        class _Client:
            hub_file = "hub.json"

            def wait_for_ready(self, *_args: Any, **_kwargs: Any) -> str:
                raise TimeoutError("not registered")

            def list_instances(self) -> list[Any]:
                return []

        with (
            pytest.raises(spawn.WorkerRegisterTimeout),
            spawn.spawn_qgis(
                automation_client=_Client(),  # type: ignore[arg-type]
                qgis_bin=written,
                register_timeout_s=10,
            ),
        ):
            pass
        assert (tmp_path / "ran.txt").exists()

    @pytest.mark.parametrize("from_cli", [False, True])
    def test_ini_from_rootdir_and_cli_from_the_current_folder(
        self, pytester: pytest.Pytester, from_cli: bool
    ) -> None:
        for folder in (pytester.path, pytester.path / "sub"):
            (folder / "tools").mkdir(parents=True)
            (folder / "tools" / "qgis.bat").write_text("")
        pytester.makeini("[pytest]\nqgis_bin = tools/qgis.bat\n")
        pytester.makepyfile("def test_x(): pass")
        os.chdir(pytester.path / "sub")
        args = ["--rootdir", str(pytester.path), "-c", str(pytester.path / "tox.ini")]
        if from_cli:
            args += ["--qgis-bin", "tools/qgis.bat"]
        config = pytester.parseconfig(*args)
        found = settings.locate_setting(
            config, "tools/qgis.bat", option="qgis_bin", env_var=state.ENV_QGIS_BIN
        )
        base = pytester.path / "sub" if from_cli else pytester.path
        assert Path(found) == base / "tools" / "qgis.bat"


class TestStartedPrograms:
    """起こすプログラムに渡すもの。"""

    def _environment(self, **options: Any) -> dict[str, str]:
        seen: list[dict[str, str]] = []

        def _popen(*_args: Any, **kwargs: Any) -> Any:
            seen.append(kwargs["env"])
            raise OSError("stop here")

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(subprocess, "Popen", _popen)
            with (
                pytest.raises(OSError, match="stop here"),
                spawn.spawn_qgis(
                    automation_client=type("C", (), {"hub_file": "hub.json"})(),  # type: ignore[arg-type]
                    qgis_bin="qgis",
                    **options,
                ),
            ):
                pass
        return seen[0]

    def test_qgis_is_told_to_close_if_it_cannot_register(self) -> None:
        assert self._environment()["QPUPPETEER_CLOSE_IF_UNREGISTERED"] == "1"

    def test_the_caller_can_turn_it_off(self) -> None:
        env = self._environment(env={"QPUPPETEER_CLOSE_IF_UNREGISTERED": "0"})
        assert env["QPUPPETEER_CLOSE_IF_UNREGISTERED"] == "0"

    def test_the_hub_does_not_hold_the_current_folder(self, pytester: pytest.Pytester) -> None:
        """Hub を起こすコマンドは、pytest を流したフォルダに頼らない。"""
        python = pytester.path / "tools" / "python-qgis.bat"
        python.parent.mkdir()
        python.write_text("")
        pytester.makeini("[pytest]\nqgis_python = tools/python-qgis.bat\n")
        pytester.makeconftest(
            """
            import json, pathlib, subprocess

            import pytest

            def pytest_configure(config):
                real = subprocess.Popen

                def popen(cmd, **kwargs):
                    if "--hub-file" not in cmd:
                        return real(cmd, **kwargs)
                    seen = {"cmd": [str(c) for c in cmd], "cwd": str(kwargs.get("cwd"))}
                    pathlib.Path("seen.json").write_text(json.dumps(seen))
                    raise OSError("stop here")

                patch = pytest.MonkeyPatch()
                patch.setattr(subprocess, "Popen", popen)
                config.add_cleanup(patch.undo)
            """
        )
        pytester.makepyfile("def test_x(qgis_hub_process): pass")
        pytester.runpytest("-p", "no:cacheprovider").assert_outcomes(errors=1)
        import json

        seen = json.loads((pytester.path / "seen.json").read_text())
        assert Path(seen["cmd"][0]) == python
        assert Path(seen["cmd"][seen["cmd"].index("--hub-file") + 1]).is_absolute()
        assert Path(seen["cwd"]) == fixtures_hub._hub_bootstrap_path().parent


_BUFFERED = """
# Worker と同じ 2 つのバッファ: 全部の直近と、重いものだけの直近
ALL = []
SEVERE = [{"seq": 1, "level": "critical", "message": "layer is broken", "source": "log"}]


def _get(self, *, min_level=None, instance=None):
    return list(SEVERE) if min_level in ("warning", "critical") else list(ALL)


Client.get_recent_messages = _get
Client.clear_recent_messages = lambda self, instance=None: None
ALL.extend({"seq": n, "level": "info", "message": "m", "source": "log"} for n in range(50, 60))
"""


def test_a_warning_pushed_out_by_light_messages_is_in_the_bundle(
    run: Any,  # noqa: F811
    pytester: pytest.Pytester,
) -> None:
    run("def test_x(qgis): raise ValueError", conftest=_BUFFERED)
    [bundle] = (pytester.path / "outputs" / "diagnostics").glob("test_*")
    lines = (bundle / "qgis_messages.jsonl").read_text(encoding="utf-8").splitlines()
    assert "layer is broken" in lines[0]
    assert len(lines) == 11


def test_a_warning_pushed_out_by_light_messages_fails_at_level_info(run: Any) -> None:  # noqa: F811
    result = run(
        "def test_x(qgis): pass", conftest=_BUFFERED, ini="qgis_fail_on_message_level = info"
    )
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*layer is broken*"])


class TestCommandLinesOnWindows:
    def test_backslashes_are_kept(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        text = r"""--project C:\data\a.qgz "C:\My Files\b.qgz" # 'x y' """
        assert split_command_line("x", text) == [
            "--project",
            r"C:\data\a.qgz",
            r"C:\My Files\b.qgz",
            "#",
            "x y",
        ]

    def test_an_open_quote_is_an_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        with pytest.raises(ValueError, match="cannot split"):
            split_command_line("x", "--profile 'open")

    def test_elsewhere_a_backslash_escapes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        assert split_command_line("x", r"a\ b") == ["a b"]


class TestBatchFiles:
    """``.bat`` は cmd が動かすので、``&`` などの後ろが別のコマンドになる。"""

    @pytest.mark.parametrize("value", [r"C:\R&D\x.qgz", "a|b", "100%", "a b%", 'say "x"', "a^b"])
    @pytest.mark.parametrize("launcher", ["qgis.bat", "QGIS.CMD"])
    def test_a_special_character_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, launcher: str, value: str
    ) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        with pytest.raises(ValueError, match="another meaning"):
            spawn.refuse_cmd_syntax([launcher, "--nologo", value])

    def test_the_path_of_the_batch_file_is_checked_too(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        with pytest.raises(ValueError, match="another meaning"):
            spawn.refuse_cmd_syntax([r"C:\R&D\qgis.bat"])
        spawn.refuse_cmd_syntax([r"C:\R & D\qgis.bat"])

    def test_what_is_safe_passes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        # 空白があれば引用符が付き、その中の & は字のまま
        spawn.refuse_cmd_syntax(["qgis.bat", "--profile", "test", r"C:\R & D\x.qgz"])
        spawn.refuse_cmd_syntax(["qgis.exe", r"C:\R&D\x.qgz", "100%"])
        monkeypatch.setattr(sys, "platform", "linux")
        spawn.refuse_cmd_syntax(["qgis.bat", "a&b"])
