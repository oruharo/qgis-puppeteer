"""1 つの部品の、型・文字・値・秘密の欄かどうか。"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAction,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDockWidget,
    QDoubleSpinBox,
    QGroupBox,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QMdiSubWindow,
    QMenu,
    QPlainTextEdit,
    QRadioButton,
    QSpinBox,
    QTableView,
    QTabWidget,
    QTextEdit,
    QTimeEdit,
    QTreeView,
    QWidget,
)

from qgis_puppeteer.qgis_tools.qt_objects import children, real
from qgis_puppeteer.qgis_tools.ui.convert import DATE_FORMAT, DATETIME_FORMAT, TIME_FORMAT
from qgis_puppeteer.qgis_tools.widget_role import widget_role

logger = logging.getLogger(__name__)


def is_checkable_group(widget: Any) -> bool:
    """チェックの付く枠か（role は ``CheckBox``、snapshot に ``checked`` が出る）。"""
    return isinstance(widget, QGroupBox) and widget.isCheckable()


def column_header(view: Any) -> Any:
    """表・ツリーの横の見出し（列の幅と画面の並びを持つ）。"""
    return view.horizontalHeader() if isinstance(view, QTableView) else view.header()


def column_shown(view: Any, header: Any, column: int) -> bool:
    """列が画面に出ているか。``setColumnHidden`` の列も、幅を 0 にした列
    （``setColumnWidth(c, 0)``。ID の列をこうして隠す表がある）も、人には押せない。"""
    return not view.isColumnHidden(column) and header.sectionSize(column) > 0


def row_path(view: QAbstractItemView, index: Any) -> list[int]:
    """``index`` の行の番号を、ツリーの上の段から並べる（一番上の段だけなら 1 つ）。"""
    root = view.rootIndex()
    rows: list[int] = []
    current = index
    while current.isValid() and current != root:
        rows.append(current.row())
        current = current.parent()
    return rows[::-1]


def cell_summary(view: QAbstractItemView, index: Any) -> dict:
    """結果に出すセル。子の行なら、上の段からの行の番号 ``path`` も付ける。"""
    cell = {"row": index.row(), "column": index.column()}
    path = row_path(view, index)
    if len(path) > 1:
        cell["path"] = path
    return cell


def list_row_hidden(view: Any, row: int, root: Any) -> bool:
    """コンボの一覧の行が隠れているか（一覧の view の種類で引数が違う）。"""
    if isinstance(view, QTreeView):
        return bool(view.isRowHidden(row, root))
    if isinstance(view, (QListView, QTableView)):
        return bool(view.isRowHidden(row))
    return False


def row_hidden(view: Any, row: int, root: Any) -> bool:
    """``setRowHidden`` で隠した行か。分からなければ False。"""
    try:
        return list_row_hidden(view, row, root)
    except Exception:  # noqa: BLE001 - 隠しの判定に失敗しても選べる方に倒す
        return False


def row_counts(view: Any, root: Any) -> dict[str, Any]:
    """``root`` の下の行の数。

    - ``row_count``: 全部の行（隠した行も入る）
    - ``visible_row_count``: 隠した行があるときだけ。隠していない行の数
    - ``more_rows: True``: モデルがまだ読んでいない行がある（数は、読んだ分だけ）
    """
    model = view.model()
    total = model.rowCount(root)
    counts: dict[str, Any] = {"row_count": total}
    try:
        if isinstance(view, QTableView):
            hidden = view.verticalHeader().hiddenSectionCount()
        else:
            hidden = sum(row_hidden(view, row, root) for row in range(total))
        if hidden:
            counts["visible_row_count"] = total - hidden
        if model.canFetchMore(root):
            counts["more_rows"] = True
    except Exception:  # noqa: BLE001 - 補助の数なので、読めなければ出さない
        logger.debug("Could not count the hidden or unloaded rows", exc_info=True)
    return counts


def date_time_kind(widget: Any) -> str:
    """日付・時刻の部品が扱う値：``date`` / ``time`` / ``datetime``。

    ``QDateEdit`` / ``QTimeEdit`` は ``QDateTimeEdit`` の下位クラスなので先に見る。QGIS の
    ``QgsDateEdit`` / ``QgsTimeEdit`` は ``QgsDateTimeEdit`` の下位クラスで、``QDateEdit`` /
    ``QTimeEdit`` ではないので、Qt の型の名前で見る。
    """
    if isinstance(widget, QDateEdit) or widget.inherits("QgsDateEdit"):
        return "date"
    if isinstance(widget, QTimeEdit) or widget.inherits("QgsTimeEdit"):
        return "time"
    return "datetime"


def date_time_api(widget: Any) -> Any:
    """値を読み書きするときだけ使う、本来の型の ``widget``。

    ``QgsDateTimeEdit`` の空の値（NULL）は、同じ名前の関数を作り直した下位クラスでだけ
    扱える（virtual ではない）。C++ が作った部品を Python が ``QDateTimeEdit`` として包んで
    いると基底の関数が呼ばれるので、型を直す。直した wrapper は元と別のオブジェクトなので、
    取っておかずにその場で使う。
    """
    for name in ("QgsDateEdit", "QgsTimeEdit", "QgsDateTimeEdit"):
        if widget.inherits(name):
            if is_qgis_widget(widget, name) or _qgis_gui_classes.get(name) is None:
                return widget
            try:
                from qgis.PyQt import sip  # pyright: ignore[reportAttributeAccessIssue]

                return sip.cast(widget, _qgis_gui_classes[name])
            except Exception:  # noqa: BLE001 - 直せなければ基底の関数で読み書きする
                logger.debug("Could not cast to %s", name, exc_info=True)
                return widget
    return widget


_qgis_gui_classes: dict[str, Any] = {}  # 名前 → クラス（無ければ None）


def is_qgis_widget(widget: Any, name: str) -> bool:
    """``qgis.gui`` の ``name`` の部品か。

    ``qgis.gui`` は QGIS の中でしか無いので、ここで初めて import する（Qt だけの
    環境では常に False）。
    """
    if name not in _qgis_gui_classes:
        try:
            import qgis.gui

            _qgis_gui_classes[name] = getattr(qgis.gui, name, None)
        except ImportError:
            _qgis_gui_classes[name] = None
    cls = _qgis_gui_classes[name]
    return cls is not None and isinstance(widget, cls)


def is_file_widget(widget: Any) -> bool:
    """QGIS のファイル・フォルダ選択の部品 ``QgsFileWidget`` か。"""
    return is_qgis_widget(widget, "QgsFileWidget")


# QgsFileWidget.StorageMode の番号 → 名前（enum の .name が PyQt5 では無いことがある）
_STORAGE_MODES = {0: "GetFile", 1: "GetDirectory", 2: "GetMultipleFiles", 3: "SaveFile"}


def file_widget_read_only(widget: Any) -> bool:
    """``QgsFileWidget`` が読み取り専用か。

    ``isReadOnly()`` を持たないので ``_widget_is_writable`` の一般の判定では見えない。
    ``setReadOnly()`` は（3.34 では）中の入力欄とボタンを無効にするだけで、部品自身は
    有効なまま。そこで中の入力欄（``lineEdit()`` は公開 API）が無効か読み取り専用かで
    見る。``readOnly()`` の getter がある版ならそれを使う。
    """
    try:
        getter = getattr(widget, "readOnly", None)
        if callable(getter):
            return bool(getter())
        line = widget.lineEdit()
        return not line.isEnabled() or bool(line.isReadOnly())
    except Exception:  # noqa: BLE001 - 判定できなければ入れてみる
        return False


def storage_mode(widget: Any) -> str:
    try:
        raw = widget.storageMode()  # PyQt6 の enum は int() にできないことがある
        mode = int(getattr(raw, "value", raw))
    except Exception:  # noqa: BLE001 - 補助情報なので落とさない
        return "?"
    return _STORAGE_MODES.get(mode, str(mode))


def check_state(widget: Any) -> bool | str:
    """チェックの状態。三状態のチェックボックスの「一部チェック」は ``"partial"``。

    ``isChecked()`` は「一部」でも True を返すので、そのままでは付いたチェックと分けられない。
    """
    if isinstance(widget, QCheckBox) and widget.checkState() == Qt.CheckState.PartiallyChecked:
        return "partial"
    return widget.isChecked()


NO_VALUE: Any = object()
"""値の無い部品（空の値の None と分ける）。"""


def value_fields(widget: Any) -> dict[str, Any]:
    """``value``・``text``・``checked``・``row_count`` のうち、部品にあるもの。

    秘密の欄は ``masked: True`` だけにする（行の数は出す）。``value`` は、値を入れられる部品
    ならその値、ほかはチェックの状態か文字。
    """
    fields: dict[str, Any] = {}
    if isinstance(widget, QAbstractItemView) and widget.model() is not None:
        fields |= row_counts(widget, widget.rootIndex())
    if is_secret_widget(widget):
        return {**fields, "masked": True}
    text = search_text(widget)
    if text is not None:
        fields["text"] = text
    if isinstance(widget, (QAbstractButton, QGroupBox, QAction)) and widget.isCheckable():
        fields["checked"] = check_state(widget)
    value = read_value(widget, NO_VALUE)
    if value is NO_VALUE:
        value = fields.get("checked", fields.get("text", NO_VALUE))
    if value is not NO_VALUE:
        fields["value"] = value
    return fields


def read_value(widget: Any, otherwise: Any = None) -> Any:
    """今の値を読む（``prior_value`` / ``value_after``）。対象外の widget は ``otherwise``。

    日付・時刻は、``set_value`` などに渡す形と同じ文字で返す。QGIS の部品の空の値
    （NULL）は None。
    """
    if is_file_widget(widget):
        return widget.filePath()
    if isinstance(widget, QLineEdit):
        return widget.text()
    if isinstance(widget, (QPlainTextEdit, QTextEdit)):
        return widget.toPlainText()
    if isinstance(widget, QComboBox):
        return widget.currentText()
    if isinstance(widget, (QCheckBox, QRadioButton)) or is_checkable_group(widget):
        return check_state(widget)
    if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
        return widget.value()
    if isinstance(widget, QDateTimeEdit):
        api, kind = date_time_api(widget), date_time_kind(widget)
        if kind == "date":
            moment, form = api.date(), DATE_FORMAT
        elif kind == "time":
            moment, form = api.time(), TIME_FORMAT
        else:
            moment, form = api.dateTime(), DATETIME_FORMAT
        return moment.toString(form) if moment.isValid() else None
    if isinstance(widget, QTabWidget):
        return widget.currentIndex()
    if isinstance(widget, QListWidget):
        return widget.currentRow()
    if isinstance(widget, QTreeView):
        current = widget.currentIndex()
        path = row_path(widget, current) if current.isValid() else []
        # 一番上の段の行は番号、子の行は上の段からの番号の list
        return path if len(path) > 1 else current.row()
    if isinstance(widget, (QListView, QTableView)):
        return widget.currentIndex().row()
    return otherwise


def title_of(widget: Any) -> str | None:
    """人に見えている題名（selector の ``title`` と snapshot の ``title``）。

    - 窓（``isWindow()``）、ドック（``QDockWidget``。ドックしていても題名の帯に出る）、
      ``QMdiSubWindow`` は ``windowTitle()``
    - メニューは ``QMenu.title()``（``windowTitle`` はふつう空。dialog handler の
      predicate と同じ題名）
    - ``QGroupBox`` は枠に出る ``title()``
    - それ以外は None。窓でない部品の ``windowTitle``（Designer の既定の ``"Form"``
      など）は人には見えないので、当てない
    """
    if not isinstance(widget, QWidget):
        return None
    if isinstance(widget, QMenu) and widget.title():
        return widget.title()
    if isinstance(widget, QGroupBox):
        return widget.title() or None
    if widget.isWindow() or isinstance(widget, (QDockWidget, QMdiSubWindow)):
        return widget.windowTitle() or None
    return None


def walk_widgets(root: QWidget) -> Iterator[QWidget]:
    yield root
    yield from children(root, QWidget)


# 伏せ字にならない部品に秘密を出す QGIS の画面：Qt の型の名前 → 秘密の欄の objectName。
# QGIS 3.34・3.44・4.0 の src/auth・src/gui/auth・src/ui の .ui を総当たりにして選んだ
# （ユーザー名・クライアント ID・URL・証明書のパスは秘密にしない）
_SECRET_FIELDS: dict[str, frozenset[str]] = {
    # トークン、API ヘッダ、リクエストに足すパラメータ
    "QgsAuthEsriTokenEdit": frozenset({"mTokenEdit"}),
    "QgsAuthMapTilerHmacSha256Edit": frozenset({"mTokenEdit"}),
    "QgsAuthApiHeaderEdit": frozenset({"tblwdgHeaderPairs"}),
    "QgsAuthOAuth2Edit": frozenset({"leApiKey", "tblwdgQueryPairs"}),
    "QgsHttpHeaderWidget": frozenset({"tblwdgQueryPairs"}),
    "QgsGdalCredentialOptionsWidget": frozenset({"mTableView"}),
    "QgsIdeOptionsWidget": frozenset({"mTokenLineEdit"}),
    # パスワード込みの接続の文字列
    "QgsAuthConfigUriEdit": frozenset({"teDataUri"}),
    # 「表示」のチェックで伏せ字が外れるパスワード（3.34 はただの QLineEdit）
    "QgsAuthBasicEdit": frozenset({"lePassword"}),
    "QgsAuthAwsS3Edit": frozenset({"lePassword"}),
    "QgsAuthPkiPathsEdit": frozenset({"lePkiPathsKeyPass"}),
    "QgsAuthPkcs12Edit": frozenset({"lePkcs12KeyPass"}),
    "QgsAuthImportIdentityDialog": frozenset({"lePkiPathsKeyPass", "lePkiPkcs12KeyPass"}),
}

_SECRET_NAMES = frozenset().union(*_SECRET_FIELDS.values())


# 伏せ字の欄に付ける印（Qt の動的プロパティ）。部品と一緒に消え、wrapper が替わっても残る
_WAS_HIDDEN = "_qpuppeteer_was_hidden"


def remember_secret_fields(window: QWidget) -> None:
    """``window`` の中の伏せ字の欄を覚える。操作の前に呼ぶ。

    「表示する」のボタンやチェックを押すと ``echoMode`` が ``Normal`` になり、そのあとでは
    ふつうの欄と見分けられない。
    """
    for field in map(real, window.findChildren(QLineEdit)):
        is_secret_widget(field)


def is_secret_widget(widget: Any) -> bool:
    """秘密の欄か（文字を外に出してはいけない欄か）。

    - ``echoMode`` が ``Normal`` 以外（``Password`` / ``PasswordEchoOnEdit`` / ``NoEcho``）の
      ``QLineEdit``
    - 前に見たときに伏せ字だった ``QLineEdit``。「表示する」で ``Normal`` に替える画面がある
      （:func:`remember_secret_fields`）
    - ``QgsPasswordLineEdit``。目のボタンで ``Normal`` に切り替えられるので、型で判定する
    - QGIS の画面で、伏せ字にならない部品に秘密を出す欄（``_SECRET_FIELDS``）と、その中の
      部品（表のセルに開いた編集の欄など）
    """
    if isinstance(widget, QLineEdit):
        # C++ が作った部品は Python では QLineEdit に見えることがあるので、Qt の型でも見る
        if widget.inherits("QgsPasswordLineEdit") or any(
            cls.__name__ == "QgsPasswordLineEdit" for cls in type(widget).__mro__
        ):
            return True
        try:
            if widget.echoMode() != QLineEdit.EchoMode.Normal:
                widget.setProperty(_WAS_HIDDEN, True)
                return True
            if widget.property(_WAS_HIDDEN):
                return True
        except Exception:  # noqa: BLE001 - 判定できなければ伏せる側に倒す
            return True
    elif not isinstance(widget, (QPlainTextEdit, QTextEdit, QAbstractItemView)):
        return False
    return _in_secret_field(widget)


def _in_secret_field(widget: QWidget) -> bool:
    """``widget`` が ``_SECRET_FIELDS`` の欄か、その中の部品か。"""
    names: set[str] = set()  # ここまでに通った、秘密かもしれない名前
    current: QWidget | None = widget
    while current is not None:
        if names and any(
            names & fields and current.inherits(owner) for owner, fields in _SECRET_FIELDS.items()
        ):
            return True
        name = current.objectName()
        if name in _SECRET_NAMES:
            names.add(name)
        current = current.parentWidget()
    return False


def text_of(widget: Any) -> str | None:
    """widget の表示文字列。秘密の欄は None（要約にも探索にも使わせない）。"""
    if is_secret_widget(widget):
        return None
    if isinstance(widget, QAbstractButton):
        return widget.text()
    if isinstance(widget, QLabel):
        return widget.text()
    if isinstance(widget, QAction):
        return widget.text()
    if hasattr(widget, "text") and callable(widget.text):
        try:
            value = widget.text()
            if isinstance(value, str):
                return value
        except Exception:  # noqa: BLE001 - ほかのプラグインの部品。1 つのために全部を失敗にしない
            logger.debug("text() of %s failed", type(widget).__name__, exc_info=True)
    return None


def search_text(widget: Any) -> str | None:
    """selector の ``text`` / ``text_contains`` / ``text_re`` が見る文字。snapshot にも出す。

    :func:`text_of` に、文章の欄の中身を足したもの（要約には長いので入れない）。
    """
    if isinstance(widget, (QPlainTextEdit, QTextEdit)):
        return None if is_secret_widget(widget) else widget.toPlainText()
    return text_of(widget)


def widget_summary(widget: Any) -> dict:
    info: dict[str, Any] = {
        "class": type(widget).__name__,
        "object_name": widget.objectName() if hasattr(widget, "objectName") else "",
    }
    text = text_of(widget) if isinstance(widget, QWidget) else None
    if isinstance(widget, QAction):
        text = widget.text()
    if text:
        info["text"] = text
    if is_secret_widget(widget):
        info["masked"] = True
    role = widget_role(widget)
    if role is not None:
        info["role"] = role
    return info
