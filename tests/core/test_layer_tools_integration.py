"""`layer_tools` の戻り値を、本物のレイヤで確かめる。

QGIS の Python でしか走らない（`scripts/qt_tests.py`）。venv と CI では skip。
"""

from __future__ import annotations

import pytest

pytest.importorskip("qgis.core")

from tests.core._qgis_child import run_in_qgis  # noqa: E402

pytestmark = pytest.mark.integration


def test_selected_features_have_the_same_values_on_every_qgis() -> None:
    """日付は ISO 形式。``str()`` だと PyQt の名前が入り、QGIS 3 と 4 で変わる。"""
    result = run_in_qgis(
        """
import json
from qgis.core import QgsFeature, QgsProject, QgsVectorLayer
from qgis.PyQt.QtCore import QDate, QDateTime, QTime
from qgis_puppeteer.protocol import Response, encode_message
from qgis_puppeteer.qgis_tools.layer_tools import get_selected_features

layer = QgsVectorLayer(
    "None?field=d:date&field=t:time&field=dt:datetime&field=none:date&field=v:double",
    "L",
    "memory",
)
feature = QgsFeature(layer.fields())
feature.setAttributes(
    [QDate(2026, 1, 2), QTime(3, 4, 5), QDateTime(QDate(2026, 1, 2), QTime(3, 4, 5)), None, 0.5]
)
layer.dataProvider().addFeatures([feature])
QgsProject.instance().addMapLayer(layer)
layer.selectAll()
sent = encode_message(Response(id="1", ok=True, result=get_selected_features("L")))
RESULT = json.loads(sent)["result"]["features"][0]["attributes"]
""",
    )
    assert result == {
        "d": "2026-01-02",
        "t": "03:04:05",
        "dt": "2026-01-02T03:04:05",
        "none": None,
        "v": 0.5,
    }
