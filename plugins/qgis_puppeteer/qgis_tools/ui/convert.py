"""文字・数・真偽・日時の、値の直し方。部品には触らない。"""

from __future__ import annotations

import logging
from typing import Any

from qgis.PyQt.QtCore import Qt

logger = logging.getLogger(__name__)

DATE_FORMAT = "yyyy-MM-dd"

TIME_FORMAT = "HH:mm:ss"

DATETIME_FORMAT = "yyyy-MM-ddTHH:mm:ss"

# チェックボックスに渡せる文字（#23。bool("false") は True なので、文字は決めた
# ものだけ受ける）
_BOOL_STRINGS = {"true": True, "false": False}


def is_index(value: Any) -> bool:
    """番号として扱う値か（``True`` / ``False`` は番号にしない）。"""
    return isinstance(value, int) and not isinstance(value, bool)


def as_bool(value: Any) -> bool | None:
    """チェックの値。真偽値か ``"true"`` / ``"false"``（大文字小文字は問わない）だけ。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _BOOL_STRINGS.get(value.strip().lower())
    return None


def as_number(value: Any, *, integer: bool) -> Any:
    """数の欄の値（``int`` か ``float``、だめなら None）。

    数か数の文字だけ受ける（真偽値は受けない）。
    整数の欄に整数でない数を渡すと、``int()`` で黙って切り捨てて、読み直しても
    一致してしまうので断る。
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if not isinstance(value, (int, float)):
        return None
    if integer:
        if isinstance(value, float) and not value.is_integer():
            return None
        return int(value)
    return float(value)


def display_value(index: Any) -> Any:
    """セルの表示値。JSON にできる値（str / 数値 / bool / None）はそのまま、ほかは str。"""
    try:
        value = index.data(Qt.ItemDataRole.DisplayRole)
    except Exception:  # noqa: BLE001
        return None
    return jsonable(value)


def display_header(model: Any, column: int) -> Any:
    try:
        value = model.headerData(column, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole)
    except Exception:  # noqa: BLE001
        return None
    return jsonable(value)


def jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    try:
        is_null = getattr(value, "isNull", None)
        if is_null is not None and is_null():  # QVariant / QGIS の NULL、空の QDate など
            return None
    except Exception:  # noqa: BLE001 - 引数の要る isNull など。値として扱う
        logger.debug("isNull() of %s failed", type(value).__name__, exc_info=True)
    # QDate / QTime / QDateTime は ISO 形式に。str() だと "PyQt5.QtCore.QDate(...)" になる
    try:
        return value.toString(Qt.DateFormat.ISODate)
    except Exception:  # noqa: BLE001 - toString(format) を持たない型
        return str(value)
