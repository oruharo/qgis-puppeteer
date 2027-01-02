"""`close_qgis` を本物の Qt / QGIS で確かめる（#16 で合意した閉じ方）。

- モーダルが ``exec()`` で開いていても、reject してからメインウィンドウを閉じる
- 編集中のレイヤと dirty なプロジェクトの変更は捨てる（保存の確認を出させない）
- ``reject()`` の中で確認を出し、Cancel なら閉じないダイアログでも、手順は
  回数の上限で終わる（止まらない。最後は呼び出し側が pid で止める）

QGIS の Python でしか走らない（`scripts/qt_tests.py`）。venv と CI では skip。
"""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("qgis.core")

from tests.core._qgis_child import run_in_qgis  # noqa: E402

pytestmark = pytest.mark.integration

_SETUP = """
import time
from qgis.core import QgsFeature, QgsProject, QgsVectorLayer
from qgis.PyQt.QtCore import QEventLoop, QTimer
from qgis.PyQt.QtWidgets import QDialog, QMainWindow, QMessageBox
from qgis_puppeteer.qgis_tools.app_tools import close_qgis

main = QMainWindow()
main.show()


class _Iface:
    def mainWindow(self):
        return main


def run_until(done, timeout_ms):
    loop = QEventLoop()
    poll = QTimer()
    poll.timeout.connect(lambda: done() and loop.quit())
    poll.start(20)
    QTimer.singleShot(timeout_ms, loop.quit)
    started = time.monotonic()
    loop.exec()
    poll.stop()
    return time.monotonic() - started
"""


def test_a_modal_dialog_and_unsaved_edits_do_not_stop_the_close() -> None:
    result: dict[str, Any] = run_in_qgis(
        _SETUP
        + """
layer = QgsVectorLayer("Point?field=n:integer", "edits", "memory")
QgsProject.instance().addMapLayer(layer)
layer.startEditing()
layer.addFeature(QgsFeature(layer.fields()))
features = []  # 一時レイヤなので、閉じる前にプロジェクトから消える
layer.afterRollBack.connect(lambda: features.append(layer.featureCount()))
QgsProject.instance().setDirty(True)

dlg = QDialog(main)
dlg.setObjectName("login")
QTimer.singleShot(0, dlg.exec)  # ホストのログイン画面のように exec() で出す
QTimer.singleShot(100, lambda: close_qgis(_Iface(), interval_ms=50))
took = run_until(lambda: not main.isVisible(), 5000)
RESULT = {
    "main_visible": main.isVisible(),
    "dialog_visible": dlg.isVisible(),
    "dialog_result": dlg.result(),
    "features": features,
    "layers": len(QgsProject.instance().mapLayers()),
    "dirty": QgsProject.instance().isDirty(),
    "took": took,
}
""",
        gui=True,
    )
    assert result["main_visible"] is False
    assert result["dialog_visible"] is False
    assert result["dialog_result"] == 0  # Rejected
    assert result["features"] == [0]  # ロールバックされた
    assert result["layers"] == 0
    assert result["dirty"] is False
    assert result["took"] < 3.0


def test_temporary_layers_and_running_tasks_do_not_ask() -> None:
    """一時レイヤの中身と、動いているタスクについての QGIS の確認を出させない。

    確認そのものは QGIS の画面の側にあるので、ここでは、それが見る状態を確かめる。
    """
    result: dict[str, Any] = run_in_qgis(
        _SETUP
        + """
from osgeo import gdal
from qgis.core import QgsApplication, QgsProcessingUtils, QgsRasterLayer, QgsTask
from qgis_puppeteer.qgis_tools.app_tools import discard_changes, drop_temporary_layers


class _Long(QgsTask):
    def run(self):
        while not self.isCanceled():
            time.sleep(0.01)
        return False


project = QgsProject.instance()
layer = QgsVectorLayer("Point?field=n:integer", "temporary", "memory")
layer.dataProvider().addFeature(QgsFeature(layer.fields()))
layer.startEditing()
raster = QgsProcessingUtils.generateTempFilename("t.tif")
data = gdal.GetDriverByName("GTiff").Create(raster, 4, 4, 1)
data.SetGeoTransform([0, 1, 0, 4, 0, -1])
del data
project.addMapLayers([layer, QgsRasterLayer(raster, "raster")])
names = len(project.mapLayers())
manager = QgsApplication.taskManager()
task = _Long("long")
manager.addTask(task)
run_until(lambda: False, 200)
before = manager.countActiveTasks()
discard_changes()
run_until(lambda: manager.countActiveTasks() == 0, 5000)
drop_temporary_layers()
RESULT = {
    "before": before,
    "after": manager.countActiveTasks(),
    "layers": [names, len(project.mapLayers())],
}
""",
        gui=True,
    )
    assert result == {"before": 1, "after": 0, "layers": [2, 0]}


def test_a_dialog_that_refuses_to_close_does_not_hang_the_procedure() -> None:
    """reject() の中で確認を出し、Cancel 扱いなら残るダイアログ（実在する作り）。"""
    result: dict[str, Any] = run_in_qgis(
        _SETUP
        + """
import logging

asked = []
gave_up = []


class _Catch(logging.Handler):
    def emit(self, record):
        if "gave up" in record.getMessage():
            gave_up.append(time.monotonic())


logging.getLogger("qgis_puppeteer.qgis_tools.app_tools").addHandler(_Catch())


class _Stubborn(QDialog):
    def reject(self):
        answer = QMessageBox.question(self, "unsaved", "discard?")
        asked.append(answer)
        if answer == QMessageBox.StandardButton.Yes:
            super().reject()


def finish():
    # ダイアログが閉じないので、入れ子のイベントループから戻ってこない。
    # 結果はここ（タイマーの中）で書いて終わる
    result = {
        "main_visible": main.isVisible(),
        "dialog_visible": dlg.isVisible(),
        "asked": len(asked),
        "gave_up": len(gave_up),
    }
    sys.stdout.write("@@RESULT@@" + json.dumps(result) + "\\n")
    sys.stdout.flush()
    os._exit(0)


dlg = _Stubborn(main)
QTimer.singleShot(0, dlg.exec)
QTimer.singleShot(100, lambda: close_qgis(_Iface(), interval_ms=30, max_rounds=10))
QTimer.singleShot(2000, finish)
run_until(lambda: False, 10000)
""",
        gui=True,
        timeout=60,
    )
    # 確認は reject（= Cancel）されるのでダイアログは残り、メインも閉じない。
    # 手順は上限で諦めて止まる（最後は呼び出し側が pid で止める）
    assert result["dialog_visible"] is True
    assert result["main_visible"] is True
    assert 1 <= result["asked"] <= 10
    assert result["gave_up"] == 1


def test_a_dialog_opened_while_layers_are_removed_is_closed() -> None:
    """一時レイヤを外した合図で、ホストのプラグインが窓を exec() で出しても止まらない。"""
    result: dict[str, Any] = run_in_qgis(
        _SETUP
        + """
project = QgsProject.instance()
project.addMapLayer(QgsVectorLayer("Point?field=n:integer", "temporary", "memory"))
asked = []


def ask(*_):
    dlg = QDialog(main)
    asked.append(dlg)
    dlg.exec()


project.layersRemoved.connect(ask)
close_qgis(_Iface(), interval_ms=50)
took = run_until(lambda: not main.isVisible(), 5000)
RESULT = {"asked": len(asked), "main_visible": main.isVisible(), "took": took}
""",
        gui=True,
    )
    assert (result["asked"], result["main_visible"]) == (1, False)
    assert result["took"] < 3.0
