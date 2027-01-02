"""QGIS マップキャンバスの画像を保存するツール群。

撮れるのは**マップキャンバスの描画画像だけ**。メインウィンドウやダイアログ、
メッセージバーは写らない。サイズ・DPI・範囲を固定した地図画像が要るときは
`qgis_render_map` を使う（こちらはキャンバスの見た目に依存しない）。
"""

from __future__ import annotations

import contextlib
import math
import os
import tempfile
import time
import uuid
from typing import Any

from qgis.core import QgsProject
from qgis.gui import QgisInterface, QgsMapCanvas
from qgis.PyQt.QtCore import QEventLoop, QTimer

from qgis_puppeteer.masking import mask_secrets

from . import image_output, queued
from .render_tools import skipped_layers

# 地図が描き終わるのを待つ上限。Hub が「応答なし」とみなす 20 秒と、クライアントが
# 応答を待つ 30 秒より短くする
DRAW_TIMEOUT_SECONDS = 10.0
# 描画の予約（refresh() は 1 ミリ秒後に描き始める）が動き出すのに足りる間隔
_DRAW_CHECK_MS = 20

# _wait_until_drawn の中か
_waiting = False


def take_screenshot(
    output_path: str | None = None,
    width: int | None = None,
    height: int | None = None,
    iface: QgisInterface | None = None,
    *,
    overwrite: bool = False,
) -> dict:
    """Save an image of the QGIS map canvas.

    GUI (``iface`` given): saves what the canvas currently shows, via
    ``QgsMapCanvas.saveAsImage``. The image size is the canvas's own, so it
    changes with the window size and the display scale; ``width`` / ``height``
    are ignored, and the returned ``width`` / ``height`` are read back from the
    saved file. For a fixed size, DPI or extent use ``qgis_render_map``.
    A canvas that has drawn nothing yet (no layer was ever added, so its
    extent is empty) is saved as its background colour. Fails while the
    canvas is not shown (QGIS shows its welcome page until a project or a
    layer is opened).
    Waits up to ``DRAW_TIMEOUT_SECONDS`` for the map to finish drawing. If it
    is still drawing then, the image is saved as it is, with ``complete:
    False`` and a ``warning``.

    Headless (no ``iface``): renders the layers shown in the layer tree over
    their combined extent at ``width`` x ``height`` (default 800 x 600), with
    ``qgis_render_map``'s renderer.

    Args:
        output_path: Where to save the PNG: an absolute path that ends with
            ``.png`` (a temp file if omitted).
        width: Headless only: image width in pixels.
        height: Headless only: image height in pixels.
        iface: QGIS interface instance (``None`` = headless).
        overwrite: Replace an existing file. Without it, an existing file is
            left alone and the call fails with ``file_exists``.

    Returns:
        ``success``, ``path``, ``width`` / ``height`` (of the saved image),
        ``mode`` (``"gui"`` / ``"headless"``); GUI also ``complete`` (whether
        the map had finished drawing), ``skipped_layers`` (layers that were not
        drawn, as in ``qgis_render_map``); headless also ``render_errors``.
    """
    try:
        refused = image_output.check_output_path(
            output_path, overwrite, world_file=iface is not None
        )
        if refused is not None:
            return refused
        if output_path is None:
            # 固定名だと、同時に撮った別の QGIS の画像を読み違える
            output_path = os.path.join(
                tempfile.gettempdir(), f"qgis_screenshot-{os.getpid()}-{uuid.uuid4().hex[:8]}.png"
            )

        if iface is None:
            return _render_project_headless(output_path, width, height, overwrite)

        canvas = iface.mapCanvas()
        if not canvas.isVisible():
            # プロジェクトもレイヤも開いていない QGIS は、キャンバスの代わりに
            # ようこそ画面を出している。隠れたキャンバスの大きさは意味が無い
            return {
                "success": False,
                "error": (
                    "the map canvas is not shown (QGIS shows its welcome page "
                    "until a project or a layer is opened)"
                ),
            }

        complete = _wait_until_drawn(canvas, DRAW_TIMEOUT_SECONDS)
        # saveAsImage は失敗しても何も言わない。別の場所に書かせて、画像ができていたら
        # 置き換える（失敗したとき、元のファイルを失わず、その大きさを返しもしない）
        with image_output.scratch_image(output_path) as scratch:
            if canvas.mapSettings().hasValidSettings():
                canvas.saveAsImage(scratch)
            else:
                # レイヤを一度も足していないキャンバスは範囲が空で、一度も描かない。
                # saveAsImage は空の画像を書けずに .pgw だけ残すので、画面と同じ
                # 背景色だけの画像を自分で書く
                _save_blank_canvas(canvas, scratch)
            size = _saved_image_size(scratch)
            if size is None:
                return {
                    "success": False,
                    "error": f"the canvas image was not written to {output_path}",
                }
            # 待っている間にできたファイルも上書きしない
            refused = image_output.check_output_path(output_path, overwrite, world_file=True)
            if refused is not None:
                return refused
            image_output.put_in_place(scratch, output_path)
        result: dict[str, Any] = {
            "success": True,
            "path": output_path,
            "width": size[0],
            "height": size[1],
            "mode": "gui",
            "complete": complete,
            "skipped_layers": skipped_layers(canvas.mapSettings()),
        }
        if not complete:
            result["warning"] = (
                f"the map was still being drawn after {DRAW_TIMEOUT_SECONDS:g} s; "
                "the image may be unfinished. Take it again later"
            )
        return result

    except Exception as e:
        return {
            "success": False,
            "error": mask_secrets(str(e)),
        }


def _wait_until_drawn(canvas: QgsMapCanvas, timeout_s: float) -> bool:
    """キャンバスが描き終わるまで、上限つきで待つ。描き終わっていれば True。

    ``refresh()`` は描画を予約するだけで、予約中かどうかを読む API は無い（``isDrawing()``
    は描き始めてから True）。短い間イベントループを回し、その間に描き始めず、描いても
    いなければ、終わったとみなす。

    待つ間は、次の request を受けず（ソケットを読まない）、人の入力を処理せず、積んだ
    操作も動かさない。どれも、撮影の途中で地図を変えたり、モーダルを開いて撮影を
    止めたりしうる。
    """
    global _waiting
    if _waiting:
        # 描画の準備の中で QGIS が自分のイベントループを回すと（WCS など）、次の request が
        # 読まれて、ここへ入れ子で来ることがある。内側で待つと外側が進めない
        return not canvas.isDrawing()
    started = [0]

    def on_start() -> None:
        started[0] += 1

    flags = (
        QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents
        | QEventLoop.ProcessEventsFlag.ExcludeSocketNotifiers
    )
    deadline = time.monotonic() + timeout_s
    canvas.renderStarting.connect(on_start)
    _waiting = True
    try:
        with queued.held():
            while True:
                seen = started[0]
                loop = QEventLoop()
                QTimer.singleShot(_DRAW_CHECK_MS, loop.quit)
                if loop.exec(flags) != 0:
                    return False  # QGIS が終わるところ
                if started[0] == seen and not canvas.isDrawing():
                    return True
                if time.monotonic() >= deadline:
                    return False
    finally:
        _waiting = False
        with contextlib.suppress(TypeError, RuntimeError):
            canvas.renderStarting.disconnect(on_start)


def _render_project_headless(
    output_path: str, width: int | None, height: int | None, overwrite: bool
) -> dict:
    """キャンバスが無いときの撮影：レイヤツリーで表示中のレイヤを全体範囲で描く。

    描画は `render_tools.render_map` に任せる。以前はここで描画ジョブを回しながら
    結果を画像に描かずに保存していて、透明な画像になっていた（#7）。
    """
    from qgis_puppeteer.qgis_tools.render_tools import render_map

    # 以前と同じく、片方だけの指定は既定サイズ扱い
    size: dict[str, Any] = {"width": width, "height": height} if width and height else {}
    result = render_map(output_path, overwrite=overwrite, **size)
    if not result.get("success"):
        return result
    return {
        "success": True,
        "path": result["path"],
        "width": result["width"],
        "height": result["height"],
        "mode": "headless",
        "render_errors": result["render_errors"],
        "skipped_layers": result["skipped_layers"],
    }


def _save_blank_canvas(canvas: QgsMapCanvas, path: str) -> None:
    """まだ何も描いていないキャンバスの見た目（背景色だけ）を PNG で書く。

    大きさは描いたときに saveAsImage が書く画像と同じ（デバイスピクセル）。
    """
    from qgis.PyQt.QtGui import QImage

    settings = canvas.mapSettings()
    size = settings.deviceOutputSize()
    image = QImage(size.width(), size.height(), QImage.Format.Format_ARGB32)
    image.fill(settings.backgroundColor())
    image.save(path, "PNG")


def _saved_image_size(path: str) -> tuple[int, int] | None:
    """保存された画像の実サイズ。読めなければ None。"""
    from qgis.PyQt.QtGui import QImageReader

    reader = QImageReader(path)
    size = reader.size()
    if not size.isValid():
        return None
    return size.width(), size.height()


def get_canvas_extent(iface: QgisInterface | None = None) -> dict:
    """Get the current extent of the map canvas.

    Args:
        iface: QGIS interface instance (optional)

    Returns:
        Dictionary with extent information. With a canvas, ``crs`` is the map CRS
        the coordinates are in.
    """
    try:
        if iface is not None:
            canvas = iface.mapCanvas()
            extent = canvas.extent()
            crs = _crs_name(canvas)
        else:
            crs = None  # レイヤごとに違うことがある
            # In headless mode, get extent from project layers
            project = QgsProject.instance()
            layers = [layer for layer in project.mapLayers().values()]

            if not layers:
                return {
                    "success": False,
                    "error": "No layers in project",
                }

            extent = layers[0].extent()
            for layer in layers[1:]:
                extent.combineExtentWith(layer.extent())

        return {
            "success": True,
            "xmin": extent.xMinimum(),
            "ymin": extent.yMinimum(),
            "xmax": extent.xMaximum(),
            "ymax": extent.yMaximum(),
            "width": extent.width(),
            "height": extent.height(),
            "center": {
                "x": extent.center().x(),
                "y": extent.center().y(),
            },
            **({"crs": crs} if crs is not None else {}),
        }

    except Exception as e:
        return {
            "success": False,
            "error": mask_secrets(str(e)),
        }


def set_canvas_extent(
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
    iface: QgisInterface | None = None,
    *,
    wait: bool = True,
) -> dict:
    """Set the extent of the map canvas, in the map CRS.

    The canvas widens the extent to its own aspect ratio. An empty extent is
    refused (QGIS would only move the centre), and so are NaN and infinity.

    Args:
        xmin: Minimum X coordinate
        ymin: Minimum Y coordinate
        xmax: Maximum X coordinate
        ymax: Maximum Y coordinate
        iface: QGIS interface instance (required for GUI mode)
        wait: False なら、範囲の変更を Qt のイベントループに積んですぐ返す（#21）。
            ``extentsChanged`` に結ばれた処理が ``exec()`` の確認を出す場合用。
            中で出た例外は recent_exceptions に残る。

    Returns:
        ``success``, ``extent`` (what the canvas shows now, read back after the
        change), ``requested_extent``, ``crs`` (the map CRS). With ``wait=False``
        there is no ``extent``: it is not known yet.
    """
    try:
        if iface is None:
            return {
                "success": False,
                "error": "Cannot set extent in headless mode (no canvas available)",
            }

        numbers = (xmin, ymin, xmax, ymax)
        if not all(
            isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)
            for n in numbers
        ):
            return _invalid_extent(f"the extent must be four finite numbers, not {numbers!r}")
        if xmin == xmax or ymin == ymax:
            return _invalid_extent(
                f"the extent is empty: {numbers!r}; give different xmin / xmax and ymin / ymax"
            )

        from qgis.core import QgsRectangle

        canvas = iface.mapCanvas()
        extent = QgsRectangle(xmin, ymin, xmax, ymax)

        def apply() -> None:
            canvas.setExtent(extent)
            canvas.refresh()

        result: dict = {
            "success": True,
            "requested_extent": {
                "xmin": xmin,
                "ymin": ymin,
                "xmax": xmax,
                "ymax": ymax,
            },
            "crs": _crs_name(canvas),
        }
        if not wait:
            queued.run_later(apply, what="qgis_set_canvas_extent", target=canvas)
            result["queued"] = True
            return result
        apply()
        shown = canvas.extent()
        result["extent"] = {
            "xmin": shown.xMinimum(),
            "ymin": shown.yMinimum(),
            "xmax": shown.xMaximum(),
            "ymax": shown.yMaximum(),
        }
        return result

    except Exception as e:
        return {
            "success": False,
            "error": mask_secrets(str(e)),
        }


def _crs_name(canvas: QgsMapCanvas) -> str:
    """キャンバスの CRS（``"EPSG:6677"`` など。番号の無い CRS は WKT）。"""
    crs = canvas.mapSettings().destinationCrs()
    return crs.authid() or crs.toWkt()


def _invalid_extent(message: str) -> dict:
    return {"success": False, "error": "invalid_argument", "message": message}
