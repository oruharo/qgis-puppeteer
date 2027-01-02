"""秘密が出ていく所ごとに、伏せることと、読むのに要るものを残すこと。

Qt の要る所は代役で見る（本物の動きは確かめていない）。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from qgis_puppeteer.errors import failure
from qgis_puppeteer.gateways import recording as rec
from qgis_puppeteer.masking_params import redact_echoes
from qgis_puppeteer.protocol import Request
from qgis_puppeteer.worker_state import WorkerConfig, WorkerState

from tests.core._fake_qgis import fake_qgis

URL = "https://me:S3cret@host/a.tif"


def test_a_hidden_word_does_not_change_the_selector() -> None:
    params = {"selector": {"object_name": "name"}, "value": "name"}
    text = "fill {'object_name': 'name'} failed: object_name not found, got 'name'"
    assert redact_echoes(text, params, {**params, "value": "***"}) == (
        "fill {'object_name': 'name'} failed: object_name not found, got '***'"
    )


@pytest.mark.parametrize("indent", [None, 2])
def test_only_values_of_a_json_body_are_replaced(indent: int | None) -> None:
    params = {"selector": {"object_name": "text"}, "until": "text", "expected": "text"}
    details = {"until": "text", "selector": {"object_name": "text"}, "text": "text", "n": 1}
    body = {"error": {"code": "text", "message": "expected text", "details": details}}
    text = json.dumps(body, indent=indent)
    got = redact_echoes(text, params, {**params, "expected": "***"})
    assert json.loads(got) == {
        "error": {
            "code": "text",
            "message": "expected ***",
            "details": {**details, "text": "***"},
        }
    }
    assert ("\n" in got) is (indent is not None)


def test_a_json_body_without_the_value_keeps_its_text() -> None:
    params = {"value": "s3cret-x"}
    text = '{"a":1,  "b": "\\u3042"}'
    assert redact_echoes(text, params, {"value": "***"}) == text


@pytest.mark.parametrize("is_error", [False, True])
def test_a_secret_on_the_cut_is_hidden(tmp_path: Path, is_error: bool) -> None:
    secret = "S3cretKx7QzWv9Rt"
    pad = "x" * (rec.MAX_RESULT_CHARS - 8)
    recorder = rec.McpRecorder(tmp_path)
    path = recorder.start("cut")["path"]
    recorder.record(
        command="qgis_fill",
        params={"password": secret},
        result=f"{pad}{secret} tail",
        is_error=is_error,
        instance=None,
        duration_ms=0,
    )
    recorder.stop()
    written = Path(path).read_text(encoding="utf-8")
    assert "xxx" in written
    assert "S3cr" not in written


def test_the_error_of_a_handler_is_masked() -> None:
    state = WorkerState(config=WorkerConfig(pid=1))

    def boom(_: dict[str, Any]) -> object:
        raise ValueError(f"cannot open {URL}: not found")

    state.register_handler("broken", boom)
    error = state.on_request(Request(id="1", command="broken")).error
    assert error is not None
    assert error.message == "cannot open https://me:***@host/a.tif: not found"


def test_the_message_bar_is_masked() -> None:
    class Item:
        def level(self) -> int:
            return 2

        def title(self) -> str:
            return f"Cannot open {URL}"

        def text(self) -> str:
            return "password=S3cret, host=db"

        def duration(self) -> int:
            return 0

    class Bar:
        def items(self) -> list[Item]:
            return [Item()]

    class Iface:
        def messageBar(self) -> Bar:  # noqa: N802 - QGIS の名前
            return Bar()

    with fake_qgis() as load:
        [found] = load("leftover_tools")._message_bar(Iface())
    assert found["title"] == "Cannot open https://me:***@host/a.tif"
    assert found["text"] == "password=***, host=db"


@pytest.mark.parametrize("raises", [True, False])
def test_the_log_of_a_queued_failure_is_masked(
    raises: bool, caplog: pytest.LogCaptureFixture
) -> None:
    def work() -> dict[str, Any]:
        if raises:
            raise ValueError(f"cannot open {URL}")
        return failure("image_not_saved", f"cannot open {URL}")

    with fake_qgis() as load, caplog.at_level(logging.WARNING):
        load("queued")._run(work, "qgis_click")
    assert "cannot open" in caplog.text
    assert "host/a.tif" in caplog.text
    assert "S3cret" not in caplog.text
