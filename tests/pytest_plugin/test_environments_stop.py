"""複数の環境で回すとき、途中で止まった・書き間違えたのを「成功」にしない。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pytest_qgis_puppeteer._environments import (
    aggregate_exit_codes,
    is_hard_exit_code,
    load_environments,
)

pytest_plugins = ["pytester"]

_TOML = """
[[environments]]
name = "a"

[[environments]]
name = "b"

[default_environment]
default_name = "a"
"""


@pytest.fixture
def envs(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> pytest.Pytester:
    monkeypatch.delenv("QPUPPETEER_META_CHILD", raising=False)
    pytester.makefile(".toml", qgis_environments=_TOML)
    return pytester


def _summary(pytester: pytest.Pytester) -> dict[str, Any]:
    return json.loads((pytester.path / "outputs" / "summary.json").read_text(encoding="utf-8"))


class TestExitCodes:
    @pytest.mark.parametrize("code", [2, 3, 4, 6, 10, -1])
    def test_every_code_but_0_1_5_is_a_hard_error(self, code: int) -> None:
        assert is_hard_exit_code(code)
        assert aggregate_exit_codes([("a", 0), ("b", code)]) == code
        assert aggregate_exit_codes([("a", 1), ("b", code)]) == code

    @pytest.mark.parametrize("code", [0, 1, 5])
    def test_the_others_are_not(self, code: int) -> None:
        assert not is_hard_exit_code(code)

    def test_a_custom_exit_code_of_a_child_is_returned(self, envs: pytest.Pytester) -> None:
        envs.makepyfile(
            """
            import pytest

            def test_x(): pytest.exit("the database is down", returncode=10)
            """
        )
        result = envs.runpytest("--qgis-env=all", "-p", "no:cacheprovider")
        assert result.ret == 10
        summary = _summary(envs)
        assert summary["exit_code"] == 10
        assert [e["exitcode"] for e in summary["envs"]] == [10, 0]
        assert summary["envs"][1]["skipped_reason"] == "not_run_due_to_hard_exit"


class TestParentStoppedEarly:
    def test_an_interrupted_parent_runs_no_env(self, envs: pytest.Pytester) -> None:
        envs.makeconftest(
            """
            import os

            def pytest_collection_finish(session):
                if not os.environ.get("QPUPPETEER_META_CHILD"):
                    raise KeyboardInterrupt
            """
        )
        envs.makepyfile("def test_ok(): open('ran', 'w').close()")
        result = envs.runpytest_subprocess("--qgis-env=all", "-p", "no:cacheprovider")
        assert result.ret == 2
        assert not (envs.path / "ran").exists()
        summary = _summary(envs)
        assert summary["exit_code"] == 2
        assert {e["skipped_reason"] for e in summary["envs"]} == {"not_run_due_to_parent_exit"}

    def test_a_collection_error_runs_no_env(self, envs: pytest.Pytester) -> None:
        envs.makepyfile("import no_such_module")
        result = envs.runpytest("--qgis-env=all", "-p", "no:cacheprovider")
        assert result.ret == 2
        assert _summary(envs)["exit_code"] == 2

    def test_continue_on_collection_errors_still_runs_the_envs(self, envs: pytest.Pytester) -> None:
        envs.makepyfile(test_bad="import no_such_module", test_good="def test_ok(): pass")
        result = envs.runpytest(
            "--qgis-env=all", "--continue-on-collection-errors", "-p", "no:cacheprovider"
        )
        assert result.ret == 1
        assert _summary(envs)["totals"]["passed"] == 2


class TestEnvMarkers:
    @pytest.mark.parametrize("option", [[], ["--qgis-env=a"], ["--qgis-env=all"]])
    @pytest.mark.parametrize(
        ("marker", "shown"),
        [
            ('qgis_env("aa")', "'aa'"),
            ('qgis_env("a", "bb")', "'bb'"),
            ('qgis_env(["b"])', "['b']"),
            ('qgis_env(name="b")', "name='b'"),
        ],
    )
    def test_a_wrong_name_stops_before_the_tests(
        self, envs: pytest.Pytester, option: list[str], marker: str, shown: str
    ) -> None:
        envs.makepyfile(
            f"""
            import pytest

            @pytest.mark.{marker}
            def test_login(): assert False

            def test_ok(): pass
            """
        )
        result = envs.runpytest(*option, "-p", "no:cacheprovider")
        assert result.ret == pytest.ExitCode.USAGE_ERROR
        text = "\n".join(result.errlines + result.outlines)
        assert "test_login" in text
        assert "available: a, b" in text
        assert shown in text

    def test_defined_names_still_work(self, envs: pytest.Pytester) -> None:
        envs.makepyfile(
            """
            import pytest

            @pytest.mark.qgis_env("a", "b")
            def test_both(): pass

            @pytest.mark.qgis_env("b")
            def test_b(): assert False
            """
        )
        result = envs.runpytest("--qgis-env=a", "-p", "no:cacheprovider")
        result.assert_outcomes(passed=1, deselected=1)

    def test_without_environments_toml_the_marker_is_ignored(
        self, pytester: pytest.Pytester
    ) -> None:
        pytester.makepyfile(
            """
            import pytest

            @pytest.mark.qgis_env("anything")
            def test_ok(): pass
            """
        )
        pytester.runpytest("-p", "no:cacheprovider").assert_outcomes(passed=1)


class TestUnknownKeys:
    @pytest.mark.parametrize(
        ("text", "where"),
        [
            (
                '[[environments]]\nname = "a"\nqgis-bin = "x"\n'
                '[default_environment]\ndefault_name = "a"\n',
                r"environments\[0\]",
            ),
            (
                '[[environments]]\nname = "a"\n'
                '[default_environment]\ndefault_name = "a"\nstrategey = "fail"\n',
                r"\[default_environment\]",
            ),
            (
                'qgis_bin = "x"\n[[environments]]\nname = "a"\n'
                '[default_environment]\ndefault_name = "a"\n',
                "top level",
            ),
        ],
        ids=["environment", "default", "top-level"],
    )
    def test_an_unknown_key_is_an_error(self, tmp_path: Path, text: str, where: str) -> None:
        path = tmp_path / "qgis_environments.toml"
        path.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match=rf"unknown key\(s\) in .*{where}.*\(allowed: "):
            load_environments(path)

    def test_env_variables_may_have_any_name(self, tmp_path: Path) -> None:
        path = tmp_path / "qgis_environments.toml"
        path.write_text(
            '[[environments]]\nname = "a"\nenv = { "MY-VAR" = "1" }\n'
            '[default_environment]\ndefault_name = "a"\n',
            encoding="utf-8",
        )
        assert load_environments(path).environments[0].env == {"MY-VAR": "1"}
