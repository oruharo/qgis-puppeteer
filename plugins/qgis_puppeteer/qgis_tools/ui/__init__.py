"""QGIS の画面の部品を、調べて操作する。

ほかのモジュールが使うのは、ここに並べた名前だけ。中のモジュールは、上のものが下のものを使う
（``tests/core/test_layers.py`` が確かめる）：

- ``values``（値を入れる命令の入口） / ``by_hand``（人と同じ道） / ``set_api``（Qt の setter）
- ``reading``（行を読む） / ``press`` / ``window`` / ``inspect_widget``（状態と値を読む） /
  ``state``（操作できる状態か）
- ``snapshot`` / ``rows`` / ``find``（selector で探す）
- ``failures``（失敗の結果） / ``describe``（部品の要約） / ``widget``（1 つの部品）
- ``convert``（値の直し方）
"""

from __future__ import annotations

from qgis_puppeteer.qgis_tools.ui.convert import is_index
from qgis_puppeteer.qgis_tools.ui.describe import qt_record
from qgis_puppeteer.qgis_tools.ui.find import find_widget, is_not_covered_by_modal
from qgis_puppeteer.qgis_tools.ui.inspect_widget import inspect_widget
from qgis_puppeteer.qgis_tools.ui.press import activate_menu_action, click_widget, reveal
from qgis_puppeteer.qgis_tools.ui.reading import read_rows
from qgis_puppeteer.qgis_tools.ui.snapshot import snapshot_ui
from qgis_puppeteer.qgis_tools.ui.state import (
    blocked_result,
    covered_point,
    resolve_actionable_widget,
)
from qgis_puppeteer.qgis_tools.ui.values import blur, check, fill, select, set_value, uncheck
from qgis_puppeteer.qgis_tools.ui.widget import (
    is_secret_widget,
    remember_secret_fields,
    widget_summary,
)
from qgis_puppeteer.qgis_tools.ui.window import (
    WidgetGone,
    WindowActivationUnavailable,
    activate_window,
    close_widget,
    focus_like_a_click,
)

__all__ = [
    "WidgetGone",
    "WindowActivationUnavailable",
    "activate_menu_action",
    "activate_window",
    "blocked_result",
    "blur",
    "check",
    "click_widget",
    "close_widget",
    "covered_point",
    "fill",
    "find_widget",
    "focus_like_a_click",
    "inspect_widget",
    "is_index",
    "is_not_covered_by_modal",
    "is_secret_widget",
    "qt_record",
    "read_rows",
    "remember_secret_fields",
    "resolve_actionable_widget",
    "reveal",
    "select",
    "set_value",
    "snapshot_ui",
    "uncheck",
    "widget_summary",
]
