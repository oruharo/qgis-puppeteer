"""部品の要約を付けた、失敗の結果。"""

from __future__ import annotations

from typing import Any

from qgis_puppeteer.qgis_tools.ui.widget import widget_summary


def failed_on(widget: Any, error: str, message: str) -> dict:
    return {
        "success": False,
        "error": error,
        "message": message,
        "widget": widget_summary(widget),
    }


def out_of_range(widget: Any, value: int, count: int) -> dict:
    return {
        "success": False,
        "error": "index_out_of_range",
        "value": value,
        "count": count,
        "widget": widget_summary(widget),
    }


def not_found_result(error: str, widget: Any, value: Any, available: list[str]) -> dict:
    return {
        "success": False,
        "error": error,
        "value": value,
        "available": available,
        "widget": widget_summary(widget),
    }


def only_item(widget: Any, value: Any, texts: list[str], not_found: str) -> tuple[int, dict | None]:
    """コンボの項目・タブのうち、文字が ``value`` の 1 つの番号（完全一致）。

    無ければ ``not_found``、2 つ以上なら番号付きの候補を付けた ``item_ambiguous``
    （黙って 1 つ目を選ばない）。失敗のときの番号は -1。
    """
    hits = [i for i, text in enumerate(texts) if text == str(value)]
    if len(hits) == 1:
        return hits[0], None
    if not hits:
        return -1, not_found_result(not_found, widget, value, texts)
    return -1, {
        "success": False,
        "error": "item_ambiguous",
        "value": value,
        "candidates": [{"index": i, "text": texts[i]} for i in hits],
        "hint": "use the item number",
        "widget": widget_summary(widget),
    }


def invalid_result(widget: Any, value: Any, expected_form: str) -> dict:
    return {
        "success": False,
        "error": "invalid_value",
        "value": value,
        "expected_form": expected_form,
        "widget": widget_summary(widget),
    }
