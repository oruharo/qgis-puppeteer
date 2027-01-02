"""QGIS の落ち・未捕捉例外・メッセージは、xfail や skip の印があっても「失敗」になる。

表示、終了コード、JUnit XML、``summary.json``、``-x`` の全部が同じ結果になることを、
xfail の書き方ごとに確かめる。QGIS も Hub も使わない（``test_lost_qgis`` の代役）。
"""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from .test_lost_qgis import _CONFTEST, run  # noqa: F401 - run は fixture

pytest_plugins = ["pytester"]

# QGIS の側で起きること
_CRASH = 'qgis.states[qgis_hub_ready] = "crashed"'
_SLOT = 'qgis.raise_in_slot(qgis_hub_ready, "from a slot")'
_MESSAGE = 'qgis.messages.append({"level": "critical", "message": "from the log", "seq": 1})'

_MESSAGES = """
def _read(self, *, min_level=None, instance=None):
    return list(self.messages)

Client.messages = []
Client.get_recent_messages = _read
Client.clear_recent_messages = lambda self, **_: self.messages.clear()
"""

_BROKEN = {"crash": _CRASH, "slot": _SLOT, "message": _MESSAGE}
_SHOWN = {"crash": "QGIS was lost", "slot": "from a slot", "message": "from the log"}

# (印, 本体の終わり, もともとの結果, QGIS が壊れたときの結果)
_CASES = {
    "plain": ("", "pass", "passed", "failed"),
    "fails": ("", "raise ValueError('body')", "failed", "failed"),
    "skip": ("", "pytest.skip('later')", "skipped", "failed"),
    "xpass": ("@pytest.mark.xfail(reason='r')", "pass", "xpassed", "failed"),
    "xpass-strict": ("@pytest.mark.xfail(strict=True, reason='r')", "pass", "failed", "failed"),
    "xpass-raises": ("@pytest.mark.xfail(raises=ValueError)", "pass", "xpassed", "failed"),
    "raises": (
        "@pytest.mark.xfail(raises=ValueError)",
        "raise ValueError('body')",
        "xfailed",
        "failed",
    ),
    "raises-strict": (
        "@pytest.mark.xfail(raises=ValueError, strict=True)",
        "raise ValueError('body')",
        "xfailed",
        "failed",
    ),
    "raises-other": (
        "@pytest.mark.xfail(raises=KeyError)",
        "raise ValueError('body')",
        "failed",
        "failed",
    ),
    "condition-off": ("@pytest.mark.xfail(False, reason='r')", "pass", "passed", "failed"),
    # 本体が落ちることを、理由を絞らずに見込んでいる。そのまま XFAIL
    "no-raises": ("@pytest.mark.xfail", "raise ValueError('body')", "xfailed", "xfailed"),
    "no-raises-strict": (
        "@pytest.mark.xfail(strict=True)",
        "raise ValueError('body')",
        "xfailed",
        "xfailed",
    ),
    "imperative": ("", "pytest.xfail('known')", "xfailed", "xfailed"),
}


def _tests(mark: str, problem: str, end: str) -> str:
    return f"""
{mark}
def test_x(qgis, qgis_hub_ready):
    {problem}
    {end}

def test_next(): pass
"""


def _junit(path: Path) -> dict[str, list[str]]:
    return {
        case.get("name", ""): [child.tag for child in case if child.tag != "system-out"]
        for case in ET.parse(path).iter("testcase")
    }


@pytest.fixture
def run_case(run: Any, pytester: pytest.Pytester) -> Any:  # noqa: F811
    def _run(mark: str, problem: str, end: str, *args: str) -> tuple[pytest.RunResult, dict]:
        xml = pytester.path / "out.xml"
        pytester.plugins = []
        original = pytester.runpytest
        pytester.runpytest = lambda *a, **k: original(  # type: ignore[method-assign]
            *a, f"--junitxml={xml}", *args, **k
        )
        result = run(
            _tests(mark, problem, end),
            conftest=_MESSAGES,
            ini="qgis_fail_on_message_level = critical",
        )
        return result, _junit(xml)

    return _run


@pytest.mark.parametrize("problem", ["none", *_BROKEN])
@pytest.mark.parametrize("case", _CASES)
def test_every_output_agrees(run_case: Any, case: str, problem: str) -> None:
    mark, end, normal, broken = _CASES[case]
    result, junit = run_case(mark, _BROKEN.get(problem, "pass"), end)
    expected = normal if problem == "none" else broken

    counts = {"passed": 1}  # test_next
    counts[expected] = counts.get(expected, 0) + 1
    result.assert_outcomes(**counts)
    assert result.ret == (1 if expected == "failed" else 0)
    want = {"failed": ["failure"], "skipped": ["skipped"], "xfailed": ["skipped"]}
    assert junit["test_x"] == want.get(expected, [])
    if problem != "none" and expected == "failed":
        result.stdout.fnmatch_lines([f"*{_SHOWN[problem]}*", "FAILED *::test_x*"])
        if "raise ValueError" in end:
            # 本体の例外も読める
            result.stdout.fnmatch_lines(["*ValueError*body*"])


@pytest.mark.parametrize("option", ["-x", "--maxfail=1"])
@pytest.mark.parametrize("problem", _BROKEN)
@pytest.mark.parametrize("case", ["plain", "xpass", "xpass-strict", "raises", "skip"])
def test_stops_at_the_first_failure(run_case: Any, case: str, problem: str, option: str) -> None:
    mark, end, _, _ = _CASES[case]
    result, _ = run_case(mark, _BROKEN[problem], end, option)
    result.assert_outcomes(failed=1)


def test_runxfail_is_an_ordinary_failure(run_case: Any) -> None:
    result, _ = run_case("@pytest.mark.xfail", _CRASH, "raise ValueError('body')", "--runxfail")
    result.assert_outcomes(passed=1, failed=1)


def test_the_summary_of_all_envs_counts_it_as_failed(
    run: Any,  # noqa: F811
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--qgis-env=all`` の子の数え方（``summary.json``）も同じ。"""
    pytester.path.joinpath("qgis_environments.toml").write_text(
        '[default_environment]\nstrategy = "named"\ndefault_name = "a"\n'
        f'[[environments]]\nname = "a"\nqgis_bin = "{Path(sys.executable).as_posix()}"\n',
        encoding="utf-8",
    )
    pytester.makeini("[pytest]\n")
    pytester.makeconftest(_CONFTEST)
    pytester.makepyfile(
        "import pytest\n"
        "@pytest.mark.qgis_env('a')\n"
        "@pytest.mark.xfail\n"
        f"def test_x(qgis, qgis_hub_ready): {_CRASH}\n"
    )
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "--qgis-env=all")
    assert result.ret == 1
    summary = json.loads((pytester.path / "outputs" / "summary.json").read_text(encoding="utf-8"))
    assert summary["totals"]["failed"] == 1
    assert summary["totals"].get("xpassed", 0) == 0


class TestRestart:
    """落ちた本体を xfail が隠しても、次のテストの前に QGIS を起こし直す。"""

    INI = "qgis_auto_fresh_after_failure = session"

    @pytest.mark.parametrize(
        ("mark", "body", "restarted"),
        [
            ("@pytest.mark.xfail", "raise ValueError", True),
            ("@pytest.mark.xfail", _CRASH + "; raise ValueError", True),
            ("@pytest.mark.xfail(raises=ValueError)", "raise ValueError", True),
            ("", _CRASH + "; pytest.xfail('known')", True),
            # 落ちたのではなく、ここでやめただけ
            ("", "pytest.xfail('known')", False),
            ("", "pytest.skip('later')", False),
            ("@pytest.mark.xfail", "pass", False),
        ],
    )
    def test_after_the_body(
        self,
        run: Any,  # noqa: F811
        mark: str,
        body: str,
        restarted: bool,
    ) -> None:
        result = run(
            f"""
{mark}
def test_x(qgis, qgis_hub_ready): {body}

def test_next(qgis, qgis_process): assert qgis_process.start_count == {2 if restarted else 1}
""",
            ini=self.INI,
        )
        assert result.parseoutcomes()["passed"] == 1
        assert result.ret == 0

    def test_after_an_expected_setup_failure(self, run: Any) -> None:  # noqa: F811
        result = run(
            """
@pytest.fixture
def opened(qgis): raise RuntimeError("left a dialog open")

@pytest.mark.xfail
def test_x(opened): pass

def test_next(qgis, qgis_process): assert qgis_process.start_count == 2
""",
            ini=self.INI,
        )
        result.assert_outcomes(passed=1, xfailed=1)
