"""窓を前に出す・閉じる、焦点を移す。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from qgis.PyQt.QtCore import QEventLoop, Qt
from qgis.PyQt.QtGui import QGuiApplication
from qgis.PyQt.QtWidgets import QApplication, QDockWidget, QMdiSubWindow, QWidget

from qgis_puppeteer.errors import failure
from qgis_puppeteer.qgis_tools import queued
from qgis_puppeteer.qgis_tools.qt_objects import real, watching
from qgis_puppeteer.qgis_tools.ui.state import recheck_then, resolve_actionable_widget
from qgis_puppeteer.qgis_tools.ui.widget import widget_summary


def close_widget(selector: dict, iface: Any = None, *, wait: bool = True) -> dict:
    """selector の widget の窓を、人が × を押したときと同じく閉じる（#34）。

    ドック（``QDockWidget``）と ``QMdiSubWindow`` を指したときは、それ自身を閉じる
    （メインウィンドウに付いていても × がある）。ほかは窓（``widget.window()``）を閉じる。
    ``close()`` を呼ぶので ``closeEvent`` が走る
    （``QDialog`` なら ``reject()`` 相当）。``closeEvent`` が「保存しますか」などを
    ``exec()`` で出す窓は、ほかの操作と同じく ``wait=False`` で積み、dialog handler か
    Locator で答える。

    QGIS のメインウィンドウは閉じない（アプリケーションが終わるため）。

    Returns:
        ``{"success": True, "window": 要約, "closed": bool}``。``closeEvent`` で閉じるのを
        断った窓は ``closed: false``（人が × を押して「キャンセル」したときと同じで、
        失敗ではない）。``wait=False`` では ``closed`` の代わりに ``queued: True``。
    """
    widget, error = resolve_actionable_widget(selector, operation="close")
    if error is not None:
        return error
    has_own_close = isinstance(widget, (QDockWidget, QMdiSubWindow))
    window = widget if has_own_close else None
    if window is None and isinstance(widget, QWidget):
        window = widget.window()
    if window is None:
        return failure(
            "widget_not_closable",
            "the selector does not point to a widget in a window",
            widget=widget_summary(widget),
        )
    main = iface.mainWindow() if iface is not None and hasattr(iface, "mainWindow") else None
    if main is not None and window is main:
        return failure(
            "widget_not_closable",
            "closing the main window would quit QGIS",
            widget=widget_summary(window),
        )
    if isinstance(window, QDockWidget) and not bool(
        window.features() & QDockWidget.DockWidgetFeature.DockWidgetClosable
    ):
        return failure(
            "widget_not_closable",
            "the panel has no close button (DockWidgetClosable is off)",
            widget=widget_summary(window),
        )
    summary = {**widget_summary(window), "title": window.windowTitle()}
    result: dict[str, Any] = {"success": True, "window": summary}
    if not wait:
        queued.run_later(
            recheck_then(window, "close", window.close), what="qgis_close_widget", target=window
        )
        result["queued"] = True
        return result
    result["closed"] = bool(window.close())
    return result


class WidgetGone(RuntimeError):
    """フォーカスを移したら、前の欄が確定して画面が作り直され、操作する部品が消えた。"""

    def __init__(self) -> None:
        super().__init__("the widget was deleted when it took the focus")


def focus_like_a_click(widget: Any) -> None:
    """人が ``widget`` を押したときと同じく、窓をアクティブにしてフォーカスを移す。

    人は窓を押してから操作するので、まず :func:`activate_window` で窓を Qt の中で
    アクティブにする（アクティブでない窓では、フォーカスを移しても FocusIn / FocusOut が
    送られず、表のセルのエディタが確定しない）。そのうえで Qt と同じく、押された widget
    から親へたどり、``ClickFocus`` を受ける最初の widget にフォーカスを渡す（窓の境で
    止まる）。``click()`` / ``sendEvent`` ではこれが起きないので、ここで同じことをする。

    Raises:
        WidgetGone: その間に ``widget`` が消えた。C++ が作った部品は、消えたあとで触ると
            QGIS ごと落ちる。
    """
    if not isinstance(widget, QWidget):
        return
    with watching(widget) as gone:
        activate_window(widget)
        if not gone[0]:
            _take_click_focus(widget)
    if gone[0]:
        raise WidgetGone


def _take_click_focus(widget: QWidget) -> None:
    current: QWidget | None = widget
    while current is not None:
        if current.isEnabled() and current.focusPolicy() & Qt.FocusPolicy.ClickFocus:
            current.setFocus(Qt.FocusReason.MouseFocusReason)
            return
        if current.isWindow():
            return
        current = current.parentWidget()


class WindowActivationUnavailable(RuntimeError):
    """この Qt では、窓を Qt の中でアクティブにする道が無い（ADR-0007 D8）。"""


def activate_window(widget: QWidget) -> QWidget:
    """``widget`` の窓を Qt の中でアクティブにする（人が窓を押したのと同じ）。

    ``QApplication.setActiveWindow`` 自体は OS の前面の窓を変えない（Qt 自身の autotest が
    窓マネージャ無しでフォーカスを試す手）。ただし QGIS が前に出ているときは、このあと
    部品へフォーカスを移すと Qt が OS にも頼む（:func:`acting_as_a_person`）。テスト中の
    QGIS は前に出ていないことが多く、アクティブでない窓では、フォーカスを移しても
    FocusIn / FocusOut が送られない。窓をアクティブにする処理はここだけに置く
    （``setActiveWindow`` は Qt 6.5 で非推奨。使える道が無い版では、黙って何もしないのでは
    なく :class:`WindowActivationUnavailable` を上げる）。
    """
    window = widget.window()
    if real(QApplication.activeWindow()) is not window:
        _set_active_window(window)
    return window


def _set_active_window(window: QWidget | None) -> None:
    setter = getattr(QApplication, "setActiveWindow", None)
    if setter is None:
        raise WindowActivationUnavailable(
            "QApplication.setActiveWindow is not available in this Qt"
        )
    setter(window)


@contextmanager
def acting_as_a_person(widget: QWidget, *, restore: bool) -> Iterator[dict]:
    """人の道で操作する間、``widget`` の窓を Qt の中でアクティブにする（ADR-0007 D8）。

    ``restore=True`` は、フォーカスを残さない操作（``fill`` / ``select`` / ``check`` など）
    のため。操作の前の Qt の中のアクティブな窓と、そのフォーカスのある部品を覚えておき、
    操作のあとでそこへ戻す。人が QGIS で打っている最中でも、人の打鍵は人の欄へ入り、
    人が別の欄へ移ったときの確定（``editingFinished``）も出る。戻すフォーカスの理由は
    ``OtherFocusReason``（全体を選ばない）。合図は操作の中で出終わっているので、戻しても
    操作の結果は変わらない。

    戻さないとき：操作の間にモーダルかポップアップが開いた（モーダルの裏の窓をアクティブに
    すると、モーダルで打ちかけの欄が確定してしまう）、前の窓が消えたか隠れた。前の
    フォーカスの部品が消えた・隠れた・無効になったときは、窓だけ戻す。前がどこでも
    なかった（QGIS が前に出ていないテスト）なら、アクティブな窓も「無し」に戻す。

    QGIS が前に出ている（アプリがアクティブな）とき、アクティブな窓の部品へフォーカスを
    移すと、Qt は OS にもその窓のアクティブ化を頼む（人が窓を押したのと同じく、OS の
    前面もその窓へ移る）。その知らせは後から届くので、戻す前に届けておく（:func:`_settle`）。
    届く前に戻すと、あとから届いた知らせが操作した窓をまたアクティブにし、人の打鍵が
    そちらへ入る。戻すときのフォーカスの移動が、OS へ元の窓のアクティブ化を頼む。

    ``restore=False`` は ``click`` / ``press`` など、人がクリックしたあとと同じく
    操作した窓と部品にフォーカスを残すのが目的の操作のため。

    yield する dict に ``window``（アクティブにした窓の要約）、``restore=True`` なら
    ``restored``（戻したか）を入れる。結果に載せると、記録から ``scope="active_window"``
    の指す先が分かる。

    Raises:
        WidgetGone: 窓をアクティブにしたら ``widget`` が消えた。
    """
    before = real(QApplication.activeWindow())
    before_focus = real(before.focusWidget()) if before is not None else None
    modal = real(QApplication.activeModalWidget())
    popup = real(QApplication.activePopupWidget())
    info: dict[str, Any] = {}
    window: QWidget | None = None
    with watching(widget) as gone:
        try:
            window = activate_window(widget)
            if gone[0]:
                raise WidgetGone
            info["window"] = {**widget_summary(window), "title": window.windowTitle()}
            yield info
        finally:
            if restore:
                if window is not None and not gone[0]:
                    _settle(window)
                there = None if gone[0] else widget
                info["restored"] = _give_back(before, before_focus, modal, popup, there)


def _settle(window: QWidget) -> None:
    """OS へ頼んだ ``window`` のアクティブ化の知らせを、ここで届ける。

    アプリがアクティブでない（QGIS が前に出ていない）なら Qt は OS に頼まないので、
    届くものは無い。人の入力とソケット（次の呼び出し）は処理せず、積んだ処理
    （:mod:`queued`）は動かさない。
    """
    if QGuiApplication.applicationState() != Qt.ApplicationState.ApplicationActive:
        return
    if QGuiApplication.focusWindow() is window.windowHandle():
        return
    with queued.held():
        QApplication.processEvents(
            QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents
            | QEventLoop.ProcessEventsFlag.ExcludeSocketNotifiers
        )


def _give_back(before: Any, before_focus: Any, modal: Any, popup: Any, widget: Any) -> bool:
    """:func:`acting_as_a_person` の戻し方。戻したら True。

    操作した部品（とその中）へはフォーカスを戻さない（``fill(commit=False)`` のあとの
    ``fill`` / ``blur`` は、その欄を離れるのが目的）。
    """
    if (
        real(QApplication.activeModalWidget()) is not modal
        or real(QApplication.activePopupWidget()) is not popup
    ):
        return False
    if before is None:
        _set_active_window(None)
        return True
    if not _alive_and_shown(before):
        return False
    _set_active_window(before)
    if (
        before_focus is not None
        and _alive_and_shown(before_focus)
        and before_focus.isEnabled()
        and before_focus.window() is before
        and not (widget is not None and is_within(before_focus, widget))
    ):
        before_focus.setFocus(Qt.FocusReason.OtherFocusReason)
    return True


def is_within(focus: Any, widget: Any) -> bool:
    """``focus`` が ``widget`` そのものか、その中の部品か。"""
    try:
        return focus is widget or bool(widget.isAncestorOf(focus))
    except RuntimeError:  # C++ の側が消えた
        return False


def _alive_and_shown(widget: Any) -> bool:
    try:
        return bool(widget.isVisible())
    except RuntimeError:  # C++ の側が消えた
        return False
