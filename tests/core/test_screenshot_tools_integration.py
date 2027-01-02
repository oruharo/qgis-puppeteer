"""`qgis_screenshot` を本物の QGIS で確かめる（#7）。

- headless では描画結果が保存される（以前は透明な画像だった）
- GUI では `width` / `height` は使われず、戻り値は保存した画像の実サイズ

QGIS の Python でしか走らない（`scripts/qt_tests.py`）。venv と CI では skip。
"""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("qgis.core")

from tests.core._qgis_child import RED_BOX_LAYER, run_in_qgis  # noqa: E402

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def shots(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    out = tmp_path_factory.mktemp("shot")
    return run_in_qgis(
        RED_BOX_LAYER
        + f"""
from qgis.PyQt.QtGui import QColor, QImage
from qgis_puppeteer.qgis_tools.screenshot_tools import take_screenshot

OUT = {str(out)!r}


from qgis.PyQt.QtCore import QObject, pyqtSignal


class _Canvas(QObject):
    \"\"\"saveAsImage だけを持つキャンバスの代役。書く画像の大きさを決められる。\"\"\"

    renderStarting = pyqtSignal()

    def __init__(self, size):
        super().__init__()
        self.size = size

    def isDrawing(self):
        return False

    def isVisible(self):
        return True

    def mapSettings(self):
        return self

    def layers(self):
        return []

    def hasValidSettings(self):
        return True

    def saveAsImage(self, path):
        if self.size is None:
            return  # 何も書かない（保存に失敗したキャンバス）
        img = QImage(self.size[0], self.size[1], QImage.Format.Format_ARGB32)
        img.fill(QColor("#123456"))
        img.save(path)


class _Iface:
    def __init__(self, size):
        self.canvas = _Canvas(size)

    def mapCanvas(self):
        return self.canvas


# 前回の画像が残っている場所に、何も書かないキャンバスで撮る
stale = os.path.join(OUT, "stale.png")
QImage(10, 10, QImage.Format.Format_ARGB32).save(stale)

headless = take_screenshot(os.path.join(OUT, "headless.png"), 120, 80)
img = QImage(headless["path"])
headless["center_rgba"] = hex(img.pixel(img.width() // 2, img.height() // 2))

RESULT = {{
    "headless": headless,
    "headless_one_side": take_screenshot(os.path.join(OUT, "one.png"), 120, None),
    "gui": take_screenshot(os.path.join(OUT, "gui.png"), 800, 600, _Iface((123, 45))),
    "gui_not_written": take_screenshot(os.path.join(OUT, "none.png"), None, None, _Iface(None)),
    "gui_stale": take_screenshot(stale, None, None, _Iface(None), overwrite=True),
    "stale_width": QImage(stale).width(),
    "gui_exists": take_screenshot(stale, None, None, _Iface((123, 45))),
    "default_1": take_screenshot(None, 8, 8),
    "default_2": take_screenshot(None, 8, 8),
}}
"""
    )


def test_headless_saves_the_rendered_map_not_a_transparent_image(shots: dict[str, Any]) -> None:
    res = shots["headless"]
    assert res["success"], res
    assert (res["mode"], res["width"], res["height"]) == ("headless", 120, 80)
    assert res["center_rgba"] == "0xffff0000"  # 赤いポリゴン。以前は 0x0（透明）
    assert res["render_errors"] == []


def test_headless_with_only_one_side_falls_back_to_the_default_size(
    shots: dict[str, Any],
) -> None:
    res = shots["headless_one_side"]
    assert (res["width"], res["height"]) == (800, 600)


def test_gui_reports_the_size_of_the_saved_image_not_the_arguments(
    shots: dict[str, Any],
) -> None:
    res = shots["gui"]
    assert res["success"], res
    assert (res["mode"], res["width"], res["height"]) == ("gui", 123, 45)


def test_gui_says_so_when_nothing_was_written(shots: dict[str, Any]) -> None:
    res = shots["gui_not_written"]
    assert res["success"] is False
    assert "was not written" in res["message"]


def test_a_stale_file_is_not_reported_as_the_new_image(shots: dict[str, Any]) -> None:
    """saveAsImage が何も書かなかったら、古いファイルのサイズで成功にしない。"""
    assert shots["gui_stale"]["success"] is False
    assert shots["stale_width"] == 10  # 撮れなかったら、元の画像は残る


def test_an_existing_file_needs_overwrite(shots: dict[str, Any]) -> None:
    assert shots["gui_exists"]["error"] == "file_exists"


def test_default_paths_do_not_collide(shots: dict[str, Any]) -> None:
    assert shots["default_1"]["path"] != shots["default_2"]["path"]


@pytest.fixture(scope="module")
def canvas_shots(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """本物の QgsMapCanvas で、隠れている・まだ描いていない・描いた後を撮る。"""
    out = tmp_path_factory.mktemp("canvas")
    return run_in_qgis(
        f"""
from qgis.PyQt.QtCore import QEventLoop, QTimer
from qgis.PyQt.QtGui import QColor, QImage
from qgis.core import QgsRectangle
from qgis.gui import QgsMapCanvas
from qgis_puppeteer.qgis_tools.screenshot_tools import (
    get_canvas_extent,
    set_canvas_extent,
    take_screenshot,
)

OUT = {str(out)!r}


class _Iface:
    def __init__(self, canvas):
        self.canvas = canvas

    def mapCanvas(self):
        return self.canvas


def shot(name):
    res = take_screenshot(os.path.join(OUT, name + ".png"), None, None, _Iface(canvas))
    if res.get("success"):
        img = QImage(res["path"])
        res["center_rgba"] = hex(img.pixel(img.width() // 2, img.height() // 2))
    res["files"] = sorted(f for f in os.listdir(OUT) if f.startswith(name + "."))
    return res


canvas = QgsMapCanvas()
canvas.setCanvasColor(QColor("#123456"))
canvas.resize(160, 90)
hidden = shot("hidden")

canvas.show()
for _ in range(5):
    _app.processEvents()
blank = shot("blank")
blank["viewport"] = [canvas.viewport().width(), canvas.viewport().height()]

{RED_BOX_LAYER}
canvas.setDestinationCrs(layer.crs())
canvas.setLayers([layer])
canvas.setExtent(layer.extent())
loop = QEventLoop()
canvas.mapCanvasRefreshed.connect(loop.quit)
QTimer.singleShot(10000, loop.quit)
canvas.refresh()
loop.exec()
drawn = shot("drawn")

# 範囲を変えた直後に撮る。地物の外へ移すので、前の絵のままなら赤が写る
canvas.setExtent(QgsRectangle(100, 100, 110, 110))
canvas.refresh()
moved = shot("moved")

square = set_canvas_extent(0, 0, 10, 10, _Iface(canvas))
now = get_canvas_extent(_Iface(canvas))

RESULT = {{"hidden": hidden, "blank": blank, "drawn": drawn, "moved": moved,
          "square": square, "now": now}}
""",
        gui=True,
    )


def test_a_hidden_canvas_is_an_error_that_says_why(canvas_shots: dict[str, Any]) -> None:
    """起動直後の QGIS はようこそ画面を出していて、キャンバスは隠れている。"""
    res = canvas_shots["hidden"]
    assert res["success"] is False
    assert "not shown" in res["message"]
    assert res["files"] == []


def test_a_canvas_that_has_drawn_nothing_is_saved_as_its_background(
    canvas_shots: dict[str, Any],
) -> None:
    """レイヤを一度も足していないキャンバスは描かない。以前は .pgw だけ残して失敗した。"""
    res = canvas_shots["blank"]
    assert res["success"], res
    assert [res["width"], res["height"]] == res["viewport"]
    assert res["center_rgba"] == "0xff123456"
    assert res["files"] == ["blank.png"]  # 範囲が無いので .pgw は書かない


def test_a_drawn_canvas_is_saved_as_drawn(canvas_shots: dict[str, Any]) -> None:
    res = canvas_shots["drawn"]
    assert res["success"], res
    assert res["center_rgba"] == "0xffff0000"  # 赤いポリゴン
    assert res["files"] == ["drawn.pgw", "drawn.png"]


def test_set_extent_returns_what_the_canvas_shows(canvas_shots: dict[str, Any]) -> None:
    """160 x 90 のキャンバスは、正方形の範囲を横に広げて映す。"""
    res, now = canvas_shots["square"], canvas_shots["now"]
    assert res["extent"] == {k: now[k] for k in ("xmin", "ymin", "xmax", "ymax")}
    assert res["extent"]["xmax"] - res["extent"]["xmin"] > 15
    assert res["requested_extent"] == {"xmin": 0, "ymin": 0, "xmax": 10, "ymax": 10}
    assert res["crs"] == now["crs"] == "EPSG:4326"


def test_the_image_shows_the_extent_that_was_just_set(canvas_shots: dict[str, Any]) -> None:
    """refresh() は予約だけなので、待たずに撮ると前の絵が写る。"""
    res = canvas_shots["moved"]
    assert res["success"], res
    assert res["complete"] is True
    assert res["center_rgba"] == "0xff123456"  # 背景だけ
    assert [e["reason"] for e in res["skipped_layers"]] == ["outside_extent"]
