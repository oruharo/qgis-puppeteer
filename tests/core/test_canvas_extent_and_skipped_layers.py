"""キャンバスの範囲の読み直しと、描かれなかったレイヤの知らせ（QGIS は代役）。

本物の QGIS での動きは ``test_screenshot_tools_integration.py`` と
``test_render_tools_integration.py``。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from tests.core._fake_qgis import fake_qgis


class _Rect:
    def __init__(self, *sides: float) -> None:
        self.sides = list(sides)

    def xMinimum(self) -> float:  # noqa: N802
        return self.sides[0]

    def yMinimum(self) -> float:  # noqa: N802
        return self.sides[1]

    def xMaximum(self) -> float:  # noqa: N802
        return self.sides[2]

    def yMaximum(self) -> float:  # noqa: N802
        return self.sides[3]

    def width(self) -> float:
        return self.sides[2] - self.sides[0]

    def height(self) -> float:
        return self.sides[3] - self.sides[1]

    def center(self) -> Any:
        return SimpleNamespace(x=lambda: 0.0, y=lambda: 0.0)

    def isNull(self) -> bool:  # noqa: N802
        return not any(self.sides)

    def isFinite(self) -> bool:  # noqa: N802
        return True

    def grow(self, by: float) -> None:
        a, b, c, d = self.sides
        self.sides = [a - by, b - by, c + by, d + by]

    def intersects(self, other: _Rect) -> bool:
        a, b = self.sides, other.sides
        return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


class _Canvas:
    """頼んだ範囲を、横に 2 倍に広げて映すキャンバス。"""

    def __init__(self) -> None:
        self.rect = _Rect(0, 0, 1, 1)
        self.set: list[list[float]] = []

    def setExtent(self, rect: _Rect) -> None:  # noqa: N802
        self.set.append(rect.sides)
        a, b, c, d = rect.sides
        self.rect = _Rect(a - (c - a) / 2, b, c + (c - a) / 2, d)

    def extent(self) -> _Rect:
        return self.rect

    def refresh(self) -> None:
        pass

    def mapSettings(self) -> Any:  # noqa: N802
        crs = SimpleNamespace(authid=lambda: "EPSG:6677", toWkt=lambda: "")
        return SimpleNamespace(destinationCrs=lambda: crs)


@pytest.fixture
def canvas() -> Iterator[Any]:
    c = _Canvas()
    queued: list[Any] = []
    fakes = {
        "qgis.core": {"QgsRectangle": _Rect},
        "queued": {"run_later": lambda fn, **_: queued.append(fn)},
    }
    iface = SimpleNamespace(mapCanvas=lambda: c)
    with fake_qgis(fakes) as load:
        tools = load("screenshot_tools")
        yield SimpleNamespace(
            canvas=c,
            queued=queued,
            set=lambda *a, **k: tools.set_canvas_extent(*a, iface, **k),
            get=lambda: tools.get_canvas_extent(iface),
        )


class TestSetCanvasExtent:
    def test_the_result_is_what_the_canvas_shows(self, canvas: Any) -> None:
        result = canvas.set(0, 0, 10, 10)
        assert result["extent"] == {"xmin": -5, "ymin": 0, "xmax": 15, "ymax": 10}
        assert result["requested_extent"] == {"xmin": 0, "ymin": 0, "xmax": 10, "ymax": 10}
        assert result["crs"] == "EPSG:6677"
        shown = canvas.get()
        assert {k: shown[k] for k in result["extent"]} == result["extent"]
        assert shown["crs"] == "EPSG:6677"

    def test_wait_false_does_not_claim_an_extent(self, canvas: Any) -> None:
        result = canvas.set(0, 0, 10, 10, wait=False)
        assert result["queued"] is True
        assert "extent" not in result
        assert result["requested_extent"]["xmax"] == 10
        assert canvas.canvas.set == []
        canvas.queued[0]()
        assert canvas.canvas.set == [[0, 0, 10, 10]]

    @pytest.mark.parametrize("wait", [True, False])
    @pytest.mark.parametrize(
        "extent",
        [
            (0, 0, 0, 0),
            (5, 0, 5, 10),
            (0, 5, 10, 5),
            (float("nan"), 0, 1, 1),
            (0, 0, float("inf"), 1),
            ("0", 0, 1, 1),
            (None, 0, 1, 1),
            (True, 0, 2, 1),
        ],
    )
    def test_an_extent_that_cannot_be_shown_is_refused(
        self, canvas: Any, extent: tuple, wait: bool
    ) -> None:
        result = canvas.set(*extent, wait=wait)
        assert (result["success"], result["error"]) == (False, "invalid_argument")
        assert (canvas.canvas.set, canvas.queued) == ([], [])


class _Properties:
    def __init__(self, visible: bool) -> None:
        self.visible = visible

    def isVisibleInTemporalRange(self, _range: Any) -> bool:  # noqa: N802
        return self.visible

    def isVisibleInZRange(self, _range: Any) -> bool:  # noqa: N802 - 3.34 は範囲だけ
        return self.visible


class _NewProperties(_Properties):
    def isVisibleInZRange(self, _range: Any, layer: Any = None) -> bool:  # noqa: N802
        assert layer is not None
        return self.visible


class _Layer:
    def __init__(self, name: str, **state: Any) -> None:
        self.name = name
        self.state = {
            "valid": True,
            "scale": True,
            "temporal": None,
            "elevation": None,
            "extent": (0, 0, 10, 10),
            "count": 3,
            "provider": "ogr",
            **state,
        }

    def id(self) -> str:
        return self.name

    def isValid(self) -> bool:  # noqa: N802
        return self.state["valid"]

    def isInScaleRange(self, _scale: float) -> bool:  # noqa: N802
        return self.state["scale"]

    def temporalProperties(self) -> Any:  # noqa: N802
        return self.state["temporal"]

    def elevationProperties(self) -> Any:  # noqa: N802
        return self.state["elevation"]

    def crs(self) -> str:
        return "layer"

    def providerType(self) -> str:  # noqa: N802
        return self.state["provider"]

    def featureCount(self) -> int:  # noqa: N802
        return self.state["count"]

    def extent(self) -> _Rect:
        if self.state["provider"] != "ogr":
            pytest.fail("遅いデータ元に範囲を聞かない")  # assert だと、調べる側が受け止める
        return _Rect(*self.state["extent"])


class _Raster(_Layer):
    pass


class _Other(_Layer):
    pass


class _Vector(_Layer):
    pass


class _Transform:
    broken = False

    def __init__(self, *_args: Any) -> None:
        pass

    def transformBoundingBox(self, rect: _Rect) -> _Rect:  # noqa: N802
        if self.broken:
            raise RuntimeError("cannot transform")
        return rect


def _settings(layers: list[Any], **state: Any) -> Any:
    return SimpleNamespace(
        layers=lambda: layers,
        hasValidSettings=lambda: state.get("valid", True),
        scale=lambda: 5000.0,
        isTemporal=lambda: state.get("temporal", False),
        temporalRange=lambda: "range",
        zRange=lambda: SimpleNamespace(isInfinite=lambda: not state.get("z", False)),
        visibleExtent=lambda: _Rect(20, 20, 30, 30) if state.get("away") else _Rect(5, 5, 9, 9),
        extentBuffer=lambda: state.get("buffer", 0.0),
        destinationCrs=lambda: "map",
        transformContext=lambda: None,
    )


@pytest.fixture
def skipped(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setattr(_Transform, "broken", False)
    shown: list[Any] = []
    project = SimpleNamespace(
        mapLayer=lambda layer_id: {
            "table": _Vector("table"),
            "gone": _Vector("gone", valid=False),
        }.get(layer_id),
        layerTreeRoot=lambda: SimpleNamespace(checkedLayers=lambda: shown),
    )
    fakes = {
        "qgis.core": {
            "QgsVectorLayer": _Vector,
            "QgsRasterLayer": _Raster,
            "QgsCoordinateTransform": _Transform,
            "QgsProject": SimpleNamespace(instance=lambda: project),
        }
    }
    with fake_qgis(fakes) as load:
        tools = load("render_tools")

        def reasons(layers: list[Any], requested: Any = None, **state: Any) -> dict[str, str]:
            shown[:] = state.pop("shown", [])
            found = tools.skipped_layers(_settings(layers, **state), requested=requested)
            assert all(set(entry) == {"layer_id", "reason", "message"} for entry in found)
            return {entry["layer_id"]: entry["reason"] for entry in found}

        yield reasons


class TestSkippedLayers:
    def test_layers_that_are_drawn_are_not_listed(self, skipped: Any) -> None:
        assert skipped([_Vector("v"), _Raster("r"), _Other("o")], ["v", "r", "o"]) == {}

    def test_broken_and_out_of_scale(self, skipped: Any) -> None:
        layers = [_Vector("broken", valid=False), _Raster("far", scale=False), _Vector("ok")]
        assert skipped(layers) == {"broken": "invalid_layer", "far": "out_of_scale_range"}

    def test_a_layer_that_cannot_be_checked_does_not_fail_the_picture(self, skipped: Any) -> None:
        class _Odd(_Vector):
            def isInScaleRange(self, scale: float) -> bool:  # noqa: N802
                raise RuntimeError("cannot tell")

        assert skipped([_Odd("odd"), _Vector("broken", valid=False)]) == {"broken": "invalid_layer"}

    def test_time_and_height_only_when_the_map_has_a_range(self, skipped: Any) -> None:
        layers = [
            _Raster("t", temporal=_Properties(False)),
            _Raster("old", elevation=_Properties(False)),
            _Raster("new", elevation=_NewProperties(False)),
            _Raster("shown", temporal=_Properties(True), elevation=_NewProperties(True)),
        ]
        assert skipped(layers) == {}
        assert skipped(layers, temporal=True, z=True) == {
            "t": "out_of_temporal_range",
            "old": "out_of_elevation_range",
            "new": "out_of_elevation_range",
        }

    def test_nothing_in_the_drawn_extent(self, skipped: Any) -> None:
        layers = [
            _Vector("away"),
            _Raster("raster"),
            _Vector("empty", count=0),
            _Vector("database", provider="postgres", count=0),
            _Other("annotation"),
            _Vector("unknown", extent=(0, 0, 0, 0)),
        ]
        expected = {"away": "outside_extent", "raster": "outside_extent", "empty": "no_features"}
        assert skipped(layers, away=True) == expected
        assert skipped(layers, away=True, buffer=15.0) == {"empty": "no_features"}

    def test_a_failed_transform_claims_nothing(
        self, skipped: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(_Transform, "broken", True)
        assert skipped([_Vector("v")], away=True) == {}

    def test_a_table_that_was_asked_for(self, skipped: Any) -> None:
        assert skipped([_Vector("v")], ["v", "table", "gone"]) == {
            "table": "no_geometry",
            "gone": "invalid_layer",
        }

    def test_broken_layers_that_the_map_left_out_are_found_in_the_layer_tree(
        self, skipped: Any
    ) -> None:
        shown = [_Vector("v"), _Vector("gone", valid=False), _Vector("table")]
        assert skipped([_Vector("v")], shown=shown) == {"gone": "invalid_layer"}

    def test_settings_that_cannot_draw_yet(self, skipped: Any) -> None:
        assert skipped([_Vector("v", scale=False)], valid=False) == {}


def test_render_errors_do_not_carry_passwords(tmp_path: Path) -> None:
    error = SimpleNamespace(
        layerID="roads", message="connection to host=db user=me password=hunter2 failed"
    )
    job = MagicMock()
    job.errors.return_value = [error]
    fakes = {"qgis.core": {"QgsMapRendererSequentialJob": lambda _settings: job}}
    settings = MagicMock()
    settings.layers.return_value = []
    with fake_qgis(fakes) as load:
        tools = load("render_tools")
        job.renderedImage().save = lambda path, _format: bool(Path(path).write_bytes(b"png"))
        out = str(tmp_path / "map.png")
        result = tools._render_and_save(settings, out, 96.0, False)
    assert result["success"] is True
    assert result["render_errors"][0]["layer_id"] == "roads"
    assert "hunter2" not in result["render_errors"][0]["message"]
    assert result["skipped_layers"] == []
