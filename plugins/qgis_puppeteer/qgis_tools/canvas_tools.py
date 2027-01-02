"""地図のキャンバスへのマウスとキーの操作（#26）。

QGIS のマップツール（作図・移動・選択など）は、キャンバスが受けたマウスとキーの
イベント（``canvasPressEvent`` / ``canvasMoveEvent`` / ``canvasReleaseEvent`` /
``canvasDoubleClickEvent`` / ``wheelEvent`` / ``keyPressEvent``）で動く。E2E で作図
などの流れを通すには、それを人の操作と同じ形で送る必要がある。

- 位置は**地図の座標**で受ける（既定はキャンバスの CRS。``crs`` を付ければそこから
  変換。``pixel=True`` なら viewport の画素）。画素への変換は、**実際に送る時点**の
  ``getCoordinateTransform()`` で行う（積んだあとに地図が動いても、その時点の位置に
  送る）。画素は ``QPointF`` のまま渡す
- マウスは ``canvas.viewport()`` に、キーは送り先（既定はキャンバス自身）に
  ``QApplication.sendEvent`` で送る
- click は「その位置へ move（ボタンなし）→ press → release」。人がマウスを動かして
  から押すのと同じにして、スナップの表示や輪郭の線（rubber band）、移動のツールで
  付いてくる地物を更新させる
- ``wait=False`` は #21 と同じ（右クリックで作図を完了すると属性フォームを
  ``exec()`` で出すツールがあるので、積んで返し、自動応答で答える）

どの操作を使うかは利用側が決める。ライブラリは、人がキャンバスにできる基本の操作
（クリック・ダブルクリック・押す・離す・動かす・ドラッグ・ホイール・キー・文字）を
一通り揃える。

送ったマウスのイベントでは、Qt のグローバルな状態（``QGuiApplication.keyboardModifiers()``
/ ``mouseButtons()``）は変わらない。修飾キーやボタンを、受けたイベントではなく
グローバルな状態から読むマップツールには届かない。キーは違い、Qt は部品に送った KeyPress の
修飾キーをグローバルな状態に書き、KeyRelease では戻さない。そのままだと、次の操作が
「押しながら」と読まれるので、送り終えたら元に戻す（:func:`_modifiers_given_back`）。
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from qgis.PyQt.QtCore import QEvent, QObject, QPoint, QPointF, Qt, QTimer
from qgis.PyQt.QtGui import QKeyEvent, QMouseEvent, QWheelEvent
from qgis.PyQt.QtWidgets import (
    QAbstractSpinBox,
    QAction,
    QApplication,
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)

from qgis_puppeteer.errors import add_details, failure
from qgis_puppeteer.qgis_tools import queued, ui
from qgis_puppeteer.qgis_tools.qt_objects import children, real

logger = logging.getLogger("qgis_puppeteer.qgis_tools.canvas_tools")

_MOUSE_ACTIONS = ("click", "double", "press", "release", "move", "drag", "wheel")
_KEY_ACTIONS = ("tap", "press", "release")
_BUTTONS = {
    "left": Qt.MouseButton.LeftButton,
    "right": Qt.MouseButton.RightButton,
    "middle": Qt.MouseButton.MiddleButton,
}
_MODIFIERS = {
    "shift": Qt.KeyboardModifier.ShiftModifier,
    "ctrl": Qt.KeyboardModifier.ControlModifier,
    "alt": Qt.KeyboardModifier.AltModifier,
    "meta": Qt.KeyboardModifier.MetaModifier,
}
# ホイールの 1 ノッチ（Qt の angleDelta は 1/8 度単位で、1 ノッチ = 15 度）
_WHEEL_STEP = 120
_DEFAULT_DRAG_STEPS = 5
# drag の途中の move の上限（GUI スレッドでイベントを送り続けないように）
_MAX_DRAG_STEPS = 1000

# action="press" で押したままのキー → そのとき付けた修飾キー（押した順）
_held_keys: dict[int, Any] = {}
# 最初の 1 つを押したままにする前の、Qt のグローバルな修飾キー
_before_hold: Any = None


# ============================================================
# 公開ハンドラ
# ============================================================


def canvas_mouse(params: dict, iface: Any = None) -> dict:  # noqa: C901 - 引数の検査の列挙
    """``qgis_canvas_mouse`` ハンドラ。

    params:
        - ``action``: ``"click"``（既定）/ ``"double"`` / ``"press"`` / ``"release"`` /
          ``"move"`` / ``"drag"`` / ``"wheel"``
        - ``point``: ``[x, y]``（``drag`` 以外）。``points``: ``[[x, y], ...]``（``drag``、
          2 点以上。間を ``steps`` 回の move で埋める）
        - ``button``: ``"left"``（既定）/ ``"right"`` / ``"middle"``
        - ``modifiers``: ``["shift", "ctrl", "alt", "meta"]`` の組み合わせ
        - ``crs``: 座標の CRS（``"EPSG:6677"`` など）。既定はキャンバスの CRS
        - ``pixel``: True なら ``point`` は viewport の画素
        - ``steps``: ``drag`` の途中の move の数（既定 5）
        - ``delta``: ``wheel`` のノッチ数（正で奥へ回す＝拡大。既定 1）
        - ``canvas``: 操作するキャンバスの selector。既定は ``iface.mapCanvas()``
        - ``wait``: False なら積んですぐ返す（#21）

    Returns:
        ``pixel`` / ``map_point``（マップツールが受け取る地図の点。画素に丸めるので、
        頼んだ座標から最大で半画素ずれる）、``map_units_per_pixel``、``map_tool``
        （そのときのマップツールのクラス名）。``drag`` は ``pixels`` / ``map_points``。
        ``wait=True`` なら、送ったあとの ``extent`` も。
    """
    canvas, error = _resolve_canvas(params.get("canvas"), iface)
    if error is not None:
        return error
    action = params.get("action", "click")
    if action not in _MOUSE_ACTIONS:
        return _invalid_argument(f"action must be one of {_MOUSE_ACTIONS}, not {action!r}")
    button_name = params.get("button", "left")
    if button_name not in _BUTTONS:
        return _invalid_argument(f"button must be one of {tuple(_BUTTONS)}, not {button_name!r}")
    modifiers, error = _parse_modifiers(params.get("modifiers"))
    if error is not None:
        return error
    crs = params.get("crs")
    pixel_mode = bool(params.get("pixel", False))
    if crs is not None and pixel_mode:
        return _invalid_argument("crs and pixel cannot be used together")
    _, error = _source_transform(canvas, crs)  # 知らない CRS は、積む前に断る
    if error is not None:
        return error

    if action == "drag":
        raw_points = params.get("points")
        if not isinstance(raw_points, list) or len(raw_points) < 2:
            return _invalid_argument("drag needs points: [[x, y], [x, y], ...] (2 or more)")
        steps = params.get("steps", _DEFAULT_DRAG_STEPS)
        if not ui.is_index(steps) or not 0 <= steps <= _MAX_DRAG_STEPS:
            return _invalid_argument(
                f"steps must be an integer from 0 to {_MAX_DRAG_STEPS}, not {steps!r}"
            )
    else:
        raw_points = [params.get("point")]
        steps = 0
    points: list[tuple[float, float]] = []
    for raw in raw_points:
        point = _as_point(raw)
        if point is None:
            return _invalid_argument(f"a point must be [x, y], not {raw!r}")
        points.append(point)
    delta = params.get("delta", 1)
    if action == "wheel" and (not ui.is_index(delta) or delta == 0):
        return _invalid_argument(f"delta must be a non-zero integer, not {delta!r}")

    def pixels_now() -> tuple[list[QPointF], dict | None]:
        """今の地図で画素に直し、どの点も viewport の中にあるか確かめる。

        積んだ処理は、送る時点でもう一度呼ぶ（積んだあとに地図や CRS が変わりうる）。
        判定は、実際に届く丸めた画素（``toPoint()``）で行う。別の widget（メッセージバーの
        帯、キャンバスの上に浮かぶ入力欄、重なった窓など）に覆われた点は、人には押せない
        ので ``point_covered``（#33）。モーダルの窓が開いていれば、重なっていなくても
        ``widget_covered``。
        """
        viewport = canvas.viewport()
        if viewport.width() <= 0 or viewport.height() <= 0 or not canvas.isVisible():
            return [], failure("canvas_not_ready", canvas=_canvas_summary(canvas))
        blocked = _blocked_by_modal(canvas)
        if blocked is not None:
            return [], blocked
        transform, error = _source_transform(canvas, crs)
        if error is not None:
            return [], error
        found = []
        for point in points:
            try:
                pos = _to_pixel(canvas, point, transform, pixel_mode)
            except Exception as exc:  # noqa: BLE001 - QgsCsException（CRS の範囲外など）
                return [], failure("transform_failed", str(exc), point=list(point))
            if not _inside(viewport, pos):
                return [], failure(
                    "point_outside_canvas",
                    point=list(point),
                    pixel=[pos.x(), pos.y()],
                    size=[viewport.width(), viewport.height()],
                    extent=_extent(canvas),
                )
            covered = ui.covered_point(viewport, pos)
            if covered is not None:
                return [], add_details(covered, point=list(point))
            found.append(pos)
        return found, None

    # 入れる前の確認：今の地図で、どの点も viewport の中にあること（人には外は押せない）
    pixels, error = pixels_now()
    if error is not None:
        return error
    button = _BUTTONS[button_name]

    def send() -> dict | None:
        # 画素への変換と範囲の確かめは、実際に送るこの時点の地図で
        at_send, refused = pixels_now()
        if refused is not None:
            return refused  # 積んだ処理なら recent_exceptions に残る
        _send_mouse(canvas, action, at_send, button, modifiers, steps=steps, delta=delta)
        return None

    result: dict[str, Any] = {"success": True, "action": action}
    _describe_points(canvas, pixels, action, result)
    result["map_units_per_pixel"] = canvas.mapUnitsPerPixel()
    result["map_tool"] = _map_tool_name(canvas)
    if not params.get("wait", True):
        # pixel / map_point は頼んだ時点の地図での値。送る時点で地図が動いていれば変わる
        queued.run_later(send, what="qgis_canvas_mouse", target=canvas)
        result["queued"] = True
        return result
    refused = send()
    if refused is not None:
        return refused
    result["extent"] = _extent(canvas)
    return result


def press_key(params: dict, iface: Any = None) -> dict:
    """``qgis_press_key`` ハンドラ（ADR-0007 D6 の生の入力の段）。

    params:
        - ``key``: キーの名前（Qt の ``Qt.Key_<名前>`` の ``<名前>``。``"Escape"`` /
          ``"Backspace"`` / ``"Delete"`` / ``"Return"`` / ``"Enter"`` / ``"Tab"`` /
          ``"Space"`` / ``"Left"`` / ``"F2"`` など）か、1 文字
        - ``text``: 打つ文字（1 文字ずつ、text 付きの ``QKeyEvent`` の press / release）。
          ``key`` とどちらか一方。``target`` が ``"focus"`` か selector のときは、1 文字
          ごとに、そのときフォーカスのある部品へ送る（Tab や Return で移ったら、続きは
          移った先に入る）
        - ``action``: ``key`` のとき ``"tap"``（既定。press と release）/ ``"press"`` /
          ``"release"``（押しっぱなし。QGIS のスペースキーを押している間のパンなど）。
          ``"press"`` の ``modifiers`` は、``"release"`` までグローバルな状態にも残る
        - ``modifiers``: ``canvas_mouse`` と同じ
        - ``target``: 送り先。``"canvas"``（既定。ショートカットが効くように、キャンバスの
          窓を Qt の中でアクティブにしてから送る。フォーカスは移さない）/
          ``"focus"``（フォーカスのある widget。
          無ければ ``no_focus_widget`` で断る。キャンバスへは回さない）/ selector dict
          （人と同じく、その部品を押して窓をアクティブにし、フォーカスを移してから打つ。
          キーはフォーカスのある部品が受ける）
        - ``canvas``: ``target="canvas"`` のときのキャンバスの selector
        - ``wait``: ``canvas_mouse`` と同じ

    モーダルの窓の裏の部品には送らず、``widget_covered`` で断る。途中で送れなくなったら
    失敗にして、``keys_sent`` に送り終えたキーの数を入れる。窓をアクティブにできなければ、
    キーは送り、ショートカットが効かないことを ``warning`` で知らせる。
    """
    key_name = params.get("key")
    text = params.get("text")
    if (key_name is None) == (text is None):
        return _invalid_argument("give exactly one of key or text")
    action = params.get("action", "tap")
    if action not in _KEY_ACTIONS:
        return _invalid_argument(f"action must be one of {_KEY_ACTIONS}, not {action!r}")
    if text is not None and action != "tap":
        return _invalid_argument("text is typed key by key; action must be 'tap'")
    modifiers, error = _parse_modifiers(params.get("modifiers"))
    if error is not None:
        return error

    if key_name is not None:
        key = _key_code(key_name)
        if key is None:
            return _invalid_argument(f"unknown key: {key_name!r}")
        strokes = [(key, _key_text(key_name), modifiers)]
    else:
        if not isinstance(text, str) or not text:
            return _invalid_argument("text must be a non-empty string")
        strokes = [_char_stroke(ch, modifiers) for ch in text]

    def refused(failed: dict) -> dict:
        if action == "release":
            # 送り先が消えた・覆われたときも、押したままの扱いは終える
            _let_go(strokes[0][0])
        return failed

    target_spec = params.get("target", "canvas")
    target, error = _resolve_key_target(target_spec, params.get("canvas"), iface)
    if error is not None:
        return refused(error)

    secret_field = [False]  # 途中でキーを受けた部品に、パスワード欄があったか
    warning: list[str] = []

    def send() -> dict | None:
        receiver: Any = target
        if callable(target):
            receiver = target()
        if receiver is None:
            return refused(_no_focus_widget())  # 積んだあとでフォーカスが外れた
        blocked = _blocked_by_modal(receiver)
        if blocked is not None:
            return refused(blocked)
        follows_focus = callable(target)
        if target_spec == "canvas" and action != "release":
            problem = _activate_for_shortcuts(receiver)
            if problem is not None:
                logger.warning("qgis_press_key: %s", problem)
                warning.append(problem)
            # 前の窓の欄が確定して、確認の窓を開いたかもしれない
            blocked = _blocked_by_modal(receiver)
            if blocked is not None:
                return blocked
        if isinstance(target_spec, dict):
            ui.reveal(receiver)
            try:
                ui.focus_like_a_click(receiver)
            except ui.WidgetGone as exc:
                return refused(failure("widget_gone", str(exc)))
            receiver, unclear = _focus_within(receiver, typing=text is not None)
            if unclear is not None:
                return refused(unclear)
            # フォーカスを受けない部品なら、最後までその部品に送る
            follows_focus = real(QApplication.focusWidget()) is receiver
        # これから「表示する」を押すのかもしれない
        ui.remember_secret_fields(receiver.window())
        return _send_keys(receiver, strokes, action, secret_field, follows_focus=follows_focus)

    receiver_now = target() if callable(target) else target
    # 積む前にも確かめる（積んだあとで開いたモーダルは、送る時点で）
    blocked = _blocked_by_modal(receiver_now)
    if blocked is not None:
        return refused(blocked)
    result: dict[str, Any] = {
        "success": True,
        "target": ui.widget_summary(receiver_now),
        "keys": len(strokes),
    }
    if callable(target):
        # "focus" は送る時点のフォーカスに送る。target は頼んだ時点のもの
        result["target_mode"] = "focus"
    canvas = _canvas_of(receiver_now)
    if canvas is not None:
        result["map_tool"] = _map_tool_name(canvas)
    if not params.get("wait", True):
        queued.run_later(send, what="qgis_press_key", target=receiver_now)
        result["queued"] = True
        return result
    failed = send()
    # 打った文字を、操作の記録が伏せる（masking_params.redact_secret_value）
    mark = {"masked": True} if secret_field[0] else {}
    if failed is not None:
        return add_details(failed, **mark)
    result.update(mark)
    if warning:
        result["warning"] = warning[0]
    if target_spec != "focus":
        # 人の道で窓をアクティブにした。press は戻さない（ADR-0007 D8）
        active = real(QApplication.activeWindow())
        if active is not None:
            result["active_window"] = {
                **ui.widget_summary(active),
                "title": active.windowTitle(),
            }
    return result


def _activate_for_shortcuts(canvas: Any) -> str | None:
    """ショートカットが効くように、キャンバスの窓を Qt の中でアクティブにする。

    Qt は、アクティブな窓が無いか別の窓だと、その窓のショートカットを動かさない
    （``qWidgetShortcutContextMatcher``）。QGIS が後ろにあると、Ctrl+Z などがキャンバスに
    届くだけで終わる。キャンバスの上の数値の欄などからフォーカスを奪わないように、
    フォーカスは移さない。できなければ、その理由を返す（キーは送れるので失敗にしない）。
    """
    window = canvas.window()
    if QApplication.activePopupWidget() is not None:
        return "a popup is open, so shortcuts of the window do not fire; close the popup first"
    if window.isVisible():
        try:
            ui.activate_window(canvas)
        except ui.WindowActivationUnavailable as exc:
            return f"shortcuts do not fire, because the window could not be made active: {exc}"
        if real(QApplication.activeWindow()) is window:
            return None
    return "shortcuts do not fire, because the window of the canvas could not be made active"


def _set_modifiers(modifiers: Any) -> None:
    """Qt のグローバルな修飾キーを ``modifiers`` にする。

    書く API は無いので、Qt が KeyPress の修飾キーを書くことを使い、どの画面にも出ない
    部品へ、キーの無い（``Key_unknown``。ショートカットにもならない）KeyPress を送る。
    """
    _send_key(QWidget(), QEvent.Type.KeyPress, Qt.Key.Key_unknown, modifiers, "")


def _send_key(receiver: Any, kind: Any, key: int, modifiers: Any, text: str) -> None:
    QApplication.sendEvent(receiver, QKeyEvent(kind, key, modifiers, text))


@contextmanager
def _modifiers_given_back(modifiers: Any) -> Iterator[None]:
    """この中で送る ``modifiers`` 付きの KeyPress のあと、グローバルな状態を元に戻す。

    送った部品が消えても戻す。キーが ``exec()`` の窓を開くと、閉じるまで抜けないので、
    その窓のイベントループの中で先に戻す（窓のボタンが「押しながら」にならないように）。
    その間に本物の入力などで変わっていれば、触らない。
    """
    before = QApplication.keyboardModifiers()
    pending = [before != modifiers]

    def give_back() -> None:
        if pending[0]:
            pending[0] = False
            if QApplication.keyboardModifiers() == modifiers:
                _set_modifiers(before)

    if pending[0]:
        QTimer.singleShot(0, give_back)
    try:
        yield
    finally:
        give_back()


def release() -> None:
    """押したままのキーを離したことにする（プラグインを外すとき）。修飾キーが残らない。"""
    for key in reversed(list(_held_keys)):
        _let_go(key)


def _let_go(key: int) -> None:
    """``action="press"`` で押したままのキーを離したことにし、修飾キーを戻す。"""
    modifiers = _held_keys.pop(key, None)
    if modifiers is None or QApplication.keyboardModifiers() != modifiers:
        return  # 押したままでないか、あとから変わっている
    after = list(_held_keys.values())[-1] if _held_keys else _before_hold
    if after != modifiers:
        _set_modifiers(after)


def _focus_within(widget: Any, *, typing: bool) -> tuple[Any, dict | None]:
    """押したあとにキーを受ける部品：フォーカスが ``widget`` の中にあればその部品。

    ``QgsFileWidget`` のような複合部品は、自分ではフォーカスを受けない。本体に送っても
    捨てられるので、中の入力欄が 1 つなら、人がその欄を押したのと同じくそこへ移す。
    2 つ以上なら、どれか分からないので断る。1 つも無ければ（キーを自分で受ける部品が
    ある）``widget`` 自身に送る。窓を指したキー（Escape、Return、ショートカット）は、欄が
    いくつあっても窓のもの。断るのは、文字を打つ（``typing``）ときだけ。
    """
    focus = real(QApplication.focusWidget())
    if focus is not None and (focus is widget or widget.isAncestorOf(focus)):
        return focus, None
    if widget.focusProxy() is not None:
        fields = [real(widget.focusProxy())]
    else:
        fields = _input_fields(widget)
    if not fields:
        return widget, None
    if len(fields) > 1 and widget.isWindow() and not typing:
        return widget, None
    if len(fields) > 1:
        return None, failure(
            "no_focus_widget",
            "the widget does not take the keyboard focus, and several input fields are inside it",
            hint="point the selector at the field",
            candidates=[ui.widget_summary(field) for field in fields[:10]],
            widget=ui.widget_summary(widget),
        )
    fields[0].setFocus(Qt.FocusReason.MouseFocusReason)
    return fields[0], None


def _input_fields(widget: Any) -> list[Any]:
    """``widget`` の中の、人が打てる欄。スピンボックスなどの中の欄は数えない。"""
    kinds = (QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox)
    found = [
        field
        for field in children(widget, QWidget)
        if isinstance(field, kinds) and field.isVisibleTo(widget) and field.isEnabled()
    ]
    # isAncestorOf は、自分自身にも True を返す
    return [
        field
        for field in found
        if not any(other is not field and other.isAncestorOf(field) for other in found)
    ]


def _blocked_by_modal(widget: Any) -> dict | None:
    """``widget`` がモーダルの窓の裏にあれば、``click`` などと同じ ``widget_covered``。

    イベントを直接送るので、Qt はモーダルの裏の部品にも届けてしまう。モーダルの中の
    キャンバスは断らない。
    """
    if ui.is_not_covered_by_modal(widget):
        return None
    return ui.blocked_result(widget, "press")


def _send_keys(
    receiver: Any,
    strokes: list[tuple[int, str, Any]],
    action: str,
    secret_field: list[bool],
    *,
    follows_focus: bool,
) -> dict | None:
    """キーを順に送る。途中で送れなくなったら失敗の dict（``keys_sent`` 付き）。

    ``follows_focus`` なら、2 つ目からは 1 つごとに今のフォーカスのある部品へ送る。
    受けた部品にパスワード欄があれば ``secret_field[0]`` を True にする。修飾キーは
    1 つごとに元へ戻し、``action="press"`` のときだけ、離すまで残す。
    """
    global _before_hold
    gone = [False]

    def on_destroyed(*_: Any) -> None:
        gone[0] = True

    for sent, (key, key_text, key_modifiers) in enumerate(strokes):
        refused = None
        if sent and follows_focus:
            focus = real(QApplication.focusWidget())
            if focus is None:
                refused = _no_focus_widget()
            else:
                receiver = focus
        elif gone[0]:
            refused = failure(
                "widget_gone", "the widget was deleted while the keys were being typed"
            )
        if refused is None and sent:
            refused = _blocked_by_modal(receiver)  # 前のキーがモーダルを開いた
        if refused is not None:
            return add_details(refused, keys_sent=sent)

        # キーを受けた部品が消えることがある（Return で閉じる窓など）。C++ 側で作られた
        # 部品は、消えても PyQt の wrapper が気付かず、触ると落ちるので destroyed で見る
        gone[0] = False
        secret_field[0] = secret_field[0] or ui.is_secret_widget(receiver)
        connection = receiver.destroyed.connect(on_destroyed)
        stroke = (key, key_modifiers, key_text)
        if action == "tap":
            with _modifiers_given_back(key_modifiers):
                _send_key(receiver, QEvent.Type.KeyPress, *stroke)
                if not gone[0]:
                    _send_key(receiver, QEvent.Type.KeyRelease, *stroke)
        elif action == "press":
            if not _held_keys:
                _before_hold = QApplication.keyboardModifiers()
            _held_keys[key] = key_modifiers
            _send_key(receiver, QEvent.Type.KeyPress, *stroke)
            if gone[0]:
                _let_go(key)  # 受けた部品が消えた。離す相手がもう無い
        else:
            _send_key(receiver, QEvent.Type.KeyRelease, *stroke)
            _let_go(key)
        if not gone[0]:
            QObject.disconnect(connection)
    return None


def _no_focus_widget() -> dict:
    return failure(
        "no_focus_widget",
        "no widget has the keyboard focus",
        hint='pass target="canvas" to send keys to the map canvas, or a selector',
    )


# ============================================================
# キャンバスと座標
# ============================================================


def _map_canvas_class() -> Any:
    from qgis.gui import QgsMapCanvas

    return QgsMapCanvas


def _resolve_canvas(selector: Any, iface: Any) -> tuple[Any, dict | None]:
    """操作するキャンバス。selector があればそれ、無ければ ``iface.mapCanvas()``。"""
    if selector is not None:
        if not isinstance(selector, dict):
            return None, _invalid_argument("canvas must be a selector dict")
        widget, diagnostics = ui.find_widget({"scope": "any", **selector})
        if widget is None:
            if diagnostics.get("reason") == "invalid_selector":
                # selector の書き間違い。待っても直らないので、「無い」と分ける
                return None, failure(
                    "invalid_selector", diagnostics.get("message"), diagnostics=diagnostics
                )
            return None, failure("canvas_not_found", diagnostics=diagnostics)
        if not isinstance(widget, _map_canvas_class()):
            return None, failure("not_a_map_canvas", widget=ui.widget_summary(widget))
        canvas = widget
    else:
        if iface is None:
            return None, failure("canvas_not_found", "this QGIS has no window (headless)")
        canvas = iface.mapCanvas()
    if not canvas.isEnabled():
        return None, failure("widget_disabled", widget=ui.widget_summary(canvas))
    return canvas, None


def _source_transform(canvas: Any, crs: Any) -> tuple[Any, dict | None]:
    """``crs`` の座標をキャンバスの CRS に直す変換（``crs`` が無ければ None）。"""
    if crs is None:
        return None, None
    from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsProject

    source = QgsCoordinateReferenceSystem(str(crs))
    if not source.isValid():
        return None, _invalid_argument(f"unknown crs: {crs!r}")
    destination = canvas.mapSettings().destinationCrs()
    return QgsCoordinateTransform(source, destination, QgsProject.instance()), None


def _to_pixel(canvas: Any, point: tuple[float, float], transform: Any, pixel_mode: bool) -> QPointF:
    """地図の点（か画素）を、今の地図で viewport の画素にする。"""
    if pixel_mode:
        return QPointF(point[0], point[1])
    from qgis.core import QgsPointXY

    xy = QgsPointXY(point[0], point[1])
    if transform is not None:
        xy = transform.transform(xy)
    pixel = canvas.getCoordinateTransform().transform(xy)
    return QPointF(pixel.x(), pixel.y())


def _inside(viewport: Any, pos: QPointF) -> bool:
    # マップツールが受けるのは丸めた整数の画素（QMouseEvent::pos()）なので、それで見る
    point = pos.toPoint()
    return 0 <= point.x() < viewport.width() and 0 <= point.y() < viewport.height()


def _describe_points(canvas: Any, pixels: list[QPointF], action: str, result: dict) -> None:
    """送る画素と、マップツールが受け取る地図の点を戻り値に入れる。

    マップツールは ``QgsMapMouseEvent`` の整数の画素から地図の点を求めるので、
    ``toPoint()`` してから ``toMapCoordinates``（利用側の確かめと同じ計算）。
    """

    def map_point(pos: QPointF) -> list[float]:
        xy = canvas.getCoordinateTransform().toMapCoordinates(pos.toPoint())
        return [xy.x(), xy.y()]

    if action == "drag":
        result["pixels"] = [[p.x(), p.y()] for p in pixels]
        result["map_points"] = [map_point(p) for p in pixels]
    else:
        result["pixel"] = [pixels[0].x(), pixels[0].y()]
        result["map_point"] = map_point(pixels[0])


def _extent(canvas: Any) -> list[float]:
    e = canvas.extent()
    return [e.xMinimum(), e.yMinimum(), e.xMaximum(), e.yMaximum()]


def _map_tool_name(canvas: Any) -> str | None:
    tool = canvas.mapTool()
    return type(tool).__name__ if tool is not None else None


def _canvas_summary(canvas: Any) -> dict:
    summary = ui.widget_summary(canvas)
    summary["size"] = [canvas.viewport().width(), canvas.viewport().height()]
    return summary


def _canvas_of(widget: Any) -> Any:
    """``widget`` がキャンバス（かその viewport）なら、そのキャンバス。"""
    cls = _map_canvas_class()
    if isinstance(widget, cls):
        return widget
    parent = widget.parent() if widget is not None else None
    return parent if isinstance(parent, cls) else None


# ============================================================
# イベントを送る
# ============================================================


def _send_mouse(
    canvas: Any,
    action: str,
    pixels: list[QPointF],
    button: Any,
    modifiers: Any,
    *,
    steps: int,
    delta: int,
) -> None:
    viewport = canvas.viewport()

    def mouse(kind: Any, pos: QPointF, which: Any, held: Any) -> None:
        # globalPos は整数の点から（global の位置で出るメニューなどのため）
        global_pos = QPointF(viewport.mapToGlobal(pos.toPoint()))
        QApplication.sendEvent(viewport, QMouseEvent(kind, pos, global_pos, which, held, modifiers))

    def move(pos: QPointF, held: Any = Qt.MouseButton.NoButton) -> None:
        mouse(QEvent.Type.MouseMove, pos, Qt.MouseButton.NoButton, held)

    def press(pos: QPointF) -> None:
        mouse(QEvent.Type.MouseButtonPress, pos, button, button)

    def release(pos: QPointF) -> None:
        mouse(QEvent.Type.MouseButtonRelease, pos, button, Qt.MouseButton.NoButton)

    first = pixels[0]
    if action == "move":
        move(first)
    elif action == "press":
        move(first)
        press(first)
    elif action == "release":
        release(first)
    elif action == "click":
        move(first)
        press(first)
        release(first)
    elif action == "double":
        move(first)
        press(first)
        release(first)
        mouse(QEvent.Type.MouseButtonDblClick, first, button, button)
        release(first)
    elif action == "drag":
        move(first)
        press(first)
        for n in range(1, len(pixels)):
            start, end = pixels[n - 1], pixels[n]
            for i in range(1, steps + 1):
                t = i / (steps + 1)
                move(
                    QPointF(
                        start.x() + (end.x() - start.x()) * t, start.y() + (end.y() - start.y()) * t
                    ),
                    button,
                )
            move(end, button)
        release(pixels[-1])
    elif action == "wheel":
        move(first)
        global_pos = QPointF(viewport.mapToGlobal(first.toPoint()))
        QApplication.sendEvent(
            viewport,
            QWheelEvent(
                first,
                global_pos,
                QPoint(0, 0),
                QPoint(0, _WHEEL_STEP * delta),
                Qt.MouseButton.NoButton,
                modifiers,
                Qt.ScrollPhase.NoScrollPhase,
                False,
            ),
        )


def _resolve_key_target(spec: Any, canvas_selector: Any, iface: Any) -> tuple[Any, dict | None]:
    """キーの送り先。``"focus"`` は送る時点のフォーカスで決めるので関数を返す。

    ``"focus"`` でフォーカスのある部品が無ければ ``no_focus_widget``（ADR-0007 D4）。
    これまではキャンバスへ回したが、``fill`` のあとはフォーカスが無いので、欄に送った
    つもりのキーが黙ってキャンバスのマップツールに届いていた。
    """
    if spec == "canvas":
        return _resolve_canvas(canvas_selector, iface)
    if spec == "focus":
        if real(QApplication.focusWidget()) is None:
            return None, _no_focus_widget()
        return lambda: real(QApplication.focusWidget()), None
    if isinstance(spec, dict):
        widget, error = ui.resolve_actionable_widget(spec, operation="press")
        if error is not None:
            return None, error
        if isinstance(widget, QAction):
            return None, failure(
                "unsupported_widget_type",
                "a menu item or action does not take keys; click it instead",
                widget=ui.widget_summary(widget),
            )
        return widget, None
    return None, _invalid_argument(f"target must be 'canvas', 'focus' or a selector, not {spec!r}")


def _key_code(name: Any) -> Any:
    if not isinstance(name, str) or not name:
        return None
    if len(name) == 1:
        return _char_key(name)
    return getattr(Qt.Key, f"Key_{name}", None)


def _char_key(ch: str) -> int:
    """1 文字のキーの番号。ASCII の印字できる文字は Qt の番号が大文字の番号と同じ。

    それ以外（かな・漢字など）は 0（キーの番号なし）で、文字は text で届く。
    ``Qt.Key_unknown`` は 0x01ffffff で、0 とは別。
    """
    upper = ch.upper()
    if len(upper) == 1 and 0x20 <= ord(upper) < 0x7F:
        return ord(upper)
    return 0


# 打つ文字のうち、キーで送るもの（改行は Return、タブは Tab）
_CONTROL_CHARS = {"\n": ("Key_Return", "\r"), "\r": ("Key_Return", "\r"), "\t": ("Key_Tab", "\t")}


def _char_stroke(ch: str, modifiers: Any) -> tuple[int, str, Any]:
    """打つ 1 文字を ``(キーの番号, 文字, 修飾キー)`` にする。

    改行・タブはそのキーにする（``returnPressed`` を待つ欄に届くように）。大文字は、
    人が打つときと同じく Shift を付ける。
    """
    if ch in _CONTROL_CHARS:
        name, key_text = _CONTROL_CHARS[ch]
        return getattr(Qt.Key, name), key_text, modifiers
    if ch.isalpha() and ch.isupper() and ch.isascii():
        return _char_key(ch), ch, modifiers | Qt.KeyboardModifier.ShiftModifier
    return _char_key(ch), ch, modifiers


def _key_text(name: str) -> str:
    """名前で押すキーが文字を持つなら、その文字（1 文字の名前と Space）。"""
    if len(name) == 1:
        return name
    if name == "Space":
        return " "
    return ""


# ============================================================
# 引数
# ============================================================


def _parse_modifiers(raw: Any) -> tuple[Any, dict | None]:
    combined = Qt.KeyboardModifier.NoModifier
    if raw is None:
        return combined, None
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return None, _invalid_argument(f"modifiers must be a list, not {raw!r}")
    for name in raw:
        if name not in _MODIFIERS:
            return None, _invalid_argument(
                f"modifiers must be from {tuple(_MODIFIERS)}, not {name!r}"
            )
        combined = combined | _MODIFIERS[name]
    return combined, None


def _as_point(raw: Any) -> tuple[float, float] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    x, y = raw
    if isinstance(x, bool) or isinstance(y, bool):
        return None
    if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
        return None
    if not math.isfinite(x) or not math.isfinite(y):
        return None
    return float(x), float(y)


def _invalid_argument(message: str) -> dict:
    return failure("invalid_argument", message)
