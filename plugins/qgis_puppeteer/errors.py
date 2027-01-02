"""コマンドが失敗したときの形と、コードの一覧（ADR-0009 D3）。Qt 非依存。

```json
{"success": false, "error": "layer_not_found", "message": "...", "details": {}}
```

失敗は :func:`failure` だけで作る。コードは :data:`ERRORS` にあるものだけ。Hub と Worker の
間の失敗（QGIS が居ない、時間切れ、実行中の想定外の例外など）は別で、
``protocol.ErrorCode`` にある。

``success: false`` でも失敗でない結果が 2 つある。実行の許可を待っている
（``requires_confirmation``）と、取りやめた（``cancelled``）。頼まれたとおりの答えなので、
``error`` を持たない。
"""

from __future__ import annotations

from typing import Any, NamedTuple

from qgis_puppeteer.masking import mask_secrets


class _Meaning(NamedTuple):
    message: str
    """場所ごとの文が無いときに使う文。"""
    passes: bool = False
    """待てば直ることがあるか（:data:`RETRYABLE_ERRORS`）。"""


ERRORS: dict[str, _Meaning] = {
    # 引数
    "invalid_argument": _Meaning("an argument has a value that cannot be used"),
    "invalid_selector": _Meaning("the selector is written wrongly"),
    "invalid_value": _Meaning("the value does not have the form this widget takes"),
    "invalid_expression": _Meaning("the expression cannot be used"),
    # 部品を探す
    "widget_not_found": _Meaning("no widget matches the selector"),
    "selector_ambiguous": _Meaning(
        "the selector, or the parent or window it names, matches several widgets"
    ),
    # 操作の前に断る
    "widget_not_visible": _Meaning("the widget is not shown", passes=True),
    "widget_covered": _Meaning("a modal dialog is open over the widget", passes=True),
    "point_covered": _Meaning("another widget is on top of the point", passes=True),
    "widget_disabled": _Meaning("the widget is disabled", passes=True),
    "widget_readonly": _Meaning("the widget is read-only", passes=True),
    "wrong_method": _Meaning("this operation does not fit the widget"),
    "unsupported_widget_type": _Meaning("this operation does not support this kind of widget"),
    "widget_not_clickable": _Meaning("the widget cannot be clicked"),
    "widget_not_closable": _Meaning("the widget is not in a window that can be closed"),
    "widget_gone": _Meaning("the widget was deleted"),
    "no_focus_widget": _Meaning("no widget has the keyboard focus"),
    # 表・ツリー・リスト・コンボ・タブの項目
    "not_an_item_view": _Meaning("the widget is not a table, tree or list"),
    "cell_needs_a_view": _Meaning("cell works only on tables, trees and lists"),
    "no_model": _Meaning("the table, tree or list has no model"),
    "index_out_of_range": _Meaning("there is no item with this number"),
    "row_not_found": _Meaning("no row has this text"),
    "row_ambiguous": _Meaning("several rows have this text"),
    "row_hidden": _Meaning("the row is hidden", passes=True),
    "row_collapsed": _Meaning("the row is inside a collapsed row"),
    "row_gone": _Meaning("the row was removed"),
    "column_not_found": _Meaning("no column has this name"),
    "column_ambiguous": _Meaning("several columns have this name"),
    "column_hidden": _Meaning("the column is hidden"),
    "no_visible_column": _Meaning("every column of the view is hidden"),
    "cell_disabled": _Meaning("the item is disabled", passes=True),
    "cell_not_checkable": _Meaning("a person cannot check this item"),
    "item_ambiguous": _Meaning("several items have this text"),
    "item_disabled": _Meaning("the item is disabled", passes=True),
    "item_hidden": _Meaning("the item is hidden", passes=True),
    "combo_item_not_found": _Meaning("the combo box has no item with this text"),
    "list_item_not_found": _Meaning("the list has no item with this text"),
    "tab_not_found": _Meaning("there is no tab with this name"),
    # 押す・値を入れる
    "click_missed": _Meaning("the click would not hit the widget"),
    "no_item_at_point": _Meaning("there is no item at the point"),
    "menu_not_opened": _Meaning("the menu did not open"),
    "no_user_path": _Meaning("a person cannot enter this value here"),
    "user_path_failed": _Meaning("the widget did not react as it does to a person"),
    "input_not_acceptable": _Meaning("the field does not accept its input yet"),
    "set_value_failed": _Meaning("setting the value raised an exception"),
    "value_not_applied": _Meaning("the widget does not hold the requested value"),
    # 確認の窓への自動の答え
    "dialog_handler_not_found": _Meaning("no dialog handler has this name"),
    "dialog_button_not_found": _Meaning("the dialog has no button with this text"),
    "dialog_button_ambiguous": _Meaning("several buttons of the dialog have this text"),
    "menu_item_not_found": _Meaning("the menu has no item with this text"),
    # 地図・レイヤ
    "canvas_not_found": _Meaning("there is no map canvas"),
    "canvas_not_ready": _Meaning("the map canvas is not shown, or has no size"),
    "not_a_map_canvas": _Meaning("the widget is not a map canvas"),
    "point_outside_canvas": _Meaning("the point is outside the map canvas"),
    "transform_failed": _Meaning("the point cannot be converted to the CRS of the map"),
    "layer_not_found": _Meaning("there is no such layer"),
    "layer_ambiguous": _Meaning("several layers have this name"),
    "not_a_vector_layer": _Meaning("the layer is not a vector layer"),
    "no_layers": _Meaning("the project has no layers"),
    # 画像
    "file_exists": _Meaning("the file already exists"),
    "image_not_saved": _Meaning("the image was not written"),
    # テスト用
    "spy_not_found": _Meaning("there is no signal spy with this id"),
    # 実行したコード
    "python_error": _Meaning("the code raised an exception"),
    # QGIS の API が例外を上げた（コマンドの作りが想定していない失敗）
    "command_failed": _Meaning("QGIS raised an exception"),
}

RETRYABLE_ERRORS: frozenset[str] = frozenset(c for c, meaning in ERRORS.items() if meaning.passes)
"""操作が断られた理由のうち、待てば直るもの（ADR-0007 D2.5）。

見えない・モーダルに覆われている・押す点に別の部品が重なっている・無効・読み取り専用、
と、行が隠れている・セルが無効。ほとんどは操作の前に断るので、何も変わっていない。
Locator はこの理由なら時間切れまで試し直す。ただし、打っている途中でモーダルが開いた
（``keys_sent`` 付き）など、途中まで実行してから断られたものは試し直さない。
"""


def failure(error: str, message: str | None = None, /, **details: Any) -> dict[str, Any]:
    """失敗の結果を作る。``message`` を省くと、コードの文（:data:`ERRORS`）。"""
    meaning = ERRORS[error]
    return {
        "success": False,
        "error": error,
        "message": message or meaning.message,
        "details": details,
    }


def add_details(failed: dict[str, Any], /, **details: Any) -> dict[str, Any]:
    """失敗の結果に、分かっていることを足したもの。"""
    return {**failed, "details": {**failed["details"], **details}}


def is_failure(result: Any) -> bool:
    """コマンドの結果が失敗か（許可待ちと取りやめは失敗でない）。"""
    return (
        isinstance(result, dict)
        and result.get("success") is False
        and not (result.get("requires_confirmation") or result.get("cancelled"))
    )


def unexpected(exc: Exception) -> dict[str, Any]:
    """QGIS の API が上げた例外を失敗にする。"""
    name = type(exc).__name__
    return failure("command_failed", mask_secrets(str(exc)) or name, type=name)
