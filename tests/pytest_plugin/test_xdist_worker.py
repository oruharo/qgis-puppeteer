"""pytest-xdist の worker では、親が 1 回だけすることをしない。

pytest-xdist は開発の依存に入れていないので、``workerinput`` / ``workeroutput`` を持つ
偽の config で確かめる（本物の並列実行では確かめていない）。
"""

from __future__ import annotations

import types
from typing import Any

import pytest
from pytest_qgis_puppeteer import plugin
from pytest_qgis_puppeteer._plugin import hooks, state

pytest_plugins = ["pytester"]


def _session(**config: Any) -> Any:
    return types.SimpleNamespace(
        config=types.SimpleNamespace(**config), exitstatus=pytest.ExitCode.OK
    )


@pytest.fixture
def parent_work(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """親の仕事が呼ばれたら、その名前を積む。"""
    called: list[str] = []
    monkeypatch.setattr(hooks, "run_envs_and_aggregate", lambda *a, **k: called.append("envs") or 0)
    monkeypatch.setattr(hooks, "write_env_stats", lambda *a, **k: called.append("stats"))
    return called


def test_a_worker_does_not_run_the_envs(parent_work: list[str]) -> None:
    config = {state.CONFIG_ATTR_META_ENVS: ("a", "b")}
    plugin.pytest_sessionfinish(_session(workerinput={}, workeroutput={}, **config), 0)
    assert parent_work == []
    plugin.pytest_sessionfinish(_session(option=types.SimpleNamespace(), **config), 0)
    assert parent_work == ["envs"]


def test_a_worker_does_not_write_the_stats(parent_work: list[str]) -> None:
    plugin.pytest_sessionfinish(_session(workerinput={}, workeroutput={}), 0)
    assert parent_work == []
    plugin.pytest_sessionfinish(_session(), 0)
    assert parent_work == ["stats"]


def test_startup_problems_reach_the_parent(parent_work: list[str]) -> None:
    problem = {"qgis": "session QGIS", "level": "critical", "messages": [{"message": "boom"}]}
    output: dict[str, Any] = {}
    attr = state.CONFIG_ATTR_STARTUP_PROBLEMS
    plugin.pytest_sessionfinish(
        _session(workerinput={}, workeroutput=output, **{attr: [problem]}), 0
    )
    assert all(isinstance(value, str) for value in output.values())  # execnet で送れる型

    parent = _session()
    for worker in ("gw0", "gw1"):
        plugin.pytest_testnodedown(
            types.SimpleNamespace(
                config=parent.config,
                workeroutput=output,
                gateway=types.SimpleNamespace(id=worker),
            ),
            None,
        )
    assert [p["qgis"] for p in getattr(parent.config, attr)] == [
        "session QGIS on xdist worker gw0",
        "session QGIS on xdist worker gw1",
    ]
    plugin.pytest_sessionfinish(parent, 0)
    assert parent.exitstatus == pytest.ExitCode.TESTS_FAILED


def test_a_worker_that_crashed_has_no_output() -> None:
    config = types.SimpleNamespace()
    plugin.pytest_testnodedown(types.SimpleNamespace(config=config), "crashed")
    assert not hasattr(config, state.CONFIG_ATTR_STARTUP_PROBLEMS)


def test_the_plugin_loads_without_xdist(pytester: pytest.Pytester) -> None:
    """xdist のフックを実装していても、xdist が無いときに「知らないフック」で止まらない。"""
    pytester.makepyfile("def test_ok(): pass")
    pytester.runpytest_subprocess("-p", "no:cacheprovider").assert_outcomes(passed=1)
