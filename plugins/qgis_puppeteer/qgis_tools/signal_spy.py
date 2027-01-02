"""Qt 信号 spy（ADR-0002 Roadmap "Worker test handler 追加"）。

Worker 内で Qt の ``pyqtBoundSignal`` を購読し、emission 履歴を test 側から
照会できるようにする。Playwright の ``page.waitForEvent`` 風の API を
``test.signal_spy_*`` namespace で公開する。

## 提供する機能（pure Python レイヤー）

- ``SpyRegistry``: spy の生成 / 取得 / 解放を id ベースで管理
- ``Spy``: signal に connect される実体。emissions（dict のリスト）を保持
- ``serialize_args(args)``: Qt 側 emission の引数 tuple を JSON safe 化

Qt 依存（``QApplication`` / ``QObject`` / ``QEventLoop``）は本モジュールでは
最小化し、handler 側（``handlers.py``）で widget 解決と event loop spin を行う。

## test 側 API（``handlers.py`` 経由）

- ``test.signal_spy_start(selector, signal, scope?)`` → ``{spy_id, count}``
- ``test.signal_spy_get_emissions(spy_id, since_index?)``
  → ``{found, count, emissions, next_index, dropped}``
- ``test.signal_spy_count(spy_id)`` → ``{count}``
- ``test.signal_spy_stop(spy_id)`` → ``{ok}``
- ``test.wait_for_signal(selector, signal, timeout_ms?, scope?)``
  → ``{fired, args}``（blocking）

冪等性 / 多重 connect 防止: ``signal_spy_start`` で同じ widget+signal の組に対し
2 回呼ぶと別 spy_id を返し、それぞれ独立に履歴を持つ。
"""

from __future__ import annotations

import contextlib
import itertools
import logging
from collections.abc import Callable
from typing import Any

from qgis_puppeteer.errors import failure
from qgis_puppeteer.masking import MASK

logger = logging.getLogger("qgis_puppeteer.signal_spy")


def serialize_args(args: tuple[Any, ...]) -> list[Any]:
    """Qt signal の args tuple を JSON safe な list に変換する。

    Qt の primitive（int / float / bool / str / None）はそのまま、QString は str
    化、それ以外は ``repr()`` で文字列化する（``QObject`` / ``QVariant`` 等の
    runtime オブジェクトを wire 上で安全に表現するため）。
    """
    out: list[Any] = []
    for a in args:
        if a is None or isinstance(a, (bool, int, float, str)):
            out.append(a)
        elif isinstance(a, (list, tuple)):
            out.append(list(serialize_args(tuple(a))))
        elif isinstance(a, dict):
            out.append({str(k): _safe_repr(v) for k, v in a.items()})
        else:
            out.append(_safe_repr(a))
    return out


def emission_record(args: tuple[Any, ...], *, secret: bool) -> dict[str, Any]:
    """発火 1 回の記録。パスワード欄の信号なら、引数（入れた文字など）を伏せる。"""
    if secret:
        return {"args": [MASK] * len(args), "masked": True}
    return {"args": serialize_args(args)}


def _safe_repr(value: Any) -> str:
    try:
        return repr(value)
    except Exception:  # noqa: BLE001
        return "<unrepresentable>"


class Spy:
    """1 つの Qt signal に connect された emission レコーダ。

    ``signal.connect(spy.handle)`` で connect される。``handle(*args, **kwargs)``
    の形なので、ほぼ任意の Qt signal に汎用接続できる。

    ``emissions`` は dict のリスト（each: ``{"args": [...], "kwargs": {...}}``）。
    数千 emission オーダーまでは普通に保持する想定（必要なら ``max_emissions``
    で上限を付けて古いものから drop することも可能）。``count`` は捨てた分も入れた
    発火の回数、``dropped`` は捨てた数。
    """

    def __init__(
        self,
        *,
        spy_id: int,
        selector: dict[str, Any],
        signal_name: str,
        max_emissions: int | None = None,
        is_secret: Callable[[], bool] = lambda: False,
    ) -> None:
        self.spy_id = spy_id
        # 発火のたびに確かめる（パスワード欄は、あとから表示に切り替えられる）
        self._is_secret = is_secret
        self.selector = selector
        self.signal_name = signal_name
        self.max_emissions = max_emissions
        self.emissions: list[dict[str, Any]] = []
        self.count = 0
        # disconnect 用に bound signal を保持（None なら未接続）
        self._signal: Any | None = None

    @property
    def dropped(self) -> int:
        """上限を超えて捨てた数。``emissions[0]`` の通し番号（0 始まり）でもある。"""
        return self.count - len(self.emissions)

    def handle(self, *args: Any, **kwargs: Any) -> None:
        """signal が emit された時に呼ばれる slot 本体。"""
        try:
            secret = self._is_secret()
        except RuntimeError:  # 部品がもう無い（destroyed など）。発火は数え、中身は伏せる
            secret = True
        record = emission_record(args, secret=secret)
        if kwargs:
            record["kwargs"] = {
                str(k): MASK if secret else _safe_repr(v) for k, v in kwargs.items()
            }
        self.emissions.append(record)
        self.count += 1
        if self.max_emissions is not None and len(self.emissions) > self.max_emissions:
            # 先頭を drop（FIFO）。max_emissions=N なら N+1 になった瞬間 1 件捨てる
            self.emissions.pop(0)

    def attach(self, signal: Any) -> None:
        """``signal.connect(self.handle)`` を呼んで bound signal を覚える。"""
        signal.connect(self.handle)
        self._signal = signal

    def detach(self) -> None:
        """connect を解除する。disconnect 失敗（既に切れている / wrapped C++ object 削除済）
        は握り潰す（teardown は best-effort）。"""
        if self._signal is None:
            return
        with contextlib.suppress(TypeError, RuntimeError):
            self._signal.disconnect(self.handle)
        self._signal = None


class SpyRegistry:
    """``Spy`` の生成と id 管理。プロセス内 singleton 想定（thread safe ではない、
    Qt の event loop スレッドからのみアクセス）。"""

    def __init__(self) -> None:
        self._counter = itertools.count(1)
        self._by_id: dict[int, Spy] = {}

    def create(
        self,
        *,
        selector: dict[str, Any],
        signal_name: str,
        max_emissions: int | None = None,
        is_secret: Callable[[], bool] = lambda: False,
    ) -> Spy:
        spy_id = next(self._counter)
        spy = Spy(
            spy_id=spy_id,
            selector=selector,
            signal_name=signal_name,
            max_emissions=max_emissions,
            is_secret=is_secret,
        )
        self._by_id[spy_id] = spy
        return spy

    def get(self, spy_id: int) -> Spy | None:
        return self._by_id.get(int(spy_id))

    def remove(self, spy_id: int) -> bool:
        spy = self._by_id.pop(int(spy_id), None)
        if spy is not None:
            spy.detach()
            return True
        return False

    def clear(self) -> None:
        for spy in list(self._by_id.values()):
            spy.detach()
        self._by_id.clear()

    def __len__(self) -> int:
        return len(self._by_id)


# ============================================================
# プロセス内 singleton（handlers.py から参照される）
# ============================================================

_REGISTRY = SpyRegistry()


def get_registry() -> SpyRegistry:
    return _REGISTRY


def release() -> None:
    """全部の spy を signal から外す（プラグインを外すとき）。"""
    _REGISTRY.clear()


# ============================================================
# 公開 helper（handlers.py から呼ぶ薄い wrapper）
# ============================================================


def not_matched(diagnostics: dict[str, Any] | None, **empty: Any) -> dict[str, Any]:
    """部品が見つからなかった結果。

    selector の書き間違いなら失敗。「今は無い」だけなら失敗ではなく、``matched: False`` と
    ``empty``（見つからなかったときの、ほかの項目の値）。
    """
    if diagnostics is not None and diagnostics.get("reason") == "invalid_selector":
        return failure("invalid_selector", diagnostics.get("message"), diagnostics=diagnostics)
    return {
        **empty,
        "matched": False,
        "diagnostics": dict(diagnostics) if diagnostics is not None else None,
    }


def start_spy(
    *,
    widget_resolver: Callable[[dict[str, Any]], Any],
    selector: dict[str, Any],
    signal_name: str,
    max_emissions: int | None = None,
    is_secret: Callable[[Any], bool] = lambda _widget: False,
) -> dict[str, Any]:
    """selector で widget を解決し、``signal_name`` 属性に Spy を connect する。

    ``widget_resolver`` は ``ui.find_widget(selector)`` 相当を期待する
    （戻り値は ``(widget, diagnostics)``）。テスト容易性のため依存注入。
    ``is_secret`` が True を返す widget（パスワード欄）の発火は、引数を伏せて記録する。

    Returns:
        ``{"spy_id": int, "matched": bool, "diagnostics": dict | None}``
        widget 解決失敗時は ``matched=False`` で diagnostics を返す（spy_id は -1）。
        selector の書き間違いなら ``invalid_selector`` の失敗。
        signal 属性が無い場合は ``ValueError`` を raise する。
    """
    widget, diag = widget_resolver(selector)
    if widget is None:
        return not_matched(diag, spy_id=-1)
    signal = getattr(widget, signal_name, None)
    if signal is None or not hasattr(signal, "connect"):
        raise ValueError(
            f"widget {widget!r} does not expose a connectable signal named {signal_name!r}"
        )
    is_secret(widget)  # 伏せ字の欄を覚えておく。あとで「表示」に替わっても伏せる
    spy = _REGISTRY.create(
        selector=selector,
        signal_name=signal_name,
        max_emissions=max_emissions,
        is_secret=lambda: is_secret(widget),
    )
    spy.attach(signal)
    return {"spy_id": spy.spy_id, "matched": True, "diagnostics": None}


def get_emissions(spy_id: int, *, since_index: int = 0) -> dict[str, Any]:
    """spy_id の emissions のうち ``since_index`` 以降のものを返す。

    ``since_index`` に前回の ``next_index`` を渡すと、それ以降の差分だけを取れる。番号は
    spy を始めてからの通し番号で、``max_emissions`` で古いものを捨てても変わらない。
    ``count`` は捨てた分も入れた発火の回数、``dropped`` は捨てた数（``since_index`` より
    大きければ、その差だけ読めなかった）。spy が無ければ ``spy_not_found`` の失敗。
    """
    spy = _REGISTRY.get(spy_id)
    if spy is None:
        # 無い記録を「0 回」と読むと、「発火しないこと」を確かめるテストが必ず通る
        return failure(
            "spy_not_found",
            f"no signal spy with spy_id={spy_id}: it was stopped, or signal_spy_start() found "
            "no widget (matched=False)",
        )
    return {
        "count": spy.count,
        "emissions": spy.emissions[max(int(since_index) - spy.dropped, 0) :],
        "next_index": spy.count,
        "dropped": spy.dropped,
    }


def stop_spy(spy_id: int) -> dict[str, Any]:
    """spy を解除して registry から外す。"""
    ok = _REGISTRY.remove(spy_id)
    return {"ok": ok}
