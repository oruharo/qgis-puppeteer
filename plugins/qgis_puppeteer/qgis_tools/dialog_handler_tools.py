"""Dialog handler Qt-tied glue: handler 関数と tick 実装。

ADR-0002 Roadmap "Dialog handler（グローバル auto-respond）" の Qt 接続部。

純粋ロジックは :mod:`qgis_puppeteer.dialog_handlers` の
:class:`DialogHandlerRegistry` に集約。本モジュールは:

- registry の **module-level singleton** を保持する（Worker / handler 群が共有）
- ``register_dialog_handler`` 等の Tier 1 ハンドラ関数を提供
- :func:`tick` が Qt の ``QApplication.activePopupWidget()`` /
  ``activeModalWidget()`` を読み、発火すべき handler の action を Qt のイベント
  ループに積む（#21。action の中でホストのコードが ``exec()`` の確認を出しても、
  tick が止まらないように）。ポップアップ（``QMenu.exec()`` のメニューなど）は、
  predicate に ``"popup": true`` を書いた handler だけが扱う（#22）

singleton は QGIS プロセス中で 1 つに集約。複数 Worker (≒ 通常無い) でも
QApplication は 1 つなので registry も 1 つで OK。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Any

from qgis.PyQt.QtCore import QEvent, QObject
from qgis.PyQt.QtWidgets import (
    QAbstractButton,
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QMenu,
    QRadioButton,
)

from qgis_puppeteer.dialog_handlers import (
    DialogHandlerError,
    DialogHandlerRegistry,
    DialogPredicateError,
)
from qgis_puppeteer.errors import failure, is_failure
from qgis_puppeteer.qgis_tools import queued
from qgis_puppeteer.qgis_tools.qt_objects import children, real
from qgis_puppeteer.qgis_tools.ui import activate_menu_action, qt_record
from qgis_puppeteer.selector_match import label_forms

logger = logging.getLogger("qgis_puppeteer.qgis_tools.dialog_handler_tools")

# Module-level singleton。テストでは ``get_registry().clear()`` で初期化する。
_REGISTRY = DialogHandlerRegistry()

# modal に振るキーを入れる dynamic property（`_modal_key`）
_MODAL_KEY_PROPERTY = "_qpuppeteer_modal_key"
# プラグインを読み込み直すと番号は 1 に戻るが、窓に付けた前の印は残る。同じ番号の
# 別の窓を取り違えないように、読み込みごとに違う文字を前に付ける
_MODAL_KEY_PREFIX = uuid.uuid4().hex[:8]
_next_modal_key = 0
# modal のキー → その窓が閉じるのを見ているもの（`_watch`）
_watchers: dict[str, _ShowingWatcher] = {}


def release() -> None:
    """登録を全部消し、窓の見張りを外す（プラグインを外すとき）。"""
    _REGISTRY.clear()
    _drop_watchers(lambda _key, _watcher: True)


def get_registry() -> DialogHandlerRegistry:
    """singleton ``DialogHandlerRegistry`` を取得する。"""
    return _REGISTRY


# ============================================================
# Handler 関数（qgis_register_dialog_handler 等）
# ============================================================


def register_dialog_handler(params: dict, iface: Any = None) -> dict:
    """``qgis_register_dialog_handler`` ハンドラ。

    params:
        - ``name`` (str): handler 識別名（既存名は上書き）
        - ``predicate`` (dict): modal の record と AND 一致比較する selector
          （``class`` / ``object_name`` / ``title`` を主に想定。C++ が作って
          sip が基底の型で包んだ窓は ``class_inherits``、#38）。窓に当てられない
          キーや書き間違いは ``invalid_selector`` で断る
        - ``action`` (str): ``"accept"`` / ``"reject"`` / ``"close"`` / ``"button"``
        - ``once`` (bool, optional): 既定の True は、1 度発火したら自動 unregister
        - ``button`` (str, optional): ``action="button"`` で押すボタン。
          ``QMessageBox`` / ``QDialogButtonBox`` の標準ボタン名（``"Ok"`` /
          ``"Yes"`` / ``"No"`` / ``"Cancel"`` など）か、ボタンの文言。
          ``QDialogButtonBox`` に無ければ、窓の中の見えているボタンを文言で探す。
          ポップアップのメニューでは、選ぶ項目の文言
    """
    del iface  # unused
    name = params["name"]
    predicate = params["predicate"]
    action = params["action"]
    once = params.get("once", True)
    button = params.get("button")

    try:
        _REGISTRY.register(name, predicate, action, bool(once), button)
    except DialogPredicateError as exc:
        return failure("invalid_selector", str(exc))
    except DialogHandlerError as exc:
        return failure("invalid_argument", str(exc))

    return {"success": True, "name": name, "registered_count": len(_REGISTRY)}


def unregister_dialog_handler(params: dict, iface: Any = None) -> dict:
    """``qgis_unregister_dialog_handler`` ハンドラ。"""
    del iface
    name = params["name"]
    if not _REGISTRY.unregister(name):
        return failure(
            "dialog_handler_not_found",
            f"no dialog handler is named {name!r} (one with once=true is removed when used)",
            registered_count=len(_REGISTRY),
        )
    return {"success": True, "name": name, "registered_count": len(_REGISTRY)}


def list_dialog_handlers(params: dict, iface: Any = None) -> dict:
    """``qgis_list_dialog_handlers`` ハンドラ。"""
    del params, iface
    return {"handlers": _REGISTRY.list_specs()}


def clear_dialog_handlers(params: dict, iface: Any = None) -> dict:
    """``qgis_clear_dialog_handlers`` ハンドラ — 全削除（テスト/teardown 用）。"""
    del params, iface
    _REGISTRY.clear()
    return {"success": True}


# ============================================================
# tick（QTimer から呼ばれる polling 本体）
# ============================================================


def _modal_to_record(modal: Any, *, popup: bool = False) -> dict | None:
    """active modal / popup を selector_match 用 record dict に変換する。

    ポップアップには ``popup: True`` を付ける（handler の opt-in の判定用）。
    ``QMenu`` の ``title`` はメニューの題名（``windowTitle`` は空のことが多い）。
    """
    if modal is None:
        return None
    record: dict = {
        "class": type(modal).__name__,
        "object_name": modal.objectName() if hasattr(modal, "objectName") else "",
        # predicate の window / class_inherits 用（#38）
        **qt_record(modal),
    }
    if popup:
        record["popup"] = True
    if isinstance(modal, QMenu) and modal.title():
        record["title"] = modal.title()
    elif hasattr(modal, "windowTitle"):
        try:
            title = modal.windowTitle()
            if title:
                record["title"] = title
        except Exception:  # noqa: BLE001
            logger.debug("Could not read the window title of the modal", exc_info=True)
    return record


def _modal_key(modal: Any) -> str:
    """modal ごとに一意で、同じ modal なら変わらないキーを返す（#21）。

    ``id(modal)`` は使えない。PyQt は ``activeModalWidget()`` のたびに別の Python
    wrapper を返すことがあり、同じ modal でも tick ごとに変わる（action で閉じない
    modal に handler が毎回発火する）。逆に、閉じた modal の wrapper の番地が次の
    modal に使い回されると、新しい modal を処理済みと見なして飛ばす。キーは
    modal 自身の dynamic property に置くので、modal と一緒に消える。
    """
    global _next_modal_key
    key = modal.property(_MODAL_KEY_PROPERTY)
    if key is None:
        _next_modal_key += 1
        key = f"{_MODAL_KEY_PREFIX}-{_next_modal_key}"
        modal.setProperty(_MODAL_KEY_PROPERTY, key)
    return str(key)


def _open_keys() -> set[str]:
    """今開いている窓のうち、印（:func:`_modal_key`）の付いたもののキー。"""
    keys: set[str] = set()
    for window in map(real, QApplication.topLevelWidgets()):
        key = window.property(_MODAL_KEY_PROPERTY)
        if key is not None and window.isVisible():
            keys.add(str(key))
    return keys


class _ShowingWatcher(QObject):
    """窓が 1 度開いてから閉じるまでを見張る。閉じたら、その窓の印を外す。

    同じ窓のオブジェクトを ``exec()`` し直す処理では、見回り（250ms）の間に閉じて開き
    直されることがあり、見回りのときの様子だけでは、答え終えた窓のままに見える。
    ``finished`` は ``QDialog`` にしか無く、``hide()`` では出ないので、Hide で見る。
    """

    def __init__(self, key: str) -> None:
        super().__init__()
        self._key = key
        self.closed = False

    def eventFilter(self, a0: Any, a1: Any) -> bool:  # noqa: N802 - Qt の名前
        """``a0`` は見張っている窓、``a1`` はそこへ届くイベント。"""
        # GC が窓と一緒に片付けている間にも、消えていく窓のイベントが届く。そのときはもう
        # 属性が無い（ここで例外を出すと、PyQt がプロセスごと止めることがある）
        if getattr(self, "closed", True):
            return False
        # 最小化などで窓マネージャから来る Hide（spontaneous）は、閉じたのではない
        if a1.type() == QEvent.Type.Hide and not a1.spontaneous():
            self.closed = True
            _REGISTRY.forget(self._key)
        return False


def _watch(modal: Any, key: str) -> _ShowingWatcher:
    """今開いている ``modal`` を見張っているもの。無ければ付ける。"""
    watcher = _watchers.get(key)
    if watcher is None or watcher.closed:
        # 前のものは、ここで参照が無くなって消え、Qt が窓から外す
        watcher = _ShowingWatcher(key)
        modal.installEventFilter(watcher)
        _watchers[key] = watcher
    return watcher


def _drop_watchers(done: Callable[[str, _ShowingWatcher], bool]) -> None:
    """``done`` の見張りを消す（参照が無くなると、Qt が窓から外す）。"""
    for key in [key for key, watcher in _watchers.items() if done(key, watcher)]:
        del _watchers[key]


def _apply_action(modal: Any, spec: Any, showing: _ShowingWatcher) -> bool:
    """Modal への action を Qt のイベントループに積む。積めたら True。

    その場で行うと、ホストが上書きした ``reject()`` の中で ``exec()`` の確認を出す
    ような場合に tick が止まる。積んだ処理の失敗（押すボタンが無い、など）は
    recent_exceptions に残る。``showing`` は答えると決めた回の見張り。動くまでに閉じて
    開き直されていたら答えない（次の見回りが、開き直した窓として決め直す）。
    """
    if modal is None:
        return False
    action = spec.action
    if not (
        isinstance(modal, QDialog)
        or action == "button"
        or (action == "close" and hasattr(modal, "close"))
    ):
        logger.warning("Cannot apply action %r to modal of type %s", action, type(modal).__name__)
        return False

    def run() -> dict:
        if showing.closed and modal.isVisible():
            if spec.once:
                _REGISTRY.restore(spec)
            return {"success": True, "skipped": "modal_reopened"}
        outcome = _run_action(modal, action, spec.button)
        if is_failure(outcome) and spec.once:
            # 押すボタン・項目が無い、押せなかった once の handler は使い切らない
            _REGISTRY.restore(spec)
        return outcome

    queued.run_later(
        run,
        what=f"dialog handler {spec.name!r} ({action})",
        target=modal,
        gone_is_failure=False,  # その間に閉じて消えたなら、することが無いだけ
    )
    return True


def _run_action(modal: Any, action: str, button: str | None) -> dict:
    """積んだ action の本体。modal が消えていれば、ここには来ない（``run_later``）。"""
    if not modal.isVisible():
        # 積んでから動くまでの間に閉じた（まだ消えてはいない）。することは無く、
        # 失敗でもない
        return {"success": True, "skipped": "modal_closed"}
    if action == "button":
        if isinstance(modal, QMenu):
            return _choose_menu_item(modal, button or "")
        return _click_button(modal, button or "")
    if isinstance(modal, QDialog) and action in ("accept", "reject"):
        getattr(modal, action)()
    else:
        modal.close()
    return {"success": True}


def _click_button(modal: Any, button: str) -> dict:
    """``button``（標準ボタン名か文言）に当たるボタンを押す。

    ``QMessageBox`` は中に ``QDialogButtonBox`` を持つので、どちらも
    ``QDialogButtonBox`` から探す。標準ボタン名を先に見て、無ければ文言で探す。
    文言は ``&`` のニーモニックと、末尾の ``(&N)`` を除いても比べる（``"No"`` で
    ``"&No"``、``"いいえ"`` で ``"いいえ(&N)"`` に当たる）。標準ボタンの文言は
    QGIS の言語で変わるので、標準ボタンは名前で指すのがよい。押すと
    ``QMessageBox`` の ``clickedButton()`` が決まり、``exec()`` がそのボタンを返す。
    ``QDialogButtonBox`` に見えている当たりが無ければ、窓の中の見えているボタンを文言で
    探す（``QWizard`` / ``QProgressDialog`` / ボタンを並べただけの窓）。同じ文言のボタンが
    2 つ以上あれば、どれか決められないので ``dialog_button_ambiguous``。

    無効・見えないボタンは人には押せない（無効なら ``click()`` は黙って何もしない）ので、
    ``widget_disabled`` / ``widget_not_visible`` の失敗にする。押せるようになるまで
    見直しはしない。いつまでも有効にならないことがあり（必須の欄が空、など）、見回りの
    たびに失敗を残すことになるため。失敗はすぐ recent_exceptions に残り、窓は開いたまま
    なので、待つ側が Locator で有効になるのを待って押すか、handler を登録し直せばよい
    （登録すると、開いている窓を見直す）。
    """
    # 子の窓（この窓を親にして開いた別のダイアログ）のボタンは、この窓のものではない
    boxes = [box for box in children(modal, QDialogButtonBox) if box.window() is modal]
    matches: list[Any] = []
    standard = getattr(QDialogButtonBox.StandardButton, button, None)
    if isinstance(standard, QDialogButtonBox.StandardButton):
        matches = [b for b in (real(box.button(standard)) for box in boxes) if b is not None]
    buttons = [real(target) for box in boxes for target in box.buttons()]
    if not matches:
        matches = [target for target in buttons if button in label_forms(target.text())]
    for target in matches:
        if target.isVisible() and target.isEnabled():
            target.click()
            return {"success": True}
    plain = _plain_buttons(modal, buttons)
    if not any(target.isVisible() for target in matches):
        named = [target for target in plain if button in label_forms(target.text())]
        shown = [target for target in named if target.isVisible()]
        if len(shown) > 1:
            return failure(
                "dialog_button_ambiguous",
                (
                    f"{len(shown)} buttons of the dialog have this text; the dialog was "
                    "left open. Click the right one by its object_name"
                ),
                button=button,
                candidates=[target.objectName() for target in shown],
                modal_class=type(modal).__name__,
            )
        if shown and shown[0].isEnabled():
            shown[0].click()
            return {"success": True}
        matches = shown or matches or named
    if matches:
        visible = matches[0].isVisible()
        return failure(
            "widget_disabled" if visible else "widget_not_visible",
            (
                f"the button is {'disabled' if visible else 'not shown'}; the dialog was "
                "left open. Click the button once it is ready, or register the handler again then"
            ),
            button=button,
            modal_class=type(modal).__name__,
        )
    available = [target.text() for target in buttons]
    available += [target.text() for target in plain if target.isVisible() and target.text()]
    return failure(
        "dialog_button_not_found",
        button=button,
        available=available,
        modal_class=type(modal).__name__,
    )


def _plain_buttons(modal: Any, in_boxes: list[Any]) -> list[Any]:
    """窓の中の、``QDialogButtonBox`` に入っていないボタン。

    チェックボックスとラジオボタンは、押しても窓に答えたことにならないので除く。
    """
    return [
        target
        for target in children(modal, QAbstractButton)
        if not isinstance(target, (QCheckBox, QRadioButton))
        and target.window() is modal
        and not any(target is boxed for boxed in in_boxes)
    ]


def _choose_menu_item(menu: QMenu, item: str) -> dict:
    """ポップアップのメニューで、文言が ``item`` の項目を選ぶ（#22）。

    文言の比べ方はボタンと同じ（``&`` と末尾の ``(&N)`` を除いても比べる）。
    選ぶと ``QMenu.exec()`` がその項目を返す（:func:`activate_menu_action`）。
    """
    available: list[str] = []
    for action in menu.actions():
        if action.isSeparator() or not action.isVisible():
            continue
        text = action.text()
        available.append(text)
        if action.isEnabled() and item in label_forms(text):
            activate_menu_action(menu, action)
            return {"success": True}
    return failure(
        "menu_item_not_found",
        item=item,
        available=available,
        menu=menu.title() or menu.objectName(),
    )


def tick(iface: Any = None) -> dict:
    """1 回分の polling サイクル。Worker 側 QTimer の timeout から呼ばれる。

    Returns:
        ``{"applied": bool, "queued": bool, "handler": str | None,
        "action": str | None, "modal_class": str | None}``。発火が無かった場合
        ``applied=False``。action は積むだけなので、``applied`` は「積んだ」の意味。

    iface は handler 関数規約に合わせて受け取るが使わない。
    """
    del iface
    app = QApplication.instance()
    if app is None or len(_REGISTRY) == 0:
        # handler が無ければ何もしない（ホストの窓に印の property を書かない）。開いている
        # 窓の見張りは残す（押せずに戻る once の handler が、その窓を答え済みとみなす）
        _drop_watchers(lambda _key, watcher: watcher.closed)
        return {"applied": False}

    # ポップアップは、開いていれば一番上にある（モーダルの上に開くこともある）
    popup = real(QApplication.activePopupWidget())
    modal = popup if popup is not None else real(QApplication.activeModalWidget())
    modal_id = _modal_key(modal) if modal is not None else None
    record = _modal_to_record(modal, popup=popup is not None)

    open_ids = {modal_id, *_open_keys()} if modal_id is not None else None
    _drop_watchers(lambda key, watcher: watcher.closed or key not in (open_ids or ()))
    showing = _watch(modal, modal_id) if modal_id is not None else None
    spec = _REGISTRY.select_for_modal(modal_id, record, open_ids=open_ids)
    if spec is None or showing is None:
        return {"applied": False}

    success = _apply_action(modal, spec, showing)
    if not success and spec.once:
        # 当てられなかった once の handler は使い切らない（本来の窓のために残す）
        _REGISTRY.restore(spec)
    return {
        "applied": bool(success),
        "queued": bool(success),
        "handler": spec.name,
        "action": spec.action,
        "modal_class": (record or {}).get("class"),
        "modal_object_name": (record or {}).get("object_name"),
    }
