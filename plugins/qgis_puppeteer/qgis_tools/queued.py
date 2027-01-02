"""操作を Qt のイベントループに積んで、呼び出しをすぐ返す（#21）。

ハンドラは GUI のスレッドでその場で処理するので、処理の中で利用側のコードが
``exec()`` のモーダル（``QMessageBox.question`` など）を開くと、モーダルが閉じる
まで呼び出しが返らない。``wait=False`` の操作は、本体を
``QTimer.singleShot(0, ...)`` で積んですぐ返す。モーダルは、そのあと自分の
イベントループの中で開き、その間も Worker は次の呼び出しを受け付ける。

積んだ処理はもう呼び出し元へ結果を返せない。中で出た例外と ``success: false`` は
:func:`exception_recorder.record` で未捕捉例外と同じ場所に残し、
``qgis_get_recent_exceptions`` とテストの判定で見えるようにする。
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from qgis.PyQt.QtCore import QObject, QTimer

from qgis_puppeteer.errors import is_failure
from qgis_puppeteer.masking import mask_secrets

from . import exception_recorder

logger = logging.getLogger("qgis_puppeteer.qgis_tools.queued")

# 積んだ処理が success: false を返したときのレコードの type
QUEUED_FAILURE_TYPE = "QueuedOperationFailed"

# held() の深さ。0 より大きい間に回ってきた積んだ処理は、もう一度積み直す
_held = 0


@contextmanager
def held() -> Iterator[None]:
    """この間は、積んだ処理を動かさずに積み直す。

    操作の途中で Worker がイベントを処理する（窓のアクティブ化を届ける）とき、
    積んだ ``click`` などがその中で動いてモーダルを ``exec()`` すると、操作が
    モーダルの閉じるまで返らない。積んだ順は変えない。Worker も、この間は次の request を
    動かさない（:func:`is_held`）。``ExcludeSocketNotifiers`` だけでは足りない：Linux の
    Qt（GLib のイベントループ）は、この指定を見ずにソケットを読む。
    """
    global _held
    _held += 1
    try:
        yield
    finally:
        _held -= 1


def is_held() -> bool:
    """:func:`held` の間か。Worker は、この間は次の request を動かさない。"""
    return _held > 0


def run_later(
    fn: Callable[[], Any],
    *,
    what: str,
    target: Any = None,
    gone_is_failure: bool = True,
) -> None:
    """``fn`` をイベントループに積む。失敗は recent_exceptions に残す。

    Args:
        fn: 引数なしで呼ぶ処理。dict を返し、その ``success`` が False なら失敗と
            みなす。それ以外の戻り値は見ない。
        what: レコードに書く操作名（``"qgis_click_widget"`` など）。
        target: ``fn`` が触る QObject（押す widget、答える modal など）。積んでから
            動くまでの間に消えたら ``fn`` を呼ばない。C++ 側で作られた QObject は、
            消えても PyQt の wrapper が気付かないので、触ると落ちる（
            ``QMessageBox.question`` の箱は ``exec()`` が返るとすぐ消える）。
            ``destroyed`` で見張る。
        gone_is_failure: ``target`` が消えていたとき、失敗として残すか。頼まれた
            操作ができなかったなら True、することが無くなっただけなら False。
    """
    gone = [False]
    connection = None
    if target is not None:
        connection = target.destroyed.connect(lambda *_: gone.__setitem__(0, True))

    # 自分を指す関数にしない。循環参照になり、終わったあとも GC まで ``fn`` と窓が残る
    QTimer.singleShot(0, lambda: _start(fn, what, gone, connection, gone_is_failure))


def _start(
    fn: Callable[[], Any], what: str, gone: list[bool], connection: Any, gone_is_failure: bool
) -> None:
    """積んだ処理の番が来た。止めている間（``_held``）は積み直す。"""
    if _held:
        QTimer.singleShot(0, lambda: _start(fn, what, gone, connection, gone_is_failure))
        return
    if connection is not None:
        QObject.disconnect(connection)
    if gone[0]:
        if gone_is_failure:
            logger.warning("queued %s: the target was deleted before it ran", what)
            exception_recorder.record(
                QUEUED_FAILURE_TYPE,
                f"queued {what} failed: the target was deleted before it ran",
            )
        return
    _run(fn, what)


def _run(fn: Callable[[], Any], what: str) -> None:
    try:
        result = fn()
    except Exception as exc:  # noqa: BLE001 - slot から投げても誰も受けられない
        logger.warning("queued %s raised %s: %s", what, type(exc).__name__, mask_secrets(str(exc)))
        exception_recorder.record(
            type(exc).__name__,
            f"queued {what}: {exc}",
            traceback.format_exc(),
        )
        return
    if is_failure(result):
        logger.warning("queued %s failed: %s", what, mask_secrets(str(result)))
        exception_recorder.record(QUEUED_FAILURE_TYPE, f"queued {what} failed: {result}")
