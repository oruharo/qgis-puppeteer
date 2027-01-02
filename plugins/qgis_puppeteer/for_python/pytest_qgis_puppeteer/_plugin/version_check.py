"""QGIS の中のプラグインが、この pytest plugin と同じものかを確かめる。"""

from __future__ import annotations

import logging
import warnings
from pathlib import Path

from pytest_qgis_puppeteer.automation_client import E2EAutomationClient

logger = logging.getLogger(__name__)


class QgisPluginMismatchWarning(UserWarning):
    """QGIS のプラグインや Hub と、pytest 側の qgis-puppeteer が食い違っている（#17）。

    片側にしか入っていない修正は効かない。``-W error::pytest_qgis_puppeteer.
    QgisPluginMismatchWarning`` で失敗にもできる。
    """


def _warn_mismatch(message: str) -> None:
    logger.warning(message)
    warnings.warn(message, QgisPluginMismatchWarning, stacklevel=3)


def check_plugin_fingerprint(client: E2EAutomationClient, instance_id: str) -> None:
    """session の Hub・QGIS のプラグインと、pytest 側のライブラリを比べる（#17）。

    session の最初に 1 回。食い違っていれば `QgisPluginMismatchWarning` を出す
    （失敗にはしない）。

    1. Hub の版（``package_version``）が pytest 側と違う（dev モードで、ほかの
       QGIS が起こした Hub につないだときなど）
    2. Worker（プラグイン）の版が違う
    3. 版が同じで中身の指紋（``source_fingerprint``）が違う（dev のビルド同士）。
       旧プラグインは指紋を送らないので「分からない」と知らせる
    """
    import qgis_puppeteer
    from qgis_puppeteer._fingerprint import source_fingerprint

    here = Path(qgis_puppeteer.__file__).resolve().parent
    mine_version = qgis_puppeteer.__version__
    hub_version = client.hub_package_version
    if hub_version is not None and hub_version != mine_version:
        _warn_mismatch(
            f"The Hub runs qgis-puppeteer {hub_version}, but pytest's qgis-puppeteer is "
            f"{mine_version} ({here}). Use the same version on both sides."
        )
    try:
        info = next((i for i in client.list_instances() if i.instance_id == instance_id), None)
    except Exception:  # noqa: BLE001 - 確かめられなくてもテストは進める
        logger.debug("Could not read the plugin fingerprint", exc_info=True)
        return
    if info is None:
        return
    worker_version = getattr(info, "package_version", None)
    if worker_version is not None and worker_version != mine_version:
        _warn_mismatch(
            f"The QGIS Puppeteer plugin in QGIS is qgis-puppeteer {worker_version}, but "
            f"pytest's qgis-puppeteer is {mine_version} ({here}). Fixes on one side only "
            "do not take effect; install the plugin and pytest-qgis-puppeteer of the "
            "same version."
        )
        return
    mine = source_fingerprint()
    theirs = getattr(info, "source_fingerprint", None)
    if theirs == mine:
        logger.info("QGIS Puppeteer plugin matches pytest's qgis-puppeteer (%s)", mine)
        return
    if theirs is None:
        message = (
            "The QGIS Puppeteer plugin in QGIS is older than the version check, so it "
            f"cannot be compared with pytest's qgis-puppeteer ({mine}, {here}). "
            "Install the plugin from the same commit."
        )
    else:
        message = (
            f"The QGIS Puppeteer plugin in QGIS ({theirs}) differs from pytest's "
            f"qgis-puppeteer ({mine}, {here}). Fixes on one side only do not take "
            "effect; install the plugin and pin pytest-qgis-puppeteer to the same commit."
        )
    _warn_mismatch(message)
