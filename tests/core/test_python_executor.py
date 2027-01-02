"""コードの実行が、どんな例外でも結果を返すこと（QGIS は代役）。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
from qgis_puppeteer.protocol import ErrorCode, Request, Response, Role
from qgis_puppeteer.worker_state import WorkerConfig, WorkerState

from tests.core._fake_qgis import fake_qgis


@pytest.fixture
def executor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    monkeypatch.delenv("QPUPPETEER_TRUSTED_MODE", raising=False)
    with fake_qgis() as load:
        module = load("python_executor")
        manager = load("permission_manager").PermissionManager(tmp_path / "whitelist.json")
        monkeypatch.setattr(module, "_permission_manager", manager)
        yield module


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("import sys\nprint('before')\nsys.exit(3)", "SystemExit: 3"),
        ("print('before')\nraise SystemExit", "sys.exit()"),
        ("print('before')\nraise KeyboardInterrupt", "KeyboardInterrupt"),
        ("print('before')\nraise ValueError('bad')", "bad"),
    ],
)
def test_every_exception_becomes_a_failed_result(
    executor: ModuleType, code: str, expected: str
) -> None:
    result = executor.execute_with_permission(code, "once")
    assert result["success"] is False
    assert result["error"] == "python_error"
    assert expected in result["message"]
    assert result["details"]["stdout"] == "before\n"
    assert "Traceback" in result["details"]["traceback"]


@pytest.mark.parametrize("error", [SystemExit(0), KeyboardInterrupt()])
def test_the_worker_answers_when_a_handler_raises_it(error: BaseException) -> None:
    def handler(_params: dict) -> None:
        raise error

    state = WorkerState(config=WorkerConfig(pid=1), handlers={"qgis_x": handler})
    response = state.on_request(
        Request(id="1", command="qgis_x", params={}, caller_role=Role.MCP_GATEWAY)
    )
    assert isinstance(response, Response)
    assert response.ok is False
    assert response.error.code is ErrorCode.WORKER_EXECUTION_ERROR
    assert response.error.details == {"type": type(error).__name__}
    assert response.error.message


def test_always_says_when_it_could_not_be_saved(executor: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "whitelist.json").write_text("[broken", encoding="utf-8")
    result = executor.execute_with_permission("x = 1", "always")
    assert result["success"] is True
    assert result["permission_level"] == "session"
    assert "whitelist.json" in result["whitelist_error"]
    assert (tmp_path / "whitelist.json").read_text(encoding="utf-8") == "[broken"
    assert executor.execute_python("x = 1")["permission_level"] == "session"


def test_always_is_saved(executor: ModuleType) -> None:
    result = executor.execute_with_permission("x = 1", "always")
    assert result["permission_level"] == "whitelist"
    assert "whitelist_error" not in result
    assert executor.execute_python("x = 1")["permission_level"] == "whitelist"
