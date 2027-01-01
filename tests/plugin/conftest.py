"""QGIS プラグインのフォルダ（`plugins/qgis_puppeteer/`）のテスト設定。"""

from __future__ import annotations

from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[2] / "plugins" / "qgis_puppeteer"
