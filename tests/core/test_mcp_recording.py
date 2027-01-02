"""MCP gateway の操作記録（#8）の単体テスト。

gateway に組み込んだ通しの確認は ``test_mcp_gateway.py`` の
``TestMcpGatewayRecording``。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from qgis_puppeteer.gateways import recording as rec


def _lines(path: str | Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]


class TestRecorder:
    def test_nothing_is_written_until_started(self, tmp_path: Path) -> None:
        r = rec.McpRecorder(tmp_path)
        r.record(
            command="qgis_x", params={}, result="{}", is_error=False, instance=None, duration_ms=1
        )
        assert not r.active
        assert list(tmp_path.iterdir()) == []

    def test_a_step_named_before_the_start_is_not_kept(self, tmp_path: Path) -> None:
        r = rec.McpRecorder(tmp_path)
        assert r.step("前の区切り")["recording"] is False
        path = Path(r.start("x")["path"])
        r.record(command="c", params={}, result="{}", is_error=False, instance=None, duration_ms=1)
        r.stop()
        assert not json.loads(path.read_text(encoding="utf-8")).get("step_path")

    def test_start_step_stop(self, tmp_path: Path) -> None:
        r = rec.McpRecorder(tmp_path)
        started = r.start("explore parcels")
        path = Path(started["path"])
        assert path.parent == tmp_path
        assert path.name.endswith("_explore_parcels.jsonl")

        r.record(
            command="qgis_list_layers",
            params={"instance": None},
            result='{"layers": []}',
            is_error=False,
            instance="A",
            duration_ms=1.25,
        )
        assert r.step("レイヤを開く") == {"recording": True, "step": "レイヤを開く"}
        r.record(
            command="qgis_get_layer_info",
            params={"layer_name": "L"},
            result='{"x": 1}',
            is_error=False,
            instance=None,
            duration_ms=2,
        )
        stopped = r.stop()
        assert stopped == {"recording": False, "path": str(path), "actions": 2}

        first, second = _lines(path)
        assert first["command"] == "qgis_list_layers"
        assert first["params"] == {}  # None は落とす
        assert first["result"] == {"layers": []}
        assert first["instance"] == "A"
        assert first["source"] == "mcp"
        assert first["step_path"] == []
        assert second["step_path"] == ["レイヤを開く"]

    def test_stop_without_start(self, tmp_path: Path) -> None:
        assert rec.McpRecorder(tmp_path).stop() == {"recording": False}

    def test_starting_again_closes_the_previous_one(self, tmp_path: Path) -> None:
        r = rec.McpRecorder(tmp_path)
        first = r.start("a")
        second = r.start("a")
        assert second["previous"] == {"path": first["path"], "actions": 0}
        assert second["path"] != first["path"]
        r.stop()

    def test_lines_that_could_not_be_written_are_counted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        r = rec.McpRecorder(tmp_path)
        path = r.start("a")["path"]

        def add(name: str) -> None:
            r.record(
                command=name, params={}, result="{}", is_error=False, instance=None, duration_ms=1
            )

        add("qgis_a")
        with monkeypatch.context() as m:
            full = MagicMock()
            full.flush.side_effect = OSError("disk full")
            m.setattr(r, "_file", full)
            add("qgis_b")
        assert r.stop() == {"recording": False, "path": path, "actions": 1, "not_written": 1}
        r.start("b")
        assert "not_written" not in r.stop()

    def test_a_start_that_fails_keeps_the_running_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        r = rec.McpRecorder(tmp_path / "a")
        first = r.start("a")
        (tmp_path / "file").write_text("")
        monkeypatch.setattr(r, "_directory", tmp_path / "file")
        with pytest.raises(OSError):
            r.start("b")
        assert r.active
        assert r.stop()["path"] == first["path"]

    def test_name_cannot_escape_the_directory(self, tmp_path: Path) -> None:
        r = rec.McpRecorder(tmp_path)
        path = Path(r.start("../../etc/passwd")["path"])
        r.stop()
        assert path.parent == tmp_path
        assert ".." not in path.name and "/" not in path.name

    def test_directory_from_env(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(rec.ENV_RECORD_DIR, str(tmp_path / "rec"))
        r = rec.McpRecorder()
        path = Path(r.start("x")["path"])
        r.stop()
        assert path.parent == tmp_path / "rec"

    def test_tool_error_keeps_the_whole_body(self, tmp_path: Path) -> None:
        class _Content:
            type = "text"
            text = '{"error": {"code": "hub_unreachable"}}' + "x" * 5000

        class _Result:
            content = [_Content()]
            is_error = True

        r = rec.McpRecorder(tmp_path)
        path = r.start("e")["path"]
        r.record(
            command="qgis_list_layers",
            params={},
            result=_Result(),
            is_error=True,
            instance=None,
            duration_ms=0,
        )
        r.stop()
        [line] = _lines(path)
        assert line["result"] is None
        assert line["error"]["type"] == "tool_error"
        assert len(line["error"]["message"]) > 5000

    def test_value_put_into_a_password_field_is_redacted(self, tmp_path: Path) -> None:
        """#10: 結果が masked なら、記録の value は "***" になる。"""

        class _Content:
            type = "text"
            text = json.dumps({"success": True, "masked": True, "prior_value": None})

        class _Result:
            content = [_Content()]
            is_error = False

        r = rec.McpRecorder(tmp_path)
        path = r.start("pw")["path"]
        r.record(
            command="qgis_fill",
            params={"selector": {"object_name": "password"}, "value": "s3cret"},
            result=_Result(),
            is_error=False,
            instance=None,
            duration_ms=0,
        )
        r.stop()
        [line] = _lines(path)
        assert line["params"]["value"] == "***"
        assert "s3cret" not in Path(path).read_text(encoding="utf-8")

    def test_value_of_a_failed_password_entry_is_redacted(self, tmp_path: Path) -> None:
        """#23 で失敗が tool error になっても、パスワード欄の value は伏せる。"""
        body = {
            "error": {
                "code": "value_not_applied",
                "message": "qgis_fill failed: value_not_applied",
                "details": {"value_after": None, "masked": True, "widget": {"masked": True}},
            }
        }

        class _Content:
            type = "text"
            text = json.dumps(body)

        class _Result:
            content = [_Content()]
            is_error = True

        r = rec.McpRecorder(tmp_path)
        path = r.start("pw-fail")["path"]
        r.record(
            command="qgis_fill",
            params={"selector": {"object_name": "password"}, "value": "s3cret-too-long"},
            result=_Result(),
            is_error=True,
            instance=None,
            duration_ms=0,
        )
        r.stop()
        [line] = _lines(path)
        assert line["params"]["value"] == "***"
        assert "s3cret" not in Path(path).read_text(encoding="utf-8")

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            # 時間切れ：相手が何だったか分からない
            (json.dumps({"error": {"code": "instance_timeout", "details": {}}}), "***"),
            # JSON でない失敗
            ("something broke", "***"),
            # 切り詰める長さでも、本文の masked を見る
            (
                json.dumps({"error": {"details": {"pad": "x" * 5000, "widget": {"masked": True}}}}),
                "***",
            ),
            # ふつうの欄の失敗は、記録から調べられるように残す
            (json.dumps({"error": {"details": {"widget": {"class": "QLineEdit"}}}}), "typed"),
        ],
        ids=["timeout", "not_json", "long_masked", "ordinary_field"],
    )
    def test_value_of_a_failed_call(self, tmp_path: Path, text: str, expected: str) -> None:
        r = rec.McpRecorder(tmp_path)
        path = r.start("fail")["path"]
        r.record(
            command="qgis_fill",
            params={"selector": {"object_name": "field"}, "value": "typed"},
            result=text,
            is_error=True,
            instance=None,
            duration_ms=0,
        )
        r.stop()
        [line] = _lines(path)
        assert line["params"]["value"] == expected


class TestSummarizeResult:
    def test_json_text_is_parsed(self) -> None:
        assert rec.summarize_result('{"a": 1}') == {"a": 1}

    def test_plain_text_stays_text(self) -> None:
        assert rec.summarize_result("hello") == "hello"

    def test_long_results_are_truncated(self) -> None:
        text = json.dumps({"tree": "x" * 10_000})
        out = rec.summarize_result(text)
        assert out["truncated"] is True
        assert out["chars"] == len(text)
        assert len(out["head"]) == rec.MAX_RESULT_CHARS

    def test_images_are_described_not_embedded(self) -> None:
        class _Text:
            type = "text"
            text = '{"path": "a.png"}'

        class _Image:
            type = "image"
            data = "QUJD" * 100
            mime_type = "image/png"

        class _Result:
            content = [_Text(), _Image()]

        out = rec.summarize_result(_Result())
        assert out == {"body": {"path": "a.png"}, "images": [{"image": "image/png", "bytes": 300}]}


def test_env_switch_records_the_whole_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QPUPPETEER_MCP_RECORD=1 なら gateway の起動から終了まで記録する。"""
    import asyncio

    from qgis_puppeteer.gateways.connection import default_lifespan

    monkeypatch.setenv(rec.ENV_RECORD, "1")
    monkeypatch.setenv(rec.ENV_RECORD_DIR, str(tmp_path))

    async def run() -> bool:
        async with default_lifespan(None) as ctx:  # type: ignore[arg-type]
            return ctx.recorder.active

    assert asyncio.run(run()) is True
    [path] = list(tmp_path.iterdir())
    assert path.name.endswith("_session.jsonl")


def test_unwritable_record_dir_does_not_stop_the_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from qgis_puppeteer.gateways.connection import default_lifespan

    not_a_dir = tmp_path / "file"
    not_a_dir.write_text("x")
    monkeypatch.setenv(rec.ENV_RECORD, "1")
    monkeypatch.setenv(rec.ENV_RECORD_DIR, str(not_a_dir / "sub"))

    async def run() -> bool:
        async with default_lifespan(None) as ctx:  # type: ignore[arg-type]
            return ctx.recorder.active

    assert asyncio.run(run()) is False
