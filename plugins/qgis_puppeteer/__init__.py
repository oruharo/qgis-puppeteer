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
from qgis_puppeteer.hub_file import (
    ENV_HUB_FILE,
    HubFileError,
    HubFileInfo,
    default_hub_file_path,
    read_hub_file,
    resolve_hub_file_path,
)
from qgis_puppeteer.hub_probe import (
    HubFingerprintError,
    HubProbeError,
    HubVersionError,
    describe_hub_file,
    find_live_hub,
    greet_hub,
)
from qgis_puppeteer.hub_spawn import (
    EnsureOutcome,
    HubReady,
    HubStartupError,
    SpawnOutcome,
    default_hub_command,
    ensure_hub,
    try_spawn_hub,
)
from qgis_puppeteer.hub_state import (
    GRACE_SECONDS,
    IDLE_SHUTDOWN_DELAY_SECONDS,
    HubState,
    RegisterOutcome,
    ResolveOutcome,
    WorkerEntry,
    generate_auto_label,
    generate_instance_id,
    validate_label,
    validate_origin,
)
from qgis_puppeteer.protocol import (
    PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL,
    AbandonLaunch,
    Error,
    ErrorCode,
    Hello,
    InstanceInfo,
    ListInstancesRequest,
    ListInstancesResponse,
    Message,
    MessageType,
    ProtocolRange,
    RegisterAck,
    RegisterRequest,
    RejectedRegistration,
    Request,
    Response,
    Role,
    decode_message,
    encode_message,
    error_code_value,
)
from qgis_puppeteer.qgis_env import find_qgis_python_launcher
from qgis_puppeteer.worker_state import (
    Handler,
    WorkerConfig,
    WorkerRegisterError,
    WorkerState,
)

if TYPE_CHECKING:
    from qgis_puppeteer.client import (
        AutomationClient,
        AutomationClientError,
        HubAuthError,
        NotConnectedError,
        RegisterError,
        RegistrationRejectedError,
        RequestError,
        RequestNotSentError,
    )

# client の公開名。参照されたときに import する。
_CLIENT_EXPORTS = frozenset(
    {
        "AutomationClient",
        "AutomationClientError",
        "HubAuthError",
        "NotConnectedError",
        "RegisterError",
        "RegistrationRejectedError",
        "RequestError",
        "RequestNotSentError",
    }
)


def __getattr__(name: str) -> Any:
    if name in _CLIENT_EXPORTS:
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


# McpGateway は `from qgis_puppeteer.gateways.mcp import build_gateway`
# で直接利用してもらう（`python -m qgis_puppeteer.gateways.mcp` で走らせる
# 際、ここでトップレベル import すると runpy の二重ロードで RuntimeWarning が
# 出るため、トップレベル __init__.py からは export しない）。

__all__ = [
    "__version__",
    # client（AutomationClient）
    "AutomationClient",
    "AutomationClientError",
    "HubAuthError",
    "NotConnectedError",
    "RegisterError",
    "RegistrationRejectedError",
    "RequestError",
    "RequestNotSentError",
    # hub_file（Hub の接続情報）
    "ENV_HUB_FILE",
    "HubFileError",
    "HubFileInfo",
    "default_hub_file_path",
    "read_hub_file",
    "resolve_hub_file_path",
    # hub_probe（生きた Hub の確かめ）
    "HubFingerprintError",
    "HubProbeError",
    "HubVersionError",
    "describe_hub_file",
    "find_live_hub",
    "greet_hub",
    # hub_spawn（Hub 起動競合回避）
    "EnsureOutcome",
    "HubReady",
    "HubStartupError",
    "SpawnOutcome",
    "default_hub_command",
    "ensure_hub",
    "try_spawn_hub",
    # hub_state（Hub 純ロジック）
    "GRACE_SECONDS",
    "HubState",
    "IDLE_SHUTDOWN_DELAY_SECONDS",
    "PROTOCOL_VERSION",
    "SUPPORTED_PROTOCOL",
    "RegisterOutcome",
    "ResolveOutcome",
    "WorkerEntry",
    "generate_auto_label",
    "generate_instance_id",
    "validate_label",
    "validate_origin",
    # qgis_env（QGIS 環境探索）
    "find_qgis_python_launcher",
    # protocol
    "AbandonLaunch",
    "Error",
    "ErrorCode",
    "Hello",
    "InstanceInfo",
    "ListInstancesRequest",
    "ListInstancesResponse",
    "Message",
    "RejectedRegistration",
    "MessageType",
    "ProtocolRange",
    "RegisterAck",
    "RegisterRequest",
    "Request",
    "Response",
    "Role",
    "decode_message",
    "encode_message",
    "error_code_value",
    # worker_state（Worker 純ロジック）
    "Handler",
    "WorkerConfig",
    "WorkerRegisterError",
    "WorkerState",
]
