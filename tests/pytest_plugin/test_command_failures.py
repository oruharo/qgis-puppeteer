"""``E2EAutomationClient`` が、失敗を例外にし、待つ時間を変えられ、止まった QGIS を撮らない。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pytest_qgis_puppeteer import QgisCommandError, WidgetOperationError
from pytest_qgis_puppeteer._action_recorder import ActionRecorder
from pytest_qgis_puppeteer.automation_client import _WIDGET_COMMANDS, E2EAutomationClient
from qgis_puppeteer.client import NotConnectedError, RequestError
from qgis_puppeteer.commands import COMMANDS
from qgis_puppeteer.errors import failure
from qgis_puppeteer.protocol import Error, ErrorCode, InstanceInfo

LAYER_FAILURE = failure("layer_not_found", "No layer is named 'rodas'")


class _Inner:
    """つなぎ済みの `AutomationClient` の代わり。送った命令を覚える。"""

    def __init__(self, answer: Callable[[str], Any]) -> None:
        self.answer = answer
        self.calls: list[tuple[str, dict[str, Any], int | None]] = []

    async def call(
        self,
        command: str,
        params: dict[str, Any],
        *,
        instance: str | None = None,
        timeout_ms: int | None = None,
    ) -> Any:
        self.calls.append((command, params, timeout_ms))
        answer = self.answer(command)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    async def close(self) -> None:
        pass


@pytest.fixture
def connect() -> Any:
    made: list[E2EAutomationClient] = []

    def _connect(answer: Any) -> tuple[E2EAutomationClient, _Inner]:
        qgis = E2EAutomationClient(hub_file="unused-hub.json")
        inner = _Inner(answer if callable(answer) else lambda _command: answer)
        qgis._loop = asyncio.new_event_loop()
        qgis._client = inner  # type: ignore[assignment]
        made.append(qgis)
        return qgis, inner

    yield _connect
    for qgis in made:
        qgis.close()


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("list_layers", ()),
        ("get_layer_info", ("rodas",)),
        ("select_features", ("rodas", "1=1")),
        ("get_selected_features", ("rodas",)),
        ("get_canvas_extent", ()),
        ("set_canvas_extent", (0, 0, 1, 1)),
        ("screenshot", ()),
        ("render_map", ()),
    ],
)
def test_a_failure_of_qgis_raises(connect: Any, method: str, args: tuple[Any, ...]) -> None:
    qgis, _ = connect(LAYER_FAILURE)
    with pytest.raises(QgisCommandError, match="No layer is named 'rodas'") as caught:
        getattr(qgis, method)(*args)
    assert caught.value.command == f"qgis_{method}"
    assert caught.value.result == LAYER_FAILURE
    assert (caught.value.error, caught.value.message, caught.value.details) == (
        "layer_not_found",
        "No layer is named 'rodas'",
        {},
    )


def test_checking_a_mistaken_selector_raises(connect: Any) -> None:
    refused = failure("invalid_selector", "m")
    qgis, _ = connect(refused)
    with pytest.raises(QgisCommandError) as caught:
        qgis.inspect_widget({"object_name": "b"})
    assert caught.value.error == "invalid_selector"


def test_call_still_returns_the_plain_dict(connect: Any) -> None:
    qgis, _ = connect(LAYER_FAILURE)
    assert qgis.call("qgis_get_layer_info", {"layer_name": "rodas"}) == LAYER_FAILURE


def test_a_failed_widget_operation_is_a_command_error_too(connect: Any) -> None:
    qgis, _ = connect(failure("widget_disabled", widget={"class": "B"}))
    with pytest.raises(QgisCommandError) as caught:
        qgis.click_widget({"object_name": "b"})
    assert isinstance(caught.value, WidgetOperationError)
    assert caught.value.widget == {"class": "B"}


def test_the_widget_commands_exist() -> None:
    """書き間違えると、その操作の失敗だけ WidgetOperationError でなくなる。"""
    assert set(COMMANDS) >= _WIDGET_COMMANDS


def test_waiting_for_a_project_outlives_a_failed_layer_list(connect: Any) -> None:
    answers = iter([LAYER_FAILURE, {"layers": [{"id": "a"}], "count": 1}])

    def answer(command: str) -> Any:
        return {"active_modal": None} if command == "qgis_snapshot_ui" else next(answers)

    qgis, _ = connect(answer)
    loaded = qgis.wait_for_project_loaded(timeout_s=5, poll_interval_s=0.01)
    assert loaded["count"] == 1


def test_timeout_s_is_sent_in_milliseconds(connect: Any) -> None:
    qgis, inner = connect({"success": True, "active_modal": None})
    qgis.execute_python("x")
    qgis.execute_python("x", timeout_s=90)
    qgis.execute_python_detailed("x", timeout_s=90)
    qgis.render_map(timeout_s=90)
    qgis.snapshot_ui(timeout_s=0.5)
    qgis.inspect_widget({"object_name": "b"}, timeout_s=0.5)
    qgis.call("x", timeout_s=90)
    assert [ms for _, _, ms in inner.calls] == [None, 90_000, 90_000, 90_000, 500, 500, 90_000]


def test_wait_for_signal_waits_longer_than_the_signal(connect: Any) -> None:
    """60 秒待つよう頼んでも、応答を 30 秒で諦めていた。"""
    qgis, inner = connect({"fired": True})
    qgis.wait_for_signal({"object_name": "l"}, "done", timeout_ms=60_000)
    [(_, params, timeout_ms)] = inner.calls
    assert params["timeout_ms"] == 60_000
    assert timeout_ms > 60_000


def test_images_overwrite_an_existing_file(connect: Any) -> None:
    """同じ場所へ撮り直すテストは、これまでどおり動く。"""
    qgis, inner = connect({"success": True})
    qgis.screenshot(output_path="C:/a.png")
    qgis.render_map(output_path="C:/a.png")
    assert [params["overwrite"] for _, params, _ in inner.calls] == [True, True]


@pytest.mark.parametrize("method", ["screenshot", "render_map"])
def test_a_relative_path_is_from_the_folder_of_pytest(
    connect: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    """QGIS の作業フォルダは違うので、QGIS は相対パスを断る。"""
    monkeypatch.chdir(tmp_path)
    qgis, inner = connect({"success": True})
    # 別の OS の QGIS から見た絶対パスは、そのまま渡す
    for given in ("out/a.png", str(tmp_path / "b.png"), "C:/maps/c.png", "/maps/d.png"):
        getattr(qgis, method)(output_path=given)
    sent = [params["output_path"] for _, params, _ in inner.calls]
    assert Path(sent[0]) == tmp_path / "out" / "a.png"
    assert sent[1:] == [str(tmp_path / "b.png"), "C:/maps/c.png", "/maps/d.png"]


def test_the_screenshot_after_an_action_has_an_absolute_path(
    connect: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``qgis_diag_dir`` の既定は相対パスなので、そのままでは QGIS が断る。"""
    monkeypatch.chdir(tmp_path)
    qgis, inner = connect({"success": True, "layers": []})
    recorder = ActionRecorder()
    recorder.set_screenshot_dir(Path("diag/_pending"))
    qgis.set_recorder(recorder)
    qgis.list_layers()
    [_, (_, params, _)] = inner.calls
    assert Path(params["output_path"]) == tmp_path / "diag" / "_pending" / "0000.png"


def _request_error(code: Any) -> RequestError:
    return RequestError(Error(code=code, message="m"))


@pytest.mark.parametrize(
    ("error", "taken"),
    [
        (_request_error(ErrorCode.INSTANCE_TIMEOUT), False),
        (_request_error(ErrorCode.INSTANCE_DISCONNECTED), False),
        (_request_error("instance_lost"), False),
        (asyncio.TimeoutError(), False),
        (NotConnectedError("closed"), False),
        (KeyboardInterrupt(), False),
        # QGIS が答えた失敗なら、そのときの画面が手がかりになる
        (_request_error(ErrorCode.WORKER_EXECUTION_ERROR), True),
    ],
)
def test_no_screenshot_of_a_qgis_that_does_not_answer(
    connect: Any, tmp_path: Path, error: BaseException, taken: bool
) -> None:
    qgis, inner = connect(lambda command: {} if command == "qgis_screenshot" else error)
    recorder = ActionRecorder()
    recorder.set_screenshot_dir(tmp_path)
    qgis.set_recorder(recorder)
    with pytest.raises(type(error)):
        qgis.execute_python("x")
    assert [command for command, _, _ in inner.calls][1:] == ["qgis_screenshot"] * taken
    [action] = recorder.actions()
    assert action.error is not None
    assert (action.screenshot_path is not None) is taken


def test_a_screenshot_that_was_not_taken_is_not_in_the_record(
    connect: Any, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """ようこそ画面が出ているあいだは撮れない。無い画像を指さず、操作のたびに警告もしない。"""
    failed = failure("image_not_saved", "nothing to capture")
    qgis, _ = connect(lambda command: failed if command == "qgis_screenshot" else {"layers": []})
    recorder = ActionRecorder()
    recorder.set_screenshot_dir(tmp_path)
    qgis.set_recorder(recorder)
    qgis.list_layers()
    [action] = recorder.actions()
    assert action.screenshot_path is None
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


def test_a_qgis_lost_while_being_probed_is_not_ready(connect: Any) -> None:
    """確かめている途中で切れた QGIS を「使える」とみなすと、テストの最初の操作で落ちる。"""
    answers = iter([_request_error("instance_lost"), {}])
    qgis, inner = connect(lambda _command: next(answers))
    qgis.list_instances = lambda *_a, **_k: [  # type: ignore[method-assign]
        InstanceInfo(instance_id="w-1", label="a", pid=1)
    ]
    assert qgis.wait_for_ready(timeout_s=5, poll_interval_s=0.01) == "w-1"
    assert len(inner.calls) == 2
