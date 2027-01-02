"""レイヤの探し方・ソースの伏せ方・式の確かめ（QGIS は代役）。"""

from __future__ import annotations

from collections.abc import Iterator
from types import ModuleType
from typing import Any

import pytest

from tests.core._fake_qgis import fake_qgis

ALL = "#!allattributes!#"


class _Enum:
    name = "Vector"


class _Field:
    def __init__(self, name: str) -> None:
        self._name = name

    def name(self) -> str:
        return self._name

    def typeName(self) -> str:  # noqa: N802
        return "String"

    def length(self) -> int:
        return 0


class _Fields(list):
    def lookupField(self, name: str) -> int:  # noqa: N802
        names = [field.name().lower() for field in self]
        return names.index(name.lower()) if name.lower() in names else -1


class _Any:
    """呼んでも属性を読んでも数 0 になる、見ない値の代役（CRS と範囲）。"""

    def __getattr__(self, _name: str) -> Any:
        return lambda: 0


class _Layer:
    def __init__(self, layer_id: str, name: str, source: str = "") -> None:
        self._id, self._name, self._source = layer_id, name, source
        self.selected_with: list[str] = []

    def id(self) -> str:
        return self._id

    def name(self) -> str:
        return self._name

    def source(self) -> str:
        return self._source

    def type(self) -> Any:
        return _Enum

    geometryType = type  # noqa: N815

    def isValid(self) -> bool:  # noqa: N802
        return True

    def featureCount(self) -> int:  # noqa: N802
        return 3

    selectedFeatureCount = featureCount  # noqa: N815

    def crs(self) -> Any:
        return _Any()

    extent = crs

    def fields(self) -> _Fields:
        return _Fields([_Field("Name"), _Field("code")])

    def selectByExpression(self, expression: str) -> None:  # noqa: N802
        self.selected_with.append(expression)

    def selectedFeatures(self) -> list:  # noqa: N802
        return []


class _Project:
    layers: dict[str, _Layer] = {}

    @classmethod
    def instance(cls) -> type[_Project]:
        return cls

    @classmethod
    def mapLayer(cls, layer_id: str) -> _Layer | None:  # noqa: N802
        return cls.layers.get(layer_id)

    @classmethod
    def mapLayers(cls) -> dict[str, _Layer]:  # noqa: N802
        return cls.layers

    @classmethod
    def mapLayersByName(cls, name: str) -> list[_Layer]:  # noqa: N802
        return [layer for layer in cls.layers.values() if layer.name() == name]


class _Expression:
    """``"名前"`` を項目とみなすだけの式。``(`` で始まれば構文の誤り。"""

    def __init__(self, text: str) -> None:
        self.text = text

    def hasParserError(self) -> bool:  # noqa: N802
        return self.text.startswith("(")

    def parserErrorString(self) -> str:  # noqa: N802
        return "syntax error, unexpected end of file"

    def referencedColumns(self) -> set[str]:  # noqa: N802
        if "attribute(" in self.text:
            return {ALL}
        return set(self.text.split('"')[1::2])

    def referencedFunctions(self) -> set[str]:  # noqa: N802
        return {"aggregate"} if "aggregate(" in self.text else set()


class _Request:
    ALL_ATTRIBUTES = ALL


class _Uri:
    @staticmethod
    def removePassword(uri: str) -> str:  # noqa: N802
        return uri.replace(" password=***", "")


@pytest.fixture
def tools() -> Iterator[ModuleType]:
    queued: list[Any] = []
    core = {
        "QgsProject": _Project,
        "QgsVectorLayer": _Layer,
        "QgsExpression": _Expression,
        "QgsFeatureRequest": _Request,
        "QgsDataSourceUri": _Uri,
    }
    fakes = {
        "qgis.core": core,
        "queued": {"run_later": lambda fn, **_: queued.append(fn), "calls": queued},
    }
    _Project.layers = {
        layer.id(): layer
        for layer in (
            _Layer("roads_1", "roads", "dbname='gis' password='S3cret' key='id'"),
            _Layer("dup_1", "dup"),
            _Layer("dup_2", "dup"),
            # 名前が、ほかのレイヤの ID と同じ
            _Layer("other", "roads_1", "url=https://e.com?apikey=S3cret&zmax=1"),
        )
    }
    with fake_qgis(fakes) as load:
        yield load("layer_tools")


def _call(tools: ModuleType, name: str, layer_name: str) -> dict:
    if name == "select_features":
        return tools.select_features(layer_name, "1")
    return getattr(tools, name)(layer_name)


TOOLS = ["get_layer_info", "select_features", "get_selected_features"]


@pytest.mark.parametrize("name", TOOLS)
def test_a_name_that_two_layers_share_is_refused(tools: ModuleType, name: str) -> None:
    result = _call(tools, name, "dup")
    assert result["success"] is False
    assert result["error"] == "layer_ambiguous"
    assert result["details"]["candidates"] == [
        {"layer_id": "dup_1", "layer_name": "dup"},
        {"layer_id": "dup_2", "layer_name": "dup"},
    ]
    assert not any(layer.selected_with for layer in _Project.layers.values())


@pytest.mark.parametrize("name", TOOLS)
def test_an_id_chooses_one_of_them(tools: ModuleType, name: str) -> None:
    result = _call(tools, name, "dup_2")
    assert result["success"] is True, result
    assert result["layer_id"] == "dup_2"
    assert result.get("layer_name", "dup") == "dup"


def test_an_id_comes_before_a_name(tools: ModuleType) -> None:
    assert tools.get_layer_info("roads_1")["layer_id"] == "roads_1"
    assert tools.get_layer_info("roads")["layer_id"] == "roads_1"
    assert tools.get_layer_info("nothing")["error"] == "layer_not_found"


def test_the_source_has_no_password_or_key(tools: ModuleType) -> None:
    listed = tools.list_layers()
    assert listed["success"] is True, listed
    assert "S3cret" not in str(listed)
    assert listed["layers"][0]["source"] == "dbname='gis' key='id'"
    assert "S3cret" not in str(tools.get_layer_info("roads"))


@pytest.mark.parametrize("wait", [True, False])
@pytest.mark.parametrize(
    ("expression", "expected"),
    [("(1", "syntax error"), ('"Name" = \'a\' AND "Tokyo" = 1', '"Tokyo"')],
)
def test_a_wrong_expression_is_refused_before_selecting(
    tools: ModuleType, wait: bool, expression: str, expected: str
) -> None:
    result = tools.select_features("roads", expression, wait=wait)
    assert result["success"] is False
    assert result["error"] == "invalid_expression"
    assert expected in result["message"]
    assert _Project.layers["roads_1"].selected_with == []
    assert tools.queued.calls == []


@pytest.mark.parametrize(
    "expression",
    ["\"name\" = 'a'", "attribute('x') = 1", "$id = 1", "aggregate('L', 'sum', \"other\") = 1"],
)
def test_a_right_expression_selects(tools: ModuleType, expression: str) -> None:
    result = tools.select_features("roads", expression)
    assert result["success"] is True, result
    assert _Project.layers["roads_1"].selected_with == [expression]


@pytest.mark.parametrize("name", ["list_layers", *TOOLS])
def test_an_error_has_no_password(
    tools: ModuleType, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """プロバイダの例外の文は、接続の文字列を含むことがある。"""

    def broken(*_: Any) -> Any:
        raise RuntimeError("could not connect: host=db password='S3cret' key='id'")

    monkeypatch.setattr(_Project, "mapLayers", broken)
    monkeypatch.setattr(_Project, "mapLayer", broken)
    result = tools.list_layers() if name == "list_layers" else _call(tools, name, "roads")
    assert result["success"] is False
    assert result["message"] == "could not connect: host=db password=*** key='id'"
