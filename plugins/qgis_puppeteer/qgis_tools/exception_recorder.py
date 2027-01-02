"""未捕捉 Qt / Python 例外を記録するリングバッファ（ADR-0002 §17.x）。

QGIS / Qt の slot 内で発生した未処理例外は、PyQt5 では `sys.excepthook` 経由で
stderr に出るだけで「テストの pass/fail」には反映されない（slot は C++ 側から
呼ばれるので Python の except に届かない）。これを Worker プロセス内で hook して
リングバッファに溜め、test 側から照会できるようにする。

``sys.excepthook`` に来ない例外が 2 つある。Python のスレッド（``threading.Thread``）の中の
例外は ``threading.excepthook``、``__del__`` などの呼び出し元が無い所の例外は
``sys.unraisablehook`` に来る。どちらも同じ場所に溜める。

## 公開 API

- ``install_excepthook()`` — 1 度だけ呼ぶ。previous hook を chain して保持する
- ``release()`` — 3 つの hook を元に戻す（プラグインを外すとき）
- ``get_recent(limit=None)`` — 蓄積した例外レコードを古い順に返す
- ``record(type_name, message, traceback_text="")`` — hook を通らない失敗を積む
  （後で動かす処理の中で握った例外など。``queued.run_later`` が使う）
- ``clear()`` — バッファをクリア（test setup でリセットする想定）
- ``size_limit()`` — リングバッファの maxlen

## レコード形

```python
{
    "seq": 7,                            # 記録順の通し番号（clear しても戻らない）
    "ts": "2026-05-01T12:34:56.789012",  # ISO 8601 (local time)
    "type": "ValueError",                # exc_type.__name__
    "message": "negative value",         # str(exc_value)
    "traceback": "Traceback (most...)",  # traceback.format_exception 連結
    "thread": "MainThread",               # threading.current_thread().name
}
```

文字列だけを持つ。例外やスレッドのオブジェクトを持つと、利用者のものが解放されなくなる。
``message`` と ``traceback`` の中の秘密は伏せる（接続の例外の文は接続の文字列を含む）。

## 設計方針

- maxlen=200 のリングバッファで「同じ slot から発火する大量例外」が来ても OOM
  にならない（古いものから捨てる）
- previous hook を chain することで、QGIS 標準の stderr 出力 / GDAL 側の追加
  hook を壊さない
- どのスレッドからも積まれるので Lock で守る。ロックを持つ間に GC が走り、``__del__`` の
  例外が同じスレッドで積まれることがあるので、RLock にする（Lock だと QGIS が固まる）
- import 時点では何もせず、`install_excepthook()` の明示呼出が必要（test 環境
  以外で勝手に hook を奪わないため）
"""

from __future__ import annotations

import contextlib
import sys
import threading
import traceback
from collections import deque
from collections.abc import Callable
from datetime import datetime
from types import TracebackType
from typing import Any

from qgis_puppeteer.masking import mask_secrets, mask_traceback

_MAXLEN = 200

_LOCK = threading.RLock()
_BUF: deque[dict[str, Any]] = deque(maxlen=_MAXLEN)
_INSTALLED = False
_DROPPED = False
_SEQ = 0


def _append(item: dict[str, Any]) -> None:
    global _DROPPED, _SEQ
    with _LOCK:
        _SEQ += 1
        item["seq"] = _SEQ  # 粗い時計では、続けて出た同じ例外を時刻で見分けられない
        _DROPPED = _DROPPED or len(_BUF) == _MAXLEN
        _BUF.append(item)


class _Hook:
    """1 つの hook。レコードを積み、previous hook に chain する。

    previous は hook ごとに持つ。1 つの変数に置くと、外して入れ直したときに、後から
    別の人が重ねた hook と互いを呼び続けることがある。
    """

    def __init__(
        self, owner: Any, name: str, describe: Callable[..., dict[str, Any] | None]
    ) -> None:
        self._owner = owner
        self._name = name
        self._describe = describe
        self._active = True
        previous = getattr(owner, name)
        while isinstance(previous, _Hook):  # 二重に積まない
            previous = previous.previous
        self.previous: Any = previous
        setattr(owner, name, self)

    def __call__(self, *args: Any) -> None:
        if self._active:
            try:
                item = self._describe(*args)
            except Exception:  # noqa: BLE001 - hook 自身が落ちると無限再帰になるので握る
                item = _make_record(
                    "<recorder_error>", "exception_recorder failed to format the record", ""
                )
            if item is not None:
                _append(item)
        # previous hook に chain（stderr 出力 / KeyboardInterrupt 標準処理を壊さない）
        if self.previous is not None:
            with contextlib.suppress(Exception):
                self.previous(*args)

    def remove(self) -> None:
        """元に戻す。後から別の hook が重なっていれば、積むのだけをやめて素通しにする。"""
        self._active = False
        if getattr(self._owner, self._name, None) is self:
            setattr(self._owner, self._name, self.previous)


_HOOKS: list[_Hook] = []


def install_excepthook() -> bool:
    """3 つの hook を入れて、未捕捉例外を内部バッファに積むようにする。

    冪等：2 回目以降は何もせず ``False`` を返す。previous hook は内部に保持し、
    本 hook の処理が終わった後に chain して呼ぶ（stderr 出力等の既存挙動を壊さない）。

    Returns:
        ``True``: 今回新規にインストールした
        ``False``: 既にインストール済み
    """
    global _INSTALLED
    if _INSTALLED:
        return False
    _HOOKS[:] = [
        _Hook(sys, "excepthook", _describe_uncaught),
        _Hook(threading, "excepthook", _describe_thread),
        _Hook(sys, "unraisablehook", _describe_unraisable),
    ]
    _INSTALLED = True
    return True


def release() -> bool:
    """入れた hook を元に戻す。溜めたレコードは残す。入れていなければ ``False``。"""
    global _INSTALLED
    if not _INSTALLED:
        return False
    for hook in _HOOKS:
        hook.remove()
    _HOOKS.clear()
    _INSTALLED = False
    return True


def _describe_uncaught(
    exc_type: type[BaseException] | None,
    exc_value: BaseException | None,
    exc_tb: TracebackType | None,
) -> dict[str, Any]:
    return _make_record(
        exc_type.__name__ if exc_type is not None else "<unknown>",
        _safe_str(exc_value),
        "".join(traceback.format_exception(exc_type, exc_value, exc_tb)),
    )


def _describe_thread(args: Any) -> dict[str, Any] | None:
    if args.exc_type is SystemExit:
        return None  # スレッドの終わり方の 1 つ。標準の hook も黙って無視する
    item = _describe_uncaught(args.exc_type, args.exc_value, args.exc_traceback)
    if args.thread is not None:
        item["thread"] = args.thread.name
    return item


def _describe_unraisable(args: Any) -> dict[str, Any]:
    item = _describe_uncaught(args.exc_type, args.exc_value, args.exc_traceback)
    # 標準の hook と同じ 1 行目。どのオブジェクトの ``__del__`` かは traceback に出ない
    where = mask_secrets(f"{args.err_msg or 'Exception ignored in'}: {_safe_repr(args.object)}")
    item["traceback"] = f"{where}\n{item['traceback']}"
    return item


def record(type_name: str, message: str, traceback_text: str = "") -> None:
    """Hook を通らない失敗を 1 件積む。レコードの形は hook と同じ。

    後で動かす処理（``QTimer`` で積んだ click など）は、もう呼び出し元へ結果を
    返せない。そこで握った例外や ``success: false`` を未捕捉例外と同じ場所に残し、
    テストの判定（``qgis_fail_on_uncaught_exception``）に乗せるために使う。
    """
    _append(_make_record(type_name, message, traceback_text))


def _make_record(type_name: str, message: str, traceback_text: str) -> dict[str, Any]:
    return {
        "ts": datetime.now().isoformat(timespec="microseconds"),
        "type": type_name,
        "message": mask_secrets(message),
        "traceback": mask_traceback(traceback_text),
        "thread": threading.current_thread().name,
    }


def get_recent(limit: int | None = None) -> list[dict[str, Any]]:
    """蓄積された例外レコードを古い順に返す（コピー）。

    Args:
        limit: ``None`` で全件、整数なら末尾 N 件。

    Returns:
        list of dict（``ts`` / ``type`` / ``message`` / ``traceback`` / ``thread``）。
    """
    with _LOCK:
        items = list(_BUF.copy())  # copy は途中で GC を起こさない
    if limit is not None and limit >= 0:
        items = items[-limit:] if limit else []
    return items


def dropped() -> bool:
    """前に空にしてから、上限を超えて古いレコードを捨てたか。"""
    return _DROPPED


def clear() -> None:
    """バッファを空にする（test 開始時にリセットする想定）。"""
    global _DROPPED
    with _LOCK:
        _BUF.clear()
        _DROPPED = False


def size_limit() -> int:
    """リングバッファの maxlen を返す。"""
    return _MAXLEN


def is_installed() -> bool:
    """``install_excepthook()`` が呼ばれたかを返す（テスト用）。"""
    return _INSTALLED


def _safe_str(value: BaseException | None) -> str:
    if value is None:
        return ""
    try:
        return str(value)
    except Exception:  # noqa: BLE001
        return "<unrepresentable>"


def _safe_repr(value: Any) -> str:
    try:
        return repr(value)
    except Exception:  # noqa: BLE001
        return "<unrepresentable>"
