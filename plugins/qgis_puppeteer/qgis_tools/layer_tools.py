"""QGIS レイヤー操作ツール群。

`QgsProject` / `QgsVectorLayer` に対する問い合わせ・選択・属性取得を
QGIS プラグインの handler として公開する。戻り値はプロトコル層
(`_coerce_leaf`) が QVariant / QDate 等を JSON 化直前に coerce する。
"""

from __future__ import annotations

from typing import Any

from qgis.core import (
    QgsDataSourceUri,
    QgsExpression,
    QgsFeatureRequest,
    QgsProject,
    QgsVectorLayer,
)
from qgis.gui import QgisInterface

from qgis_puppeteer.masking import mask_secrets

from . import queued

# QVariant（NULL フィールド）や QDate / QByteArray 等の Qt 型は
# `protocol._coerce_leaf` が JSON 化直前にまとめて coerce する。
# ここでは feature.attribute(...) の戻り値をそのまま辞書に入れてよい。


def find_layer(layer_name: str) -> tuple[Any, dict | None]:
    """レイヤ ID か名前でレイヤを探す。``(レイヤ, None)`` か ``(None, 失敗の dict)``。

    ID が一致すればそれを使う。名前が 2 つ以上のレイヤに当たれば、どれか 1 つを選ばず
    に ``layer_ambiguous`` で断る（``candidates`` の ID で選び直せる）。
    """
    project = QgsProject.instance()
    layer = project.mapLayer(layer_name)
    if layer is not None:
        return layer, None
    layers = project.mapLayersByName(layer_name)
    if not layers:
        return None, {"success": False, "error": f"Layer '{layer_name}' not found"}
    if len(layers) > 1:
        return None, {
            "success": False,
            "error": "layer_ambiguous",
            "message": (
                f"{len(layers)} layers are named '{layer_name}'; "
                "pass the layer_id of one of the candidates as layer_name"
            ),
            "candidates": [
                {"layer_id": found.id(), "layer_name": found.name()} for found in layers
            ],
        }
    return layers[0], None


def _public_source(layer: Any) -> str:
    """パスワードと API キーを除いたソース。会話や操作の記録に残るため。

    先に自分で伏せる（``removePassword`` は、空白を含むパスワードの後ろ半分を残す）。
    ``removePassword`` は ``QgsMapLayer.publicSource()`` の中身で、Oracle や ODBC の
    ``user/password@`` のような、名前の無い書き方も除く。
    """
    return QgsDataSourceUri.removePassword(mask_secrets(layer.source()))


def _invalid_expression(layer: Any, expression: str) -> dict | None:
    """選ぶ前に分かる式の誤り。無ければ None。

    ``selectByExpression`` は、式が間違っていても何も言わずに 0 件を選ぶ。地物ごとの値に
    よる誤り（数にできない文字など）は、ここでは分からない。
    """
    parsed = QgsExpression(expression)
    error: dict[str, Any] = {
        "success": False,
        "error": "invalid_expression",
        "expression": expression,
    }
    if parsed.hasParserError():
        return {**error, "message": parsed.parserErrorString()}
    if "aggregate" in parsed.referencedFunctions():
        # 中の列は別のレイヤのもの。どの列がどちらのものかは、外からは分からない
        return None
    fields = layer.fields()
    missing = sorted(
        name
        for name in parsed.referencedColumns()
        if name != QgsFeatureRequest.ALL_ATTRIBUTES and fields.lookupField(name) < 0
    )
    if missing:
        names = ", ".join(f'"{name}"' for name in missing)
        return {
            **error,
            "message": (
                f"the layer has no field {names}. Double quotes name a field; "
                "write a text value in single quotes"
            ),
            "fields": [field.name() for field in fields],
        }
    return None


def list_layers(iface: QgisInterface | None = None) -> dict:
    """Get list of all layers in the current project.

    Args:
        iface: QGIS interface instance (optional)

    Returns:
        Dictionary with layer information:
        - layers: List of layer dictionaries with name, type, source, etc.
        - count: Total number of layers
    """
    try:
        project = QgsProject.instance()
        layers_info = []

        for layer in project.mapLayers().values():
            layer_dict = {
                "name": layer.name(),
                "id": layer.id(),
                "type": (layer.type().name if hasattr(layer.type(), "name") else str(layer.type())),
                "valid": layer.isValid(),
            }

            # Add vector layer specific info
            if isinstance(layer, QgsVectorLayer):
                layer_dict.update(
                    {
                        "feature_count": layer.featureCount(),
                        "geometry_type": (
                            layer.geometryType().name
                            if hasattr(layer.geometryType(), "name")
                            else str(layer.geometryType())
                        ),
                        "crs": layer.crs().authid(),
                        "source": _public_source(layer),
                    }
                )

            layers_info.append(layer_dict)

        return {
            "success": True,
            "layers": layers_info,
            "count": len(layers_info),
        }

    except Exception as e:
        return {
            "success": False,
            "error": mask_secrets(str(e)),
        }


def get_layer_info(layer_name: str, iface: QgisInterface | None = None) -> dict:
    """Get detailed information about a specific layer.

    Args:
        layer_name: Name or ID of the layer
        iface: QGIS interface instance (optional)

    Returns:
        Dictionary with detailed layer information
    """
    try:
        layer, failure = find_layer(layer_name)
        if failure is not None:
            return failure

        info = {
            "success": True,
            "name": layer.name(),
            "id": layer.id(),
            "layer_id": layer.id(),
            "type": (layer.type().name if hasattr(layer.type(), "name") else str(layer.type())),
            "valid": layer.isValid(),
            "crs": layer.crs().authid() if hasattr(layer, "crs") else None,
            "extent": (
                {
                    "xmin": layer.extent().xMinimum(),
                    "ymin": layer.extent().yMinimum(),
                    "xmax": layer.extent().xMaximum(),
                    "ymax": layer.extent().yMaximum(),
                }
                if hasattr(layer, "extent")
                else None
            ),
        }

        # Add vector layer specific info
        if isinstance(layer, QgsVectorLayer):
            fields_info = []
            for field in layer.fields():
                fields_info.append(
                    {
                        "name": field.name(),
                        "type": field.typeName(),
                        "length": field.length(),
                    }
                )

            info.update(
                {
                    "feature_count": layer.featureCount(),
                    "geometry_type": (
                        layer.geometryType().name
                        if hasattr(layer.geometryType(), "name")
                        else str(layer.geometryType())
                    ),
                    "source": _public_source(layer),
                    "fields": fields_info,
                    "selected_count": layer.selectedFeatureCount(),
                }
            )

        return info

    except Exception as e:
        return {
            "success": False,
            "error": mask_secrets(str(e)),
        }


def select_features(
    layer_name: str,
    expression: str,
    iface: QgisInterface | None = None,
    *,
    wait: bool = True,
) -> dict:
    """Select features in a layer using an expression.

    Args:
        layer_name: Name or ID of the layer
        expression: QGIS expression to filter features
        iface: QGIS interface instance (optional)
        wait: False なら、選択を Qt のイベントループに積んですぐ返す（#21）。
            ``selectionChanged`` に結ばれた処理が ``exec()`` の確認を出す場合用。
            レイヤの有無と式の誤りはその場で確かめ、選択の中で出た例外は recent_exceptions
            に残る。``selected_count`` は返らない。

    Returns:
        Dictionary with selection results
    """
    try:
        layer, failure = find_layer(layer_name)
        if failure is not None:
            return failure

        if not isinstance(layer, QgsVectorLayer):
            return {
                "success": False,
                "error": f"Layer '{layer_name}' is not a vector layer",
            }

        invalid = _invalid_expression(layer, expression)
        if invalid is not None:
            return invalid

        if not wait:
            queued.run_later(
                lambda: layer.selectByExpression(expression),
                what="qgis_select_features",
                target=layer,
            )
            return {
                "success": True,
                "queued": True,
                "layer_name": layer.name(),
                "layer_id": layer.id(),
                "expression": expression,
            }

        # Select features
        layer.selectByExpression(expression)
        selected_count = layer.selectedFeatureCount()

        return {
            "success": True,
            "layer_name": layer.name(),
            "layer_id": layer.id(),
            "expression": expression,
            "selected_count": selected_count,
        }

    except Exception as e:
        return {
            "success": False,
            "error": mask_secrets(str(e)),
        }


def get_selected_features(
    layer_name: str,
    limit: int = 100,
    iface: QgisInterface | None = None,
) -> dict:
    """Get selected features from a layer.

    Args:
        layer_name: Name or ID of the layer
        limit: Maximum number of features to return (default: 100)
        iface: QGIS interface instance (optional)

    Returns:
        Dictionary with selected features
    """
    try:
        layer, failure = find_layer(layer_name)
        if failure is not None:
            return failure

        if not isinstance(layer, QgsVectorLayer):
            return {
                "success": False,
                "error": f"Layer '{layer_name}' is not a vector layer",
            }

        # Get selected features
        selected = layer.selectedFeatures()
        features_data = []

        for i, feature in enumerate(selected):
            if i >= limit:
                break

            feature_dict = {
                "id": feature.id(),
                "attributes": {
                    field.name(): feature.attribute(field.name()) for field in layer.fields()
                },
            }

            # Add geometry if available
            if feature.hasGeometry():
                geom = feature.geometry()
                feature_dict["geometry"] = {
                    "type": (
                        geom.type().name if hasattr(geom.type(), "name") else str(geom.type())
                    ),
                    "wkt": geom.asWkt(),
                }

            features_data.append(feature_dict)

        return {
            "success": True,
            "layer_name": layer.name(),
            "layer_id": layer.id(),
            "total_selected": len(selected),
            "returned_count": len(features_data),
            "limit": limit,
            "features": features_data,
        }

    except Exception as e:
        return {
            "success": False,
            "error": mask_secrets(str(e)),
        }
