"""Hub と Worker の Qt の配線を、Qt 無しで試すための最小の代わり。

``load()`` は ``qgis_puppeteer._qt`` をここのクラスに差し替えて ``hub`` と ``worker`` を
読み込み、その 2 つのモジュールを返す。本物の Qt で読み込んだモジュール（ほかのテストが
使う）はそのまま残す。時間とイベントはテストが進める：タイマーは ``QTimer.fire``、
受信と切断は ``QWebSocket`` のシグナルの ``emit``。
"""

from __future__ import annotations

import importlib
import sys
import types
from collections.abc import Callable
from typing import Any


class Signal:
    def __init__(self) -> None:
        self._slots: list[Callable[..., Any]] = []

    def connect(self, slot: Callable[..., Any]) -> None:
        self._slots.append(slot)

    def emit(self, *args: Any) -> None:
        for slot in list(self._slots):
            slot(*args)


class PyqtSignal:
    """``pyqtSignal``：インスタンスごとに ``Signal`` を 1 つ持たせる。"""

    def __init__(self, *_types: Any) -> None:
        self._name = ""

    def __set_name__(self, _owner: type, name: str) -> None:
        self._name = f"_signal_{name}"

    def __get__(self, instance: Any, _owner: type) -> Any:
        return self if instance is None else instance.__dict__.setdefault(self._name, Signal())


class Anything:
    """中身を見ない Qt のクラスや enum の代わり。"""

    def __getattr__(self, _name: str) -> Anything:
        return Anything()

    def __call__(self, *_args: Any, **_kwargs: Any) -> Anything:
        return Anything()


class QObject:
    def __init__(self, *_args: Any) -> None:
        pass

    def setParent(self, _parent: Any) -> None:  # noqa: N802 - Qt の名前
        pass

    def deleteLater(self) -> None:  # noqa: N802 - Qt の名前
        pass


class QTimer(QObject):
    shots: list[tuple[int, Callable[[], None]]] = []

    def __init__(self, *_args: Any) -> None:
        self.timeout = Signal()
        self._active = False

    def setInterval(self, _ms: int) -> None:  # noqa: N802 - Qt の名前
        pass

    def setSingleShot(self, _single: bool) -> None:  # noqa: N802 - Qt の名前
        pass

    def start(self, *_args: Any) -> None:
        self._active = True

    def stop(self) -> None:
        self._active = False

    def isActive(self) -> bool:  # noqa: N802 - Qt の名前
        return self._active

    def expire(self) -> None:
        """動いている 1 回だけのタイマーの時間を切らす。"""
        assert self._active
        self._active = False
        self.timeout.emit()

    @classmethod
    def singleShot(cls, ms: int, slot: Callable[[], None]) -> None:  # noqa: N802 - Qt の名前
        cls.shots.append((ms, slot))

    @classmethod
    def fire(cls, ms: int) -> None:
        """``ms`` の singleShot を、登録した順に全部動かす。"""
        due = [shot for shot in cls.shots if shot[0] == ms]
        cls.shots = [shot for shot in cls.shots if shot[0] != ms]
        for _ms, slot in due:
            slot()


class QCoreApplication:
    exit_codes: list[int] = []

    @classmethod
    def exit(cls, code: int = 0) -> None:
        cls.exit_codes.append(code)


class QWebSocketServer(QObject):
    SslMode = Anything()

    def __init__(self, *_args: Any) -> None:
        self.newConnection = Signal()
        self.originAuthenticationRequired = Signal()
        self.sslErrors = Signal()
        self.acceptError = Signal()
        self.pending: list[QWebSocket] = []
        self.listening = False

    def listen(self, *_args: Any) -> bool:
        self.listening = True
        return True

    def serverPort(self) -> int:  # noqa: N802 - Qt の名前
        return 50123

    def close(self) -> None:
        self.listening = False

    def hasPendingConnections(self) -> bool:  # noqa: N802 - Qt の名前
        return bool(self.pending)

    def nextPendingConnection(self) -> QWebSocket:  # noqa: N802 - Qt の名前
        return self.pending.pop(0)


class QWebSocket(QObject):
    """送ったものを ``sent`` に、閉じたことを ``closed`` に残す。

    本物と同じく、``close`` は切断をあとで知らせ（テストが ``disconnected.emit()`` する）、
    ``abort`` はその場で知らせる。
    """

    def __init__(self, *_args: Any) -> None:
        self.textMessageReceived = Signal()
        self.pong = Signal()
        self.connected = Signal()
        self.disconnected = Signal()
        self.error = Signal()
        self.sent: list[str] = []
        self.closed: list[tuple[Any, ...]] = []
        self.pings: list[bytes] = []
        self.max_incoming = self.maxIncomingMessageSize()

    def maxIncomingMessageSize(self) -> int:  # noqa: N802 - Qt の名前
        return 2**31 - 2

    def maxIncomingFrameSize(self) -> int:  # noqa: N802 - Qt の名前
        return 2**31 - 2

    def setMaxAllowedIncomingMessageSize(self, size: int) -> None:  # noqa: N802 - Qt の名前
        self.max_incoming = size

    def setMaxAllowedIncomingFrameSize(self, _size: int) -> None:  # noqa: N802 - Qt の名前
        pass

    def sendTextMessage(self, text: str) -> None:  # noqa: N802 - Qt の名前
        self.sent.append(text)

    def ping(self, payload: bytes = b"") -> None:
        self.pings.append(payload)

    def answer_ping(self) -> None:
        """いちばん古い ping への pong を読む。本物では、ソケットを読むループの中でだけ届く。"""
        self.pong.emit(0, self.pings.pop(0))

    def close(self, *args: Any) -> None:
        self.closed.append(args)

    def abort(self) -> None:
        self.closed.append(("abort",))
        self.disconnected.emit()

    def peerAddress(self) -> Anything:  # noqa: N802 - Qt の名前
        return Anything()


def _module() -> types.ModuleType:
    module = types.ModuleType("qgis_puppeteer._qt")
    members: dict[str, Any] = {
        "QCoreApplication": QCoreApplication,
        "QObject": QObject,
        "QTimer": QTimer,
        "QWebSocket": QWebSocket,
        "QWebSocketServer": QWebSocketServer,
        "pyqtSignal": PyqtSignal,
    }
    for name in (
        "QAbstractSocket",
        "QHostAddress",
        "QNetworkInterface",
        "QSsl",
        "QSslCertificate",
        "QSslConfiguration",
        "QSslKey",
        "QSslSocket",
        "QUrl",
        "QWebSocketCorsAuthenticator",
        "QWebSocketProtocol",
    ):
        members[name] = Anything()
    for name, value in members.items():
        setattr(module, name, value)
    return module


def load() -> tuple[Any, Any]:
    """この代わりの Qt で読み込んだ ``hub`` と ``worker``。"""
    package = importlib.import_module("qgis_puppeteer")
    names = ("_qt", "hub", "worker")
    missing = object()
    saved_modules = {n: sys.modules.pop(f"qgis_puppeteer.{n}", None) for n in names}
    saved_attributes = {n: package.__dict__.get(n, missing) for n in names}
    sys.modules["qgis_puppeteer._qt"] = _module()
    try:
        return (
            importlib.import_module("qgis_puppeteer.hub"),
            importlib.import_module("qgis_puppeteer.worker"),
        )
    finally:
        for name in names:
            sys.modules.pop(f"qgis_puppeteer.{name}", None)
            saved = saved_modules[name]
            if saved is not None:
                sys.modules[f"qgis_puppeteer.{name}"] = saved
            attribute = saved_attributes[name]
            if attribute is missing:
                package.__dict__.pop(name, None)
            else:
                setattr(package, name, attribute)
