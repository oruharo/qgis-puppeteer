"""Hub / Worker が使う Qt のクラスを、動いている QGIS に合う PyQt から読み込む。

QGIS 3 は Qt 5（PyQt5）、QGIS 4 は Qt 6（PyQt6）で動く。どちらかは ``qgis.PyQt``
（QGIS の互換用の入口）に聞く。OSGeo4W に QGIS 3 と 4 を両方入れると、同じ Python に
PyQt5 と PyQt6 の両方があるので、入っているかどうかでは決められない。

``QtWebSockets`` は ``qgis.PyQt`` に無い版がある（3.34 など）ので、PyQt から直接読み込む。
入っていなければ、入れるパッケージの名前を書いた ``ModuleNotFoundError``。

QGIS の無い環境（CI など）では、入っている方を使う。どちらも無ければ
``ModuleNotFoundError``。

enum は ``Qt.MouseButton.LeftButton`` のように長い形で書く（PyQt6 には短い形が無い）。
"""

from __future__ import annotations

from importlib.util import find_spec
from typing import TYPE_CHECKING

_BINDINGS = ("PyQt5", "PyQt6")


def _find_binding() -> str:
    try:
        from qgis.PyQt.QtCore import QObject as QgisQObject
    except ImportError:
        pass
    else:
        name = QgisQObject.__module__.partition(".")[0]
        if name in _BINDINGS:
            return name
    for name in _BINDINGS:
        if find_spec(name) is not None:
            return name
    raise ModuleNotFoundError("Neither PyQt5 nor PyQt6 is installed", name="PyQt5")


def _without_websockets(error: ImportError) -> ImportError:
    """``QtWebSockets`` を読み込めないときの、次にすることを書いた例外。

    Debian / Ubuntu では PyQt の本体と別のパッケージで、QGIS を入れただけでは入らない。
    QGIS は、プラグインを読み込めなかったときにこの文を見せる。
    """
    module = f"{QT_BINDING}.QtWebSockets"
    return ModuleNotFoundError(
        f"QGIS Puppeteer needs {module}, which could not be imported ({error}). "
        f"On Debian and Ubuntu, run: sudo apt install python3-{QT_BINDING.lower()}.qtwebsockets "
        "- then restart QGIS.",
        name=module,
    )


QT_BINDING: str = _find_binding()

if TYPE_CHECKING or QT_BINDING == "PyQt5":
    from PyQt5.QtCore import QCoreApplication, QEventLoop, QObject, QTimer, QUrl, pyqtSignal
    from PyQt5.QtNetwork import (
        QAbstractSocket,
        QHostAddress,
        QNetworkInterface,
        QNetworkRequest,
        QSsl,
        QSslCertificate,
        QSslConfiguration,
        QSslKey,
        QSslSocket,
    )

    try:
        from PyQt5.QtWebSockets import (
            QWebSocket,
            QWebSocketCorsAuthenticator,
            QWebSocketProtocol,
            QWebSocketServer,
        )
    except ImportError as e:
        raise _without_websockets(e) from e
else:
    from PyQt6.QtCore import QCoreApplication, QEventLoop, QObject, QTimer, QUrl, pyqtSignal
    from PyQt6.QtNetwork import (
        QAbstractSocket,
        QHostAddress,
        QNetworkInterface,
        QNetworkRequest,
        QSsl,
        QSslCertificate,
        QSslConfiguration,
        QSslKey,
        QSslSocket,
    )

    try:
        from PyQt6.QtWebSockets import (
            QWebSocket,
            QWebSocketCorsAuthenticator,
            QWebSocketProtocol,
            QWebSocketServer,
        )
    except ImportError as e:
        raise _without_websockets(e) from e

__all__ = [
    "QT_BINDING",
    "QAbstractSocket",
    "QCoreApplication",
    "QEventLoop",
    "QHostAddress",
    "QNetworkInterface",
    "QNetworkRequest",
    "QObject",
    "QSsl",
    "QSslCertificate",
    "QSslConfiguration",
    "QSslKey",
    "QSslSocket",
    "QTimer",
    "QUrl",
    "QWebSocket",
    "QWebSocketCorsAuthenticator",
    "QWebSocketProtocol",
    "QWebSocketServer",
    "pyqtSignal",
]
