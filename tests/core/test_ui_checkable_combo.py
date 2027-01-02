"""QGIS の ``QgsCheckableComboBox`` には ``select`` の人の道が無い（ADR-0007 D3）。

一覧に Return しても今の項目が変わるだけでチェックは変わらないので、黙って違うことを
せず ``no_user_path`` で断り、前提を入れるなら ``set_value`` を勧める。
``QgsCheckableComboBox`` は ``qgis.gui`` の部品で ``QgsApplication`` が要るので、
``tests._qgis_child.run_in_qgis`` で QGIS の Python の子プロセスの中で確かめる。
``qgis.core`` が無ければ全件 skip。
"""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("qgis.core")

from tests.core._qgis_child import run_in_qgis  # noqa: E402

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def results() -> dict[str, Any]:
    return run_in_qgis(
        """
from qgis.PyQt.QtWidgets import QWidget, QVBoxLayout
from qgis.gui import QgsCheckableComboBox
from qgis_puppeteer.qgis_tools.ui import select

host = QWidget()
host.setObjectName("host")
lay = QVBoxLayout(host)
combo = QgsCheckableComboBox(host)
combo.setObjectName("layers")
combo.addItems(["roads", "rivers"])
lay.addWidget(combo)
host.show()
_app.processEvents()

RESULT = {}
RESULT["select"] = select({"object_name": "layers", "root_object_name": "host"}, "rivers")
RESULT["checked"] = combo.checkedItems()
"""
    )


def test_a_checkable_combo_has_no_user_path(results: dict[str, Any]) -> None:
    assert results["select"]["error"] == "no_user_path"
    assert "set_value" in results["select"]["details"]["hint"]
    assert results["checked"] == []
