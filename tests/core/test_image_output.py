"""画像の保存先の確かめと、撮影・描画が元のファイルを失わないこと（QGIS は代役）。"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock

import pytest
from qgis_puppeteer.qgis_tools import image_output

from tests.core._fake_qgis import FakeSignal, fake_qgis


class TestCheck:
    @pytest.mark.parametrize(
        "make",
        [
            lambda _folder: "shot.png",
            lambda _folder: "sub/shot.png",
            lambda folder: str(folder / "shot.jpg"),
            lambda folder: str(folder / "shot"),
            lambda folder: str(folder / "project.qgz"),
            lambda folder: folder / "shot.png",  # 文字列でない
            lambda _folder: "",
        ],
    )
    def test_a_path_that_is_not_an_absolute_png_is_refused(
        self, tmp_path: Path, make: Callable[[Path], Any]
    ) -> None:
        # overwrite でも断る
        for overwrite in (False, True):
            refused = image_output.check_output_path(make(tmp_path), overwrite)
            assert refused is not None
            assert (refused["success"], refused["error"]) == (False, "invalid_argument")

    def test_an_existing_file_needs_overwrite(self, tmp_path: Path) -> None:
        path = tmp_path / "shot.PNG"
        assert image_output.check_output_path(str(path), False) is None
        path.write_bytes(b"old")
        refused = image_output.check_output_path(str(path), False)
        assert refused is not None and refused["error"] == "file_exists"
        assert image_output.check_output_path(str(path), True) is None

    def test_the_world_file_next_to_it_counts_too(self, tmp_path: Path) -> None:
        (tmp_path / "shot.pgw").write_text("old")
        path = str(tmp_path / "shot.png")
        refused = image_output.check_output_path(path, False)
        assert refused is not None and refused["details"]["path"].endswith("shot.pgw")
        assert image_output.check_output_path(path, True) is None

    def test_an_image_without_a_position_removes_the_old_one(self, tmp_path: Path) -> None:
        """前の画像の位置のファイルが残ると、新しい画像が前の場所に出る。"""
        (tmp_path / "shot.pgw").write_text("old")
        path = str(tmp_path / "shot.png")
        with image_output.scratch_image(path) as scratch:
            Path(scratch).write_bytes(b"new")
            image_output.put_in_place(scratch, path)
        assert os.listdir(tmp_path) == ["shot.png"]

    def test_overwrite_must_be_a_bool(self, tmp_path: Path) -> None:
        refused = image_output.check_output_path(str(tmp_path / "a.png"), "false")
        assert refused is not None and refused["error"] == "invalid_argument"

    def test_no_path_means_a_new_temporary_file(self) -> None:
        assert image_output.check_output_path(None, False) is None


class _Canvas:
    """``saveAsImage`` が ``writes`` を書く（None なら何も書かずに終わる）キャンバス。"""

    def __init__(self, writes: bytes | None = b"new") -> None:
        self.writes = writes
        self.renderStarting = FakeSignal()
        self.ticks: list[bool] = []
        self.drawing = False
        self.saved_while_drawing: bool | None = None

    def isVisible(self) -> bool:  # noqa: N802
        return True

    def isDrawing(self) -> bool:  # noqa: N802
        return self.drawing

    def mapSettings(self) -> Any:  # noqa: N802
        return MagicMock()

    def saveAsImage(self, path: str) -> None:  # noqa: N802
        self.saved_while_drawing = self.drawing
        if self.writes is not None:
            Path(path).write_bytes(self.writes)
            Path(path).with_suffix(".pgw").write_bytes(b"world")


class _Clock:
    now = 0.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def shot(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """``shot(path, canvas, ticks=...)``。``ticks`` は 1 回待つごとに起きること。"""
    state: dict[str, Any] = {"canvas": None, "ticks": iter(())}
    clock = _Clock()

    class Loop:
        ProcessEventsFlag = MagicMock()

        def quit(self) -> None: ...

        def exec(self, _flags: Any) -> int:
            clock.now += 0.02
            happens = next(state["ticks"], None)
            if happens is not None:
                happens(state["canvas"])
            return 0

    fakes = {"qgis.PyQt.QtCore": {"QEventLoop": Loop, "QTimer": MagicMock()}}
    with fake_qgis(fakes) as load:
        tools = load("screenshot_tools")
        monkeypatch.setattr(tools, "time", clock)
        monkeypatch.setattr(
            tools,
            "_saved_image_size",
            lambda path: (4, 3) if os.path.exists(path) else None,
        )

        def take(path: str | None, canvas: _Canvas, ticks: Any = (), **kwargs: Any) -> dict:
            state.update(canvas=canvas, ticks=iter(ticks))
            iface = MagicMock()
            iface.mapCanvas.return_value = canvas
            return tools.take_screenshot(path, None, None, iface, **kwargs)

        take.tools = tools  # type: ignore[attr-defined]
        yield take


class TestScreenshot:
    def test_an_existing_file_is_kept_without_overwrite(self, shot: Any, tmp_path: Path) -> None:
        path = tmp_path / "a.png"
        path.write_bytes(b"old")
        canvas = _Canvas()
        assert shot(str(path), canvas)["error"] == "file_exists"
        assert path.read_bytes() == b"old"
        assert canvas.saved_while_drawing is None  # 撮ってもいない

    def test_overwrite_replaces_it(self, shot: Any, tmp_path: Path) -> None:
        path = tmp_path / "a.png"
        path.write_bytes(b"old")
        result = shot(str(path), _Canvas(), overwrite=True)
        assert result["success"] is True, result
        assert (result["path"], result["complete"]) == (str(path), True)
        assert path.read_bytes() == b"new"
        assert sorted(os.listdir(tmp_path)) == ["a.pgw", "a.png"]

    def test_a_failed_shot_keeps_the_old_file(self, shot: Any, tmp_path: Path) -> None:
        path = tmp_path / "a.png"
        path.write_bytes(b"old")
        result = shot(str(path), _Canvas(writes=None), overwrite=True)
        assert result["success"] is False
        assert path.read_bytes() == b"old"
        assert os.listdir(tmp_path) == ["a.png"]

    def test_a_file_made_while_waiting_is_kept(self, shot: Any, tmp_path: Path) -> None:
        path = tmp_path / "a.png"
        result = shot(str(path), _Canvas(), [lambda _c: path.write_bytes(b"other")])
        assert result["error"] == "file_exists"
        assert path.read_bytes() == b"other"

    def test_the_folder_is_made(self, shot: Any, tmp_path: Path) -> None:
        assert shot(str(tmp_path / "x" / "y" / "a.png"), _Canvas())["success"] is True


def _start(canvas: _Canvas) -> None:
    canvas.drawing = True
    canvas.renderStarting.emit()


def _finish(canvas: _Canvas) -> None:
    canvas.drawing = False


def _start_and_finish(canvas: _Canvas) -> None:
    _start(canvas)
    _finish(canvas)


class TestWaitingForTheMap:
    def test_a_scheduled_drawing_is_waited_for(self, shot: Any, tmp_path: Path) -> None:
        """refresh() の直後は、まだ isDrawing() が False。"""
        canvas = _Canvas()
        result = shot(str(tmp_path / "a.png"), canvas, [_start, lambda _c: None, _finish])
        assert result["complete"] is True
        assert canvas.saved_while_drawing is False
        assert canvas.renderStarting.slots == []

    def test_a_drawing_that_starts_another_one(self, shot: Any, tmp_path: Path) -> None:
        canvas = _Canvas()
        result = shot(str(tmp_path / "a.png"), canvas, [_start_and_finish, _start, _finish])
        assert result["complete"] is True
        assert canvas.saved_while_drawing is False

    def test_the_limit_is_said_in_the_result(self, shot: Any, tmp_path: Path) -> None:
        canvas = _Canvas()
        result = shot(str(tmp_path / "a.png"), canvas, [_start])
        assert result["success"] is True
        assert result["complete"] is False
        assert "still being drawn after 10 s" in result["warning"]
        assert canvas.renderStarting.slots == []

    def test_a_nested_call_does_not_wait(self, shot: Any, tmp_path: Path) -> None:
        canvas = _Canvas()
        inner: list[Any] = []

        def nested(_canvas: _Canvas) -> None:
            _start(canvas)
            inner.append(shot.tools._wait_until_drawn(canvas, 10.0))
            _finish(canvas)

        assert shot(str(tmp_path / "a.png"), canvas, [nested])["complete"] is True
        assert inner == [False]
        assert shot.tools._waiting is False


class TestRenderMap:
    @pytest.fixture
    def render(self) -> Iterator[tuple[ModuleType, MagicMock]]:
        with fake_qgis() as load:
            tools = load("render_tools")
            image = MagicMock()
            image.width.return_value = image.height.return_value = 1
            image.save.side_effect = lambda path, _format: bool(Path(path).write_bytes(b"new"))
            core = sys.modules["qgis.core"]
            extent = core.QgsRectangle.return_value
            extent.isNull.return_value = extent.isEmpty.return_value = False
            job = core.QgsMapRendererSequentialJob.return_value
            job.renderedImage.return_value = image
            job.errors.return_value = []
            yield tools, image

    def test_it_follows_the_same_rules(self, render: Any, tmp_path: Path) -> None:
        tools, image = render
        path = tmp_path / "a.png"
        path.write_bytes(b"old")
        iface = MagicMock()
        kwargs: dict[str, Any] = {"extent": [0, 0, 1, 1], "iface": iface}
        assert tools.render_map(str(path), **kwargs)["error"] == "file_exists"
        assert tools.render_map("a.png", **kwargs)["error"] == "invalid_argument"
        assert path.read_bytes() == b"old"
        image.save.assert_not_called()

        # 書けなければ、元のファイルが残る
        write = image.save.side_effect
        image.save.side_effect = lambda _path, _format: False
        result = tools.render_map(str(path), overwrite=True, **kwargs)
        assert result["success"] is False
        assert path.read_bytes() == b"old"

        image.save.side_effect = write
        assert tools.render_map(str(path), overwrite=True, **kwargs)["success"] is True
        assert path.read_bytes() == b"new"
        assert os.listdir(tmp_path) == ["a.png"]
