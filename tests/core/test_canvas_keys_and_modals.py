"""キャンバスへの操作とモーダル、打つ文字の届く先（Qt は代役）。

本物の Qt での動きは ``test_canvas_tools_integration.py``。
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from qgis_puppeteer.errors import failure

from tests.core._fake_qgis import FakeSignal, fake_qgis


class _Mod(enum.IntFlag):
    NoModifier = 0
    ShiftModifier = 1
    ControlModifier = 2
    AltModifier = 4
    MetaModifier = 8


class _Hidden:
    """修飾キーを戻すために作る、画面に出ない部品（``QWidget()``）。"""


class _ActivationUnavailable(RuntimeError):
    pass


class _WidgetGone(RuntimeError):
    pass


class _Widget:
    """受けたキーを ``got`` に残す部品。``on_key`` は、そのキーで起きること。"""

    def __init__(self, name: str, in_modal: bool = False) -> None:
        self.name = name
        self.in_modal = in_modal
        self.got: list[str] = []
        self.on_key: dict[str, Callable[[], None]] = {}
        self.destroyed = FakeSignal()
        self.top: Any = self

    def window(self) -> Any:
        return self.top

    def parent(self) -> None:
        return None

    def isEnabled(self) -> bool:  # noqa: N802
        return True

    def isVisible(self) -> bool:  # noqa: N802
        return True

    def isAncestorOf(self, _other: Any) -> bool:  # noqa: N802
        return False

    def windowTitle(self) -> str:  # noqa: N802
        return ""

    def focusProxy(self) -> None:  # noqa: N802
        return None

    def findChildren(self, *_: Any) -> list[Any]:  # noqa: N802
        return []


class _Point:
    def __init__(self, x: float, y: float) -> None:
        self._x, self._y = x, y

    def x(self) -> float:
        return self._x

    def y(self) -> float:
        return self._y

    def toPoint(self) -> _Point:  # noqa: N802
        return self


class _Action:
    """``QAction``。キーは受けない。"""


class _Canvas(_Widget):
    def viewport(self) -> Any:
        return SimpleNamespace(width=lambda: 100, height=lambda: 100)

    def mapTool(self) -> None:  # noqa: N802
        return None

    def mapUnitsPerPixel(self) -> float:  # noqa: N802
        return 1.0


_KEYS = SimpleNamespace(
    Key_Return=1, Key_Tab=2, Key_Escape=3, Key_Space=4, Key_Control=5, Key_unknown=0x01FFFFFF
)


class _World:
    """フォーカスとモーダルの状態、積んだ処理、送ったマウスの操作。"""

    def __init__(self) -> None:
        self.focus: _Widget | None = None
        self.modal = False
        self.queued: list[Callable[[], Any]] = []
        self.mouse: list[str] = []
        self.modifiers = _Mod.NoModifier
        self.seen: list[_Mod] = []  # キーを受けたときの、グローバルな修飾キー
        self.timers: list[Callable[[], None]] = []
        self.active: Any = None
        self.popup: Any = None
        self.activation: Callable[[Any], None] = self.activate

    def activate(self, window: Any) -> None:
        self.active = window

    def send(self, widget: Any, event: tuple[str, str, _Mod]) -> None:
        kind, text, modifiers = event
        if kind == "press":
            # Qt は、部品に送った KeyPress でだけグローバルな修飾キーを書く
            self.modifiers = modifiers
        if isinstance(widget, _Hidden):
            return
        self.seen.append(self.modifiers)
        if kind == "press":
            widget.got.append(text)
            widget.on_key.get(text, lambda: None)()
        else:
            widget.got.append(f"{text} up")

    def covered(self, widget: _Widget) -> bool:
        return self.modal and not widget.in_modal


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    w = _World()

    def resolve(selector: dict, *, operation: str) -> tuple[Any, None]:
        assert operation == "press"
        return selector["widget"], None

    def click(widget: _Widget) -> None:
        if widget.name != "no_focus":
            w.focus = widget

    app = SimpleNamespace(
        sendEvent=w.send,
        focusWidget=lambda: w.focus,
        activeWindow=lambda: w.active,
        activePopupWidget=lambda: w.popup,
        keyboardModifiers=lambda: w.modifiers,
    )
    ui = {
        "is_not_covered_by_modal": lambda widget: not w.covered(widget),
        "blocked_result": lambda widget, _operation: (
            failure("widget_covered") if w.covered(widget) else None
        ),
        "widget_summary": lambda widget: {"object_name": widget.name},
        "resolve_actionable_widget": resolve,
        "find_widget": lambda selector: (selector["widget"], None),
        "is_index": lambda value: isinstance(value, int),
        "covered_point": lambda *_: None,
        "focus_like_a_click": click,
        "WidgetGone": _WidgetGone,
        "remember_secret_fields": lambda _window: None,
        "reveal": lambda _widget: None,
        "activate_window": lambda widget: w.activation(widget.window()),
        "WindowActivationUnavailable": _ActivationUnavailable,
        "is_secret_widget": lambda widget: widget.name == "password",
    }
    event = SimpleNamespace(KeyPress="press", KeyRelease="release")
    fakes = {
        "qgis.PyQt.QtCore": {
            "QEvent": SimpleNamespace(Type=event),
            "QPointF": _Point,
            "QObject": SimpleNamespace(disconnect=lambda c: c[0].disconnect(c[1])),
            "QTimer": SimpleNamespace(singleShot=lambda _ms, fn: w.timers.append(fn)),
            "Qt": SimpleNamespace(
                KeyboardModifier=_Mod, MouseButton=MagicMock(), Key=_KEYS, ScrollPhase=MagicMock()
            ),
        },
        "qgis.PyQt.QtGui": {
            "QKeyEvent": lambda kind, _key, modifiers, text: (kind, text, modifiers)
        },
        "qgis.PyQt.QtWidgets": {"QApplication": app, "QWidget": _Hidden, "QAction": _Action},
        "qgis.gui": {"QgsMapCanvas": _Canvas},
        "ui": ui,
        "queued": {"run_later": lambda fn, **_: w.queued.append(fn)},
    }
    with fake_qgis(fakes) as load:
        tools = load("canvas_tools")
        monkeypatch.setattr(
            tools, "_send_mouse", lambda _c, action, *_a, **_k: w.mouse.append(action)
        )
        monkeypatch.setattr(tools, "_describe_points", lambda *_: None)
        monkeypatch.setattr(tools, "_extent", lambda _canvas: [])
        w.press_key = tools.press_key  # type: ignore[attr-defined]
        w.canvas_mouse = tools.canvas_mouse  # type: ignore[attr-defined]
        yield w


def _typed(widget: _Widget) -> str:
    return "".join(text for text in widget.got if not text.endswith(" up"))


CLICK = {"point": [1, 1], "pixel": True}


class TestModal:
    def test_the_canvas_behind_a_modal_is_refused(self, world: Any) -> None:
        canvas = _Canvas("main")
        iface = SimpleNamespace(mapCanvas=lambda: canvas)
        world.modal = True
        for wait in (True, False):
            result = world.canvas_mouse({**CLICK, "wait": wait}, iface)
            assert result["error"] == "widget_covered"
            result = world.press_key({"key": "Escape", "wait": wait}, iface)
            assert result["error"] == "widget_covered"
        assert (world.mouse, canvas.got, world.queued) == ([], [], [])

    def test_a_canvas_in_the_modal_is_not_refused(self, world: Any) -> None:
        canvas = _Canvas("inside", in_modal=True)
        world.modal = True
        selector = {"widget": canvas}
        assert world.canvas_mouse({**CLICK, "canvas": selector})["success"] is True
        assert world.press_key({"key": "a", "canvas": selector})["success"] is True
        assert world.mouse == ["click"]
        assert _typed(canvas) == "a"

    def test_a_queued_operation_looks_again_when_it_runs(self, world: Any) -> None:
        canvas = _Canvas("main")
        iface = SimpleNamespace(mapCanvas=lambda: canvas)
        assert world.canvas_mouse({**CLICK, "wait": False}, iface)["queued"] is True
        assert world.press_key({"key": "a", "wait": False}, iface)["queued"] is True
        world.modal = True
        assert [run()["error"] for run in world.queued] == ["widget_covered"] * 2
        assert (world.mouse, canvas.got) == ([], [])

    def test_the_focus_behind_a_modal_is_refused(self, world: Any) -> None:
        world.focus = _Widget("edit")
        world.modal = True
        result = world.press_key({"text": "a", "target": "focus"})
        assert result["error"] == "widget_covered"


class TestTyping:
    @pytest.mark.parametrize("by", ["focus", "selector"])
    def test_what_follows_a_tab_goes_to_the_next_field(self, world: Any, by: str) -> None:
        first, second = _Widget("first"), _Widget("second")
        first.on_key["\t"] = lambda: setattr(world, "focus", second)
        world.focus = first
        target = "focus" if by == "focus" else {"widget": first}
        result = world.press_key({"text": "ab\tcd", "target": target})
        assert result["success"] is True, result
        assert _typed(first) == "ab\t"
        assert _typed(second) == "cd"
        assert first.destroyed.slots == second.destroyed.slots == []

    @pytest.mark.parametrize("modal", [False, True])
    def test_a_password_field_on_the_way_is_reported(self, world: Any, modal: bool) -> None:
        """自動で次の欄へ移る画面でも、操作の記録が打った文字を伏せられるようにする。"""
        first, password = _Widget("first"), _Widget("password")
        last = _Widget("last")
        first.on_key["1"] = lambda: setattr(world, "focus", password)

        def after_password() -> None:
            world.focus, world.modal = last, modal

        password.on_key["2"] = after_password
        world.focus = first
        result = world.press_key({"text": "123", "target": "focus"})
        assert result["success"] is not modal
        assert (result["details"] if modal else result)["masked"] is True
        world.focus, world.modal = first, False
        first.on_key = {}
        assert "masked" not in world.press_key({"text": "123", "target": "focus"})

    def test_a_widget_without_focus_gets_everything(self, world: Any) -> None:
        widget, other = _Widget("no_focus"), _Widget("other")
        world.focus = other
        assert world.press_key({"text": "ab", "target": {"widget": widget}})["success"] is True
        assert (_typed(widget), _typed(other)) == ("ab", "")

    def test_the_canvas_gets_everything(self, world: Any) -> None:
        canvas = _Canvas("main")
        world.focus = _Widget("edit")
        iface = SimpleNamespace(mapCanvas=lambda: canvas)
        assert world.press_key({"text": "ab"}, iface)["success"] is True
        assert _typed(canvas) == "ab"

    def test_the_window_closes_on_return(self, world: Any) -> None:
        """閉じて消えた部品には、離すキーも続きの文字も送らない。"""
        edit = _Widget("edit")

        def close() -> None:
            world.focus = None
            edit.destroyed.emit()

        edit.on_key["\r"] = close
        world.focus = edit
        result = world.press_key({"text": "a\nb", "target": "focus"})
        assert result["error"] == "no_focus_widget"
        assert result["details"]["keys_sent"] == 2
        assert edit.got == ["a", "a up", "\r"]

        edit.got = []
        world.focus = edit
        assert world.press_key({"text": "a\n", "target": "focus"})["success"] is True

    def test_a_deleted_widget_without_focus(self, world: Any) -> None:
        widget = _Widget("no_focus")
        widget.on_key["a"] = widget.destroyed.emit
        result = world.press_key({"text": "ab", "target": {"widget": widget}})
        assert (result["error"], result["details"]["keys_sent"]) == ("widget_gone", 1)
        assert widget.got == ["a"]

    def test_a_key_that_opens_a_modal(self, world: Any) -> None:
        """モーダルが開いたら、裏のキャンバスへは続きを打たない。"""
        canvas = _Canvas("main")
        canvas.on_key["a"] = lambda: setattr(world, "modal", True)
        iface = SimpleNamespace(mapCanvas=lambda: canvas)
        result = world.press_key({"text": "ab"}, iface)
        assert (result["error"], result["details"]["keys_sent"]) == ("widget_covered", 1)
        assert _typed(canvas) == "a"


class TestModifiers:
    """送ったキーの修飾キーを、Qt のグローバルな状態に残さない（B12）。"""

    @pytest.fixture
    def canvas(self, world: Any) -> Any:
        canvas = _Canvas("main")
        world.iface = SimpleNamespace(mapCanvas=lambda: canvas)
        return canvas

    def test_a_tap_gives_them_back(self, world: Any, canvas: Any) -> None:
        sent = {"key": "s", "modifiers": ["ctrl"]}
        assert world.press_key(sent, world.iface)["success"] is True
        assert world.seen == [_Mod.ControlModifier] * 2  # 受ける側には押したまま見える
        assert world.modifiers == _Mod.NoModifier
        assert canvas.got == ["s", "s up"]  # 戻すための KeyPress は届かない

    def test_a_capital_at_the_end(self, world: Any, canvas: Any) -> None:
        world.press_key({"text": "aB"}, world.iface)
        assert world.modifiers == _Mod.NoModifier

    def test_what_was_there_before_comes_back(self, world: Any, canvas: Any) -> None:
        world.modifiers = _Mod.AltModifier  # 人が押している
        world.press_key({"text": "aB"}, world.iface)
        assert world.modifiers == _Mod.AltModifier

    def test_the_receiver_goes_away(self, world: Any, canvas: Any) -> None:
        canvas.on_key["s"] = canvas.destroyed.emit
        world.press_key({"key": "s", "modifiers": ["ctrl"]}, world.iface)
        assert canvas.got == ["s"]
        assert world.modifiers == _Mod.NoModifier

    def test_typing_that_stops_half_way(self, world: Any, canvas: Any) -> None:
        canvas.on_key["A"] = lambda: setattr(world, "modal", True)
        result = world.press_key({"text": "Ab"}, world.iface)
        assert result["details"]["keys_sent"] == 1
        assert world.modifiers == _Mod.NoModifier

    def test_a_dialog_the_key_opens_does_not_see_them(self, world: Any, canvas: Any) -> None:
        """``exec()`` の間は送る処理が終わらないので、その中のイベントループで戻す。"""
        during = []

        def exec_a_dialog() -> None:
            world.timers.pop()()
            during.append(world.modifiers)

        canvas.on_key["s"] = exec_a_dialog
        world.press_key({"key": "s", "modifiers": ["ctrl"]}, world.iface)
        assert during == [_Mod.NoModifier]
        assert world.modifiers == _Mod.NoModifier

    def test_a_late_timer_changes_nothing(self, world: Any, canvas: Any) -> None:
        world.press_key({"key": "s", "modifiers": ["ctrl"]}, world.iface)
        world.press_key({"key": "Space", "action": "press", "modifiers": ["ctrl"]}, world.iface)
        for fire in world.timers:
            fire()
        assert world.modifiers == _Mod.ControlModifier

    def test_real_input_in_between_is_left_alone(self, world: Any, canvas: Any) -> None:
        canvas.on_key["s"] = lambda: setattr(world, "modifiers", _Mod.AltModifier)
        world.press_key({"key": "s", "modifiers": ["ctrl"]}, world.iface)
        assert world.modifiers == _Mod.AltModifier

    def test_a_held_key_keeps_them_until_the_release(self, world: Any, canvas: Any) -> None:
        held = {"key": "Space", "modifiers": ["ctrl"]}
        world.press_key({**held, "action": "press"}, world.iface)
        assert world.modifiers == _Mod.ControlModifier
        world.press_key({"text": "B"}, world.iface)  # 間の操作は、押したままに戻す
        assert world.modifiers == _Mod.ControlModifier
        world.press_key({**held, "action": "release"}, world.iface)
        assert world.modifiers == _Mod.NoModifier

    def test_two_held_keys(self, world: Any, canvas: Any) -> None:
        def key(name: str, action: str, modifier: str) -> None:
            world.press_key({"key": name, "action": action, "modifiers": [modifier]}, world.iface)

        key("a", "press", "ctrl")
        key("b", "press", "shift")
        key("b", "release", "shift")
        assert world.modifiers == _Mod.ControlModifier
        key("a", "release", "ctrl")
        assert world.modifiers == _Mod.NoModifier

    def test_a_held_key_whose_widget_went_away(self, world: Any, canvas: Any) -> None:
        held = {"key": "Space", "modifiers": ["ctrl"]}
        world.press_key({**held, "action": "press"}, world.iface)
        world.modal = True  # 送り先に届かなくなってから離す
        result = world.press_key({**held, "action": "release"}, world.iface)
        assert result["error"] == "widget_covered"
        assert world.modifiers == _Mod.NoModifier

        world.modal = False
        canvas.on_key[" "] = canvas.destroyed.emit  # 押した時に消えた
        world.press_key({**held, "action": "press"}, world.iface)
        assert world.modifiers == _Mod.NoModifier


class TestShortcutsOfTheCanvas:
    """QGIS が後ろにあっても、キャンバスへのショートカットが効くようにする（B19）。"""

    @pytest.fixture
    def canvas(self, world: Any) -> Any:
        canvas = _Canvas("main")
        canvas.top = _Widget("window")
        world.iface = SimpleNamespace(mapCanvas=lambda: canvas)
        return canvas

    @pytest.mark.parametrize("wait", [True, False])
    def test_the_window_is_active_when_the_key_arrives(
        self, world: Any, canvas: Any, wait: bool
    ) -> None:
        active = []
        canvas.on_key["z"] = lambda: active.append(world.active)
        world.focus = field = _Widget("field")
        sent = {"key": "z", "modifiers": ["ctrl"], "wait": wait}
        result = world.press_key(sent, world.iface)
        if not wait:
            assert world.active is None
            assert world.queued[0]() is None
        else:
            assert result["active_window"]["object_name"] == "window"
        assert "warning" not in result
        assert active == [canvas.top]
        assert world.focus is field  # フォーカスは移さない

    def test_a_release_does_not_activate(self, world: Any, canvas: Any) -> None:
        world.press_key({"key": "Space", "action": "release"}, world.iface)
        assert world.active is None

    def test_a_window_that_cannot_be_made_active(self, world: Any, canvas: Any) -> None:
        def unavailable(_window: Any) -> None:
            raise _ActivationUnavailable("no setActiveWindow")

        for activation in (unavailable, lambda _window: None):
            world.activation = activation
            canvas.got = []
            result = world.press_key({"key": "z"}, world.iface)
            assert result["success"] is True
            assert "shortcuts do not fire" in result["warning"]
            assert canvas.got == ["z", "z up"]

    def test_an_open_popup_is_left_alone(self, world: Any, canvas: Any) -> None:
        world.popup = _Widget("menu")
        result = world.press_key({"key": "z"}, world.iface)
        assert "popup" in result["warning"]
        assert world.active is None

    def test_activating_opens_a_modal(self, world: Any, canvas: Any) -> None:
        """前の窓の欄の確定が確認の窓を開いたら、裏のキャンバスへは送らない。"""
        world.activation = lambda _window: setattr(world, "modal", True)
        result = world.press_key({"key": "z"}, world.iface)
        assert result["error"] == "widget_covered"
        assert canvas.got == []


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_a_point_that_is_not_finite_is_refused(world: Any, bad: float) -> None:
    iface = SimpleNamespace(mapCanvas=lambda: _Canvas("main"))
    assert world.canvas_mouse({"point": [bad, 1]}, iface)["error"] == "invalid_argument"
    assert world.mouse == []
