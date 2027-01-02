"""McpGateway — Claude Desktop 向け MCP サーバー。

ADR-0001 §5, §7 に基づき、MCP プロトコル層を自動化層の内部プロトコル
（WebSocket + JSON）にブリッジする。Claude Desktop は stdio で本モジュール
(`python -m qgis_puppeteer.gateways.mcp`、プラグインからは `_mcp_bootstrap.py`) を
spawn する。

## 責務
- `MCPServer`（`gateways/_mcp_server.py`。標準ライブラリだけで動く。ADR-0008）で
  `qgis-puppeteer` 用の MCP ツール群を公開する
- 接続ごとに `AutomationClient` を 1 つ開き、呼び出しごとに `.call(...)` で
  Hub に転送する
- `GatewayContext` に sticky instance を保持し、lifespan 全体で共有する
  （MCPServer の各 tool call は別 Task で走るため ContextVar では伝播しない）
- `qgis_list_instances` / `qgis_use_instance` は Hub 直接照会／設定
- 失敗は例外ではなく `isError` の tool error として返す（本文は読める JSON のまま）

## スレッド・ライフサイクル
- MCPServer は asyncio ベースの単一イベントループ上で動作する
- AutomationClient は `@asynccontextmanager` のライフスパンで open/close する
- sticky instance は `GatewayContext.current_instance` に保存される

## つなぐ先
- Hub ファイル（`qgis_puppeteer.hub_file`）でアドレスと token を知る。
  `QPUPPETEER_HUB_FILE`、無ければ既定の場所。接続のたびに読む
- gateway は Hub を起こさない（QGIS のプラグインが起こす）
"""

from __future__ import annotations

import contextlib
import importlib.metadata
import json
import logging
import logging.handlers
import os
import sys
import time
from pathlib import Path
from typing import Any

from qgis_puppeteer._version import __version__
from qgis_puppeteer.gateways import tools, tools_instance, tools_record, tools_wait
from qgis_puppeteer.gateways._mcp_server import MCPServer
from qgis_puppeteer.gateways.calls import guarded_decorator
from qgis_puppeteer.gateways.connection import default_lifespan
from qgis_puppeteer.gateways.results import gateway_log_path
from qgis_puppeteer.hub_file import resolve_hub_file_path
from qgis_puppeteer.hub_probe import describe_hub_file

logger = logging.getLogger("qgis_puppeteer.gateways.mcp")

MCP_SERVER_NAME: str = "qgis-puppeteer"

MCP_SERVER_TITLE: str = "QGIS Puppeteer"

MCP_SERVER_URL: str = "https://github.com/oruharo/qgis-puppeteer"


def _server_version() -> str:
    """serverInfo に載せる版。

    パッケージ版だけでは「どのビルドが応答しているか」を区別できない（同じ
    0.1.0 のまま数十コミット進む）ので、git インストールなら commit を
    ``0.1.0+g<sha7>`` の形で添える。Claude Code は接続時に serverInfo を
    ログに残すので、そこで照合できる。
    """
    version, source = _install_source()
    if source.startswith("commit "):
        return f"{version}+g{source[7:14]}"
    return version


def _install_source() -> tuple[str, str]:
    """(パッケージ版, インストール元の説明) を返す。

    pip / uv が書く ``direct_url.json`` から、git なら commit、ローカルパスなら
    そのパスを拾う。無ければ PyPI 等からの通常インストール。
    """
    try:
        dist = importlib.metadata.distribution("qgis-puppeteer")
    except importlib.metadata.PackageNotFoundError:  # QGIS プラグインの中（pip の記録が無い）
        return __version__, "not installed with pip (QGIS plugin or source)"
    version = dist.version
    raw = dist.read_text("direct_url.json")
    if not raw:
        return version, "installed from an index"
    try:
        info = json.loads(raw)
    except ValueError:  # pragma: no cover - 壊れた metadata
        return version, "unknown"
    vcs = info.get("vcs_info") or {}
    if vcs.get("commit_id"):
        return version, f"commit {vcs['commit_id']} ({info.get('url', '?')})"
    return version, f"path {info.get('url', '?')}"


# クライアントがモデルに渡す、全体の案内。Claude Code は、これとツールの説明を 2,048 文字で
# 切るという報告があるので、2,000 文字以内にし、大事な順に並べる。1 つのツールの話は、
# そのツールの説明に書く（`tests/core/test_mcp_texts.py` が長さを確かめる）
_INSTRUCTIONS = (
    "QGIS automation gateway.\n"
    "- A failed call has isError and a JSON body "
    '{"error": {"code", "message", ...}}. code=hub_unreachable: QGIS, or its QGIS '
    "Puppeteer plugin, is not running yet.\n"
    "- Right after QGIS starts, call qgis_wait_ready before anything else.\n"
    "- Several QGIS can be connected: qgis_list_instances lists them with their state, "
    "qgis_use_instance pins one, and every tool also takes `instance`.\n"
    "- UI tools take a selector dict; build it from qgis_snapshot_ui output.\n"
    "- Enter values for the user with qgis_fill / qgis_select / qgis_check / qgis_uncheck. "
    "qgis_set_value only sets up preconditions: the app does not react to it as to a "
    "person.\n"
    "- A click or value change that opens a confirmation (QMessageBox.question and the "
    "like) does not return until it closes, and times out. Pass wait=false, and answer it "
    "with qgis_register_dialog_handler(action='button', button='Yes').\n"
    "- To wait for the UI to change, call qgis_wait_for, not qgis_snapshot_ui again and "
    "again.\n"
    "- No file can be chosen in a native OS file dialog (QFileDialog in the snapshot): "
    "close it with qgis_close_widget. "
    "Type paths into a QgsFileWidget with qgis_fill instead.\n"
    "- qgis_execute_python returns what the code assigns to `_result`.\n"
    "- After an operation, look for failures that never reach the screen: "
    "qgis_get_recent_exceptions and qgis_get_recent_messages(min_level='critical').\n"
    "- Map tools are driven with qgis_canvas_mouse and qgis_press_key, in map coordinates; "
    "read qgis_get_canvas_extent first.\n"
    "- Clicks and keys move the focus in the user's QGIS. If the user is typing there, "
    "their keystrokes may go to the widget acted on.\n"
    "- To turn an exploration into a pytest later, record it: qgis_record_start, "
    "qgis_record_step, qgis_record_stop."
)


def build_gateway(
    *,
    name: str = MCP_SERVER_NAME,
    lifespan: Any | None = None,
) -> MCPServer:
    """`MCPServer` インスタンスを構築し、全 MCP ツールを登録する。

    `lifespan` を渡さない場合は `default_lifespan` が使われ、
    環境変数経由で AutomationClient に接続する。テスト時は
    外部から自作の lifespan を注入して Fake AutomationClient を差し替える。
    """
    mcp = MCPServer(
        name=name,
        title=MCP_SERVER_TITLE,
        version=_server_version(),
        website_url=MCP_SERVER_URL,
        description="Control a running QGIS from Claude via the QGIS Puppeteer plugin.",
        instructions=_INSTRUCTIONS,
        lifespan=lifespan or default_lifespan,
    )

    tool = guarded_decorator(mcp)
    for module in (tools_instance, tools, tools_wait, tools_record):
        module.register(tool)
    return mcp


class SharedRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """ほかの gateway も同じファイルに書いているときに、記録を失わない rotate。

    Windows では、ほかのプロセスが開いているファイルの名前を変えられない。標準のものは
    そこで例外になり、以後の記録が全部消える。ここでは、変えられなければ同じファイルに
    書き続け、しばらくしてから試し直す。
    """

    _RETRY_SECONDS = 60.0
    _retry_at = 0.0

    def shouldRollover(self, record: logging.LogRecord) -> bool:  # noqa: N802 - 標準の名前
        return time.monotonic() >= self._retry_at and bool(super().shouldRollover(record))

    def doRollover(self) -> None:  # noqa: N802 - 標準の名前
        if self.stream is not None:
            self.stream.close()
        full = f"{self.baseFilename}.full"
        try:
            os.replace(self.baseFilename, full)
        except OSError:
            self._retry_at = time.monotonic() + self._RETRY_SECONDS
        else:
            names = [f"{self.baseFilename}.{i}" for i in range(self.backupCount, 0, -1)]
            for older, newer in zip([*names], [*names[1:], full]):  # noqa: B905 - 3.9
                with contextlib.suppress(OSError):
                    os.replace(newer, older)
        self.stream = self._open()


def main() -> int:
    """`python -m qgis_puppeteer.gateways.mcp` から呼ばれる。

    MCPServer を stdio で run する。Claude Desktop がこのプロセスを spawn する。
    """
    fmt = "%(asctime)s %(name)s %(levelname)s %(message)s"
    logging.basicConfig(
        level=os.environ.get("QPUPPETEER_LOG_LEVEL", "INFO"),
        format=fmt,
        stream=sys.stderr,
    )
    # stderr は MCP クライアントが飲み込んで呼び出し側からは見えない（Claude Code
    # はイベントだけ jsonl に残し、traceback は捨てる）。同じ内容をファイルにも
    # 書く。想定外の例外の traceback もここに来る。
    log_path = gateway_log_path()
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        fh = SharedRotatingFileHandler(
            log_path, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        fh.setFormatter(logging.Formatter(fmt))
        logging.getLogger().addHandler(fh)
        logger.info("Gateway log file: %s", log_path)
    except OSError:  # pragma: no cover - 書けなくても動作は続ける
        logger.warning("Could not open gateway log file %s", log_path, exc_info=True)
    # どのビルドが応答しているかを 1 行で照合できるように名乗る。
    # gateway が二重に立っていた事故（Desktop の shared pool と .mcp.json）で、
    # ログファイルの有無だけでは版を取り違えた。
    version, source = _install_source()
    from qgis_puppeteer._fingerprint import source_fingerprint

    logger.info(
        "Gateway qgis-puppeteer %s, %s, code at %s, fingerprint %s, pid %d, python %s",
        version or "?",
        source,
        Path(__file__).resolve().parent.parent,
        source_fingerprint(),  # #17: qgis_list_instances の source_fingerprint と比べる
        os.getpid(),
        sys.version.split()[0],
    )
    # つなぐ先と、そこにいる Hub の版（版が違えば、ここで気づける）
    logger.info("Hub file: %s", describe_hub_file(resolve_hub_file_path()))
    gateway = build_gateway()
    gateway.run()  # デフォルト transport=stdio
    return 0


if __name__ == "__main__":
    sys.exit(main())
