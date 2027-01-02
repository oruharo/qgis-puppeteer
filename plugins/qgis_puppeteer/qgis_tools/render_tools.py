"""条件を固定して地図を画像に描画するツール（`qgis_render_map`）。

`qgis_screenshot` はキャンバスに今映っているものを保存するので、ウィンドウの
大きさや画面の表示スケールが変わると画像も変わる。画像スナップショットの比較
基準には使えない。こちらはキャンバスの見た目に依存せず、範囲・CRS・ピクセル
サイズ・DPI・レイヤを指定して描画する。

## 決定性

同じ入力・同じ環境なら同じ画像になるよう、次のようにしている。

- 逐次の描画ジョブ（`QgsMapRendererSequentialJob`）で描く。レイヤを 1 つずつ順に
  描き、並列ジョブのようにレイヤごとのスレッドに分けない
- `devicePixelRatio` を 1 に固定する（画面の表示スケールを持ち込まない）
- 編集中レイヤの頂点マーカーなど、編集状態の描画は切る
- 画像の DPI メタデータを `dpi` に合わせて書く

それでも画像が変わる要因は残る：ネットワーク越しのレイヤ（XYZ / WMS 等）、
`now()` など時刻に依存する式、シード無しのランダム配置、そしてスタイルを
固定していないレイヤ（QGIS は新しいベクタレイヤに毎回ランダムな色を付ける）。
フォントやアンチエイリアスの実装差があるので、別の機械では一致しない。基準
画像は環境ごとに持つこと。

## 範囲の扱い

`extent` は出力画像の縦横比に合わせて広げられる（地図は歪めない）。実際に
描画した範囲は戻り値の `extent` に入る。

描画が終わるまで、呼び出したスレッド（Worker では GUI スレッド）は待って止まる。
重い描画の間は Worker が Hub に応答しないので、一覧で一時的に unresponsive と
出ることがある。
"""

from __future__ import annotations

import logging
import math
import os
import tempfile
import time
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from qgis_puppeteer.errors import failure, unexpected
from qgis_puppeteer.masking import mask_secrets

from . import image_output

logger = logging.getLogger("qgis_puppeteer.qgis_tools.render_tools")

# 1 辺の上限。誤って巨大な値を渡して GUI スレッドでメモリを食い潰さないため。
MAX_SIDE_PX = 10_000
DEFAULT_SIZE = (800, 600)
DEFAULT_DPI = 96.0
_INCH_IN_METERS = 0.0254
# 範囲と件数を読んでも待たされないベクタのデータ元。データベースやサーバーは、範囲を
# 求めるだけで全部を走査することがあるので、範囲の外かどうかを調べない
_QUICK_VECTOR_PROVIDERS = frozenset({"ogr", "memory", "delimitedtext", "spatialite", "gpx"})


class RenderParamError(ValueError):
    """引数が不正。戻り値の ``error`` にそのまま載せる。"""


# ==============================================================
# 引数の検証（QGIS 非依存。venv の単体テストで回す）
# ==============================================================


def parse_extent(value: Any) -> tuple[float, float, float, float] | None:
    """``[xmin, ymin, xmax, ymax]`` か ``{"xmin": ..., ...}`` を受け付ける。"""
    if value is None:
        return None
    if isinstance(value, Mapping):
        try:
            raw = [value["xmin"], value["ymin"], value["xmax"], value["ymax"]]
        except KeyError as e:
            raise RenderParamError(f"extent is missing {e.args[0]!r}") from None
    elif isinstance(value, Sequence) and not isinstance(value, str):
        raw = list(value)
        if len(raw) != 4:
            raise RenderParamError("extent must be [xmin, ymin, xmax, ymax]")
    else:
        raise RenderParamError("extent must be [xmin, ymin, xmax, ymax] or a dict")
    try:
        xmin, ymin, xmax, ymax = (float(v) for v in raw)
    except (TypeError, ValueError):
        raise RenderParamError("extent values must be numbers") from None
    if not all(math.isfinite(v) for v in (xmin, ymin, xmax, ymax)):
        raise RenderParamError("extent values must be finite numbers")
    if not (xmin < xmax and ymin < ymax):
        raise RenderParamError("extent must have xmin < xmax and ymin < ymax")
    return xmin, ymin, xmax, ymax


def parse_size(width: Any, height: Any) -> tuple[int, int]:
    """出力サイズ。省略時は 800 x 600。片方だけの指定は受け付けない。"""
    if width is None and height is None:
        return DEFAULT_SIZE
    if width is None or height is None:
        raise RenderParamError("give both width and height, or neither")
    try:
        w, h = int(width), int(height)
    except (TypeError, ValueError):
        raise RenderParamError("width and height must be integers") from None
    if not (0 < w <= MAX_SIDE_PX and 0 < h <= MAX_SIDE_PX):
        raise RenderParamError(f"width and height must be between 1 and {MAX_SIDE_PX}")
    return w, h


def parse_dpi(dpi: Any) -> float:
    if dpi is None:
        return DEFAULT_DPI
    try:
        value = float(dpi)
    except (TypeError, ValueError):
        raise RenderParamError("dpi must be a number") from None
    if not (1.0 <= value <= 2400.0):
        raise RenderParamError("dpi must be between 1 and 2400")
    return value


def dots_per_meter(dpi: float) -> int:
    """PNG の pHYs に書く値。"""
    return round(dpi / _INCH_IN_METERS)


# ==============================================================
# 描画
# ==============================================================


def render_map(
    output_path: str | None = None,
    *,
    extent: Any = None,
    crs: str | None = None,
    width: int | None = None,
    height: int | None = None,
    dpi: float | None = None,
    layers: Sequence[str] | None = None,
    background_color: str | None = None,
    antialiasing: bool = True,
    draw_labels: bool = True,
    draw_selection: bool = True,
    overwrite: bool = False,
    iface: Any = None,
) -> dict[str, Any]:
    """指定した条件で地図を描画し、PNG に保存する。

    Args:
        output_path: 保存先。``.png`` で終わる絶対パス（省略時は一時ファイル）。
        extent: ``[xmin, ymin, xmax, ymax]``（``crs`` の座標）。省略時はキャンバスの
            範囲（キャンバスが無ければレイヤ全体）。``crs`` だけ変えた場合は、元の
            範囲をその CRS に変換して使う。
        crs: 出力 CRS（``"EPSG:3857"`` など）。省略時はキャンバス（無ければ
            プロジェクト）の CRS。
        width / height: 出力ピクセル。省略時は 800 x 600。
        dpi: 出力 DPI（シンボル・ラベルの大きさに効く）。省略時は 96。
        layers: 描画するレイヤ ID（先頭が最前面）。省略時はキャンバスに表示中の
            レイヤ（キャンバスが無ければレイヤツリーで表示中のもの）。
        background_color: ``"#RRGGBB"`` / ``"#AARRGGBB"`` / 色名。省略時は
            キャンバス（無ければプロジェクト）の背景色。
        antialiasing / draw_labels / draw_selection: 描画フラグ。
        overwrite: 既にあるファイルを置き換えるか。False なら ``file_exists`` で断る。
        iface: QGIS インターフェース（``None`` なら headless）。

    Returns:
        ``success``, ``path``, ``width``, ``height``, ``dpi``, ``crs``,
        ``extent``（実際に描画した範囲）, ``layers``（描くように頼んだレイヤ ID）,
        ``render_ms``, ``render_errors``（レイヤごとの描画エラー）,
        ``skipped_layers``（そのうち描かれなかったレイヤと理由。:func:`skipped_layers`）。
        失敗時は :mod:`qgis_puppeteer.errors` の形。
    """
    refused = image_output.check_output_path(output_path, overwrite)
    if refused is not None:
        return refused
    try:
        size = parse_size(width, height)
        out_dpi = parse_dpi(dpi)
        bbox = parse_extent(extent)
        settings = _build_settings(
            iface=iface,
            bbox=bbox,
            crs=crs,
            size=size,
            dpi=out_dpi,
            layer_ids=layers,
            background_color=background_color,
            antialiasing=antialiasing,
            draw_labels=draw_labels,
            draw_selection=draw_selection,
        )
    except RenderParamError as e:
        return failure("invalid_argument", mask_secrets(str(e)))
    except Exception as e:  # noqa: BLE001 - handler の戻り値で返す
        return unexpected(e)

    return _render_and_save(settings, output_path, out_dpi, overwrite, requested=layers)


def _build_settings(
    *,
    iface: Any,
    bbox: tuple[float, float, float, float] | None,
    crs: str | None,
    size: tuple[int, int],
    dpi: float,
    layer_ids: Sequence[str] | None,
    background_color: str | None,
    antialiasing: bool,
    draw_labels: bool,
    draw_selection: bool,
) -> Any:
    from qgis.core import (
        QgsCoordinateReferenceSystem,
        QgsCoordinateTransform,
        QgsMapSettings,
        QgsProject,
        QgsRectangle,
    )
    from qgis.PyQt.QtCore import QSize
    from qgis.PyQt.QtGui import QColor

    project = QgsProject.instance()
    if iface is not None:
        # キャンバスの設定を土台にする：CRS・座標変換の設定・レイヤ順・時間範囲・
        # ラベルエンジンの設定がキャンバスと揃う。描画条件だけ下で差し替える。
        settings = QgsMapSettings(iface.mapCanvas().mapSettings())
    else:
        settings = _headless_base_settings(project)

    base_crs = settings.destinationCrs()
    base_extent = settings.extent()
    resolved: list[Any] | None = None

    if layer_ids is not None:
        resolved = []
        missing = []
        for layer_id in layer_ids:
            layer = project.mapLayer(str(layer_id))
            if layer is None:
                missing.append(str(layer_id))
            else:
                resolved.append(layer)
        if missing:
            raise RenderParamError(f"unknown layer ids: {missing}")
        settings.setLayers(resolved)

    if crs is not None:
        target = QgsCoordinateReferenceSystem(crs)
        if not target.isValid():
            raise RenderParamError(f"unknown crs: {crs!r}")
        settings.setDestinationCrs(target)
        if bbox is None and base_crs.isValid() and base_crs != target:
            transform = QgsCoordinateTransform(base_crs, target, settings.transformContext())
            base_extent = transform.transformBoundingBox(base_extent)

    if bbox is not None:
        extent = QgsRectangle(*bbox)
    elif iface is None and resolved is not None:
        # キャンバスが無くレイヤを指定したなら、そのレイヤ全体を描く（レイヤツリーで
        # 表示中のものの範囲ではなく）
        extent = _layers_extent(settings, resolved)
    else:
        extent = base_extent
    if extent.isNull() or extent.isEmpty():
        raise RenderParamError(
            "nothing to draw: the extent is empty (no layers with features, or an empty "
            "canvas); pass extent, or layers that have features"
        )
    settings.setExtent(extent)

    settings.setOutputSize(QSize(*size))
    settings.setOutputDpi(dpi)
    if hasattr(settings, "setDevicePixelRatio"):
        settings.setDevicePixelRatio(1.0)

    if background_color is not None:
        color = QColor(background_color)
        if not color.isValid():
            raise RenderParamError(f"invalid background_color: {background_color!r}")
        settings.setBackgroundColor(color)

    flag = _map_settings_flags()
    settings.setFlag(flag.Antialiasing, bool(antialiasing))
    settings.setFlag(flag.DrawLabeling, bool(draw_labels))
    settings.setFlag(flag.DrawSelection, bool(draw_selection))
    # 編集中レイヤの頂点マーカー等。スナップショットに編集状態を持ち込まない
    settings.setFlag(flag.DrawEditingInfo, False)
    settings.setFlag(flag.RenderPartialOutput, False)
    return settings


def _map_settings_flags() -> Any:
    """描画フラグの列挙。QGIS 3.22 以降は ``Qgis.MapSettingsFlag``。"""
    from qgis.core import Qgis, QgsMapSettings

    return getattr(Qgis, "MapSettingsFlag", QgsMapSettings)


def _headless_base_settings(project: Any) -> Any:
    """キャンバスが無いときの土台：レイヤツリーで表示中のレイヤを全体範囲で。"""
    from qgis.core import QgsMapSettings

    settings = QgsMapSettings()
    layers = project.layerTreeRoot().checkedLayers()
    settings.setLayers(layers)
    settings.setTransformContext(project.transformContext())
    crs = project.crs()
    if not crs.isValid() and layers:
        crs = layers[0].crs()
    settings.setDestinationCrs(crs)
    settings.setBackgroundColor(project.backgroundColor())
    settings.setExtent(_layers_extent(settings, layers))
    return settings


def _layers_extent(settings: Any, layers: Sequence[Any]) -> Any:
    """レイヤ全体の範囲（出力 CRS）。レイヤごとに CRS が違ってもよいように変換して合わせる。"""
    from qgis.core import QgsRectangle

    extent = QgsRectangle()
    extent.setMinimal()
    for layer in layers:
        extent.combineExtentWith(settings.layerExtentToOutputExtent(layer, layer.extent()))
    return extent


_INVALID_LAYER = ("invalid_layer", "the layer is broken (its data source could not be opened)")


def skipped_layers(
    settings: Any, *, requested: Sequence[str] | None = None
) -> list[dict[str, str]]:
    """``settings`` で描いても画像に出ないと分かるレイヤと、その理由。

    QGIS（``QgsMapRendererJob::prepareJobs``）は、壊れたレイヤと、縮尺・時間・高さの範囲の
    外のレイヤを、描画エラーを残さずに飛ばす（壊れたレイヤのエラーは新しい版だけ）。同じ
    条件をここで見る。レイヤの範囲が描く範囲の外のもの・地物が無いものも、すぐ分かれば足す。

    Args:
        requested: 名指しされたレイヤ ID。None なら、レイヤツリーで表示中のもの。

    壊れたベクタと図形の無い表は、``setLayers`` が黙って除くので ``settings`` に残らない。
    名指しされたか、表示中なら、除かれたものも入れる（表示中の表は、図形が無いのが
    ふつうなので入れない）。
    """
    from qgis.core import QgsProject

    project = QgsProject.instance()
    layers = settings.layers()
    found = []
    kept = {layer.id() for layer in layers}
    if requested is not None:
        asked = [project.mapLayer(str(layer_id)) for layer_id in requested]
    else:
        asked = project.layerTreeRoot().checkedLayers()
    for layer in asked:
        if layer is None or layer.id() in kept:
            continue
        if not layer.isValid():
            found.append((layer.id(), *_INVALID_LAYER))
        elif requested is not None:
            found.append((layer.id(), "no_geometry", "the layer has no geometry to draw"))
    # まだ描けない設定（大きさや範囲が無い）では、縮尺も範囲も決まらない
    for layer in layers if settings.hasValidSettings() else ():
        try:
            reason = _skip_reason(settings, layer)
        except Exception:  # noqa: BLE001 - 付け足しの情報のために、画像ごと失敗にしない
            logger.exception("could not tell whether layer %s is drawn", layer.id())
            continue
        if reason is not None:
            found.append((layer.id(), *reason))
    return [{"layer_id": i, "reason": code, "message": text} for i, code, text in found]


def _skip_reason(settings: Any, layer: Any) -> tuple[str, str] | None:
    """レイヤが描かれない理由の ``(コード, 説明)``。描かれる（か分からない）なら None。"""
    if not layer.isValid():
        return _INVALID_LAYER
    scale = settings.scale()
    if not layer.isInScaleRange(scale):
        return "out_of_scale_range", f"the layer is not shown at this scale (1:{scale:.0f})"
    temporal = layer.temporalProperties()
    if (
        settings.isTemporal()
        and temporal is not None
        and not temporal.isVisibleInTemporalRange(settings.temporalRange())
    ):
        return "out_of_temporal_range", "the layer is not shown in the time range of the map"
    elevation = layer.elevationProperties()
    z_range = settings.zRange()
    if not z_range.isInfinite() and elevation is not None:
        try:
            visible = elevation.isVisibleInZRange(z_range, layer)
        except TypeError:  # 古い QGIS は範囲だけを受ける
            visible = elevation.isVisibleInZRange(z_range)
        if not visible:
            return "out_of_elevation_range", "the layer is not shown in the z range of the map"
    return _nothing_in_extent(settings, layer)


def _nothing_in_extent(settings: Any, layer: Any) -> tuple[str, str] | None:
    """描く範囲に、そのレイヤのものが無いか。確かでなければ None。"""
    from qgis.core import QgsCoordinateTransform, QgsRasterLayer, QgsVectorLayer

    if isinstance(layer, QgsVectorLayer):
        if layer.providerType() not in _QUICK_VECTOR_PROVIDERS:
            return None
        if layer.featureCount() == 0:
            return "no_features", "the layer has no features"
    elif not isinstance(layer, QgsRasterLayer):
        return None
    extent = layer.extent()
    if extent.isNull():
        return None
    area = settings.visibleExtent()
    area.grow(settings.extentBuffer())
    try:
        # QGIS と同じく、描く範囲をレイヤの CRS に直して比べる（レイヤ全体の範囲は、
        # 出力の CRS の使える範囲を超えて、直せないことがある）
        area = QgsCoordinateTransform(
            settings.destinationCrs(), layer.crs(), settings.transformContext()
        ).transformBoundingBox(area)
    except Exception:  # noqa: BLE001 - QgsCsException。変換の失敗は描画エラーに出る
        return None
    if not area.isFinite() or area.intersects(extent):
        return None
    return "outside_extent", "the extent of the layer is outside the drawn extent"


def _render_and_save(
    settings: Any,
    output_path: str | None,
    dpi: float,
    overwrite: bool,
    *,
    requested: Sequence[str] | None = None,
) -> dict[str, Any]:
    from qgis.core import QgsMapRendererSequentialJob

    if output_path is None:
        # 固定名だと、同時に描いた別の QGIS の画像を読み違える
        output_path = os.path.join(
            tempfile.gettempdir(), f"qgis_render_map-{os.getpid()}-{uuid.uuid4().hex[:8]}.png"
        )
    skipped = skipped_layers(settings, requested=requested)
    started = time.perf_counter()
    job = QgsMapRendererSequentialJob(settings)
    job.start()
    job.waitForFinished()
    render_ms = (time.perf_counter() - started) * 1000.0

    image = job.renderedImage()
    dpm = dots_per_meter(dpi)
    image.setDotsPerMeterX(dpm)
    image.setDotsPerMeterY(dpm)
    try:
        with image_output.scratch_image(output_path) as scratch:
            if not image.save(scratch, "PNG"):
                return failure("image_not_saved", f"could not save the image to {output_path}")
            # 描いている間にできたファイルも上書きしない
            refused = image_output.check_output_path(output_path, overwrite)
            if refused is not None:
                return refused
            image_output.put_in_place(scratch, output_path)
    except OSError as e:
        return failure("image_not_saved", f"could not save the image to {output_path}: {e}")

    visible = settings.visibleExtent()
    crs = settings.destinationCrs()
    return {
        "success": True,
        "path": output_path,
        "width": image.width(),
        "height": image.height(),
        "dpi": dpi,
        "crs": crs.authid() or crs.toWkt(),
        "extent": {
            "xmin": visible.xMinimum(),
            "ymin": visible.yMinimum(),
            "xmax": visible.xMaximum(),
            "ymax": visible.yMaximum(),
        },
        "layers": [layer.id() for layer in settings.layers()],
        "render_ms": round(render_ms, 1),
        # データ元のエラーの文は、接続先の URL やパスワードを含むことがある
        "render_errors": [
            {"layer_id": e.layerID, "message": mask_secrets(e.message)} for e in job.errors()
        ],
        "skipped_layers": skipped,
    }
