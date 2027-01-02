"""QGIS Puppeteer layer.

QGIS 自動化基盤：Hub / Worker / AutomationClient / McpGateway を提供する。
ADR-0001 (docs/architecture/0001-qgis-puppeteer-architecture.md) を参照。

## QGIS プラグインとしての顔

このフォルダは、そのまま QGIS のプラグインフォルダになる。QGIS はフォルダ名を import する
ので、プラグインの入口 `classFactory(iface)` はここにある。実装は `qgis_plugin/`。
QGIS の外の Python からは、`for_python/` を通してこのパッケージを使う（ADR-0008 D7）。

どの部分も、標準ライブラリと Qt のほかには何も要らない（ADR-0008）。`client` は
QGIS の中では使わないので、その公開名は最初に参照されたときに import する（下の
`__getattr__`）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qgis_puppeteer._version import __version__
from qgis_puppeteer.hub_file import HubFileError
from qgis_puppeteer.protocol import ErrorCode, InstanceInfo

if TYPE_CHECKING:
    from qgis_puppeteer.client import (
        AttributionAmbiguousError,
        AutomationClient,
        AutomationClientError,
        HubAuthError,
        NotConnectedError,
        RegisterError,
        RegistrationRejectedError,
        RequestError,
        RequestNotSentError,
    )

# ここの名前だけが、変えないと約束するもの。ほかのモジュールは中のもので、予告なく変える
# （ADR-0009 D5）。``classFactory`` は QGIS が呼ぶだけなので入れない
__all__ = [
    "AttributionAmbiguousError",
    "AutomationClient",
    "AutomationClientError",
    "ErrorCode",
    "HubAuthError",
    "HubFileError",
    "InstanceInfo",
    "NotConnectedError",
    "RegisterError",
    "RegistrationRejectedError",
    "RequestError",
    "RequestNotSentError",
    "__version__",
]


def __getattr__(name: str) -> Any:
    """``client`` の名前は、最初に参照されたときに import する。"""
    if name in __all__:
        from qgis_puppeteer import client

        return getattr(client, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def classFactory(iface: Any) -> Any:
    """QGIS のプラグインマネージャから呼ばれるエントリ。

    :param iface: QGIS インターフェース（`QgsInterface`）
    :return: `QgisPuppeteerPlugin` インスタンス
    """
    # 遅延 import：Qt / QGIS のロードを classFactory の呼び出しまで遅らせる
    # （QGIS の外から `import qgis_puppeteer` したときに Qt を要求しない）。
    from qgis_puppeteer.qgis_plugin.plugin import QgisPuppeteerPlugin

    return QgisPuppeteerPlugin(iface)
