"""Hub への接続。ツールの呼び出しで共有する。"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from qgis_puppeteer.client import AutomationClient, AutomationClientError, NotConnectedError
from qgis_puppeteer.gateways._mcp_server import Context, MCPServer
from qgis_puppeteer.gateways.recording import ENV_RECORD, McpRecorder
from qgis_puppeteer.hub_file import read_hub_file, resolve_hub_file_path
from qgis_puppeteer.protocol import Role

logger = logging.getLogger(__name__)

DEFAULT_ORIGIN: str = "http://localhost"


@dataclass
class GatewayContext:
    """lifespan 経由で各 tool 関数に渡される共有状態。

    MCP サーバは「Claude Desktop 起動時＝Gateway 起動時」であり、QGIS が
    まだ立ち上がっていないのが普通。ここで先回りして Hub に接続しにいくと、
    Hub 不在時に Gateway ごと落ちてしまう。そこで接続は **tool が呼ばれた
    時に遅延実行** する（`get_client()`）。未接続のまま再利用される限りは
    Hub・Worker の状態に影響されない。

    - `hub_file` 指定で構築すると、`get_client()` 初回呼び出し時に
      その Hub ファイルで `AutomationClient` を自前で接続する（所有権も Context 側）。
    - `client` を直接注入して構築するとそれをそのまま使う（テスト用。
      close は呼び出し側が lifespan 内で管理する前提）。
    - `current_instance` は `qgis_use_instance` で設定された sticky な
      **selector**（ADR-0005 D3: instance_id を凍結せず、label 等の安定キーを
      保持して dispatch ごとに Hub が再解決する。worker 再起動を跨いで
      「現在 live なそのロール」へ追従する）。`instance` 引数省略時の既定値。
    - `recorder` はツール呼び出しの操作記録（#8、`gateways.recording`）。
      `qgis_record_start` か `QPUPPETEER_MCP_RECORD=1` で始まる。
    """

    client: AutomationClient | None = None
    hub_file: Path | None = None
    origin: str = DEFAULT_ORIGIN
    current_instance: str | None = field(default=None)
    recorder: McpRecorder = field(default_factory=McpRecorder)
    hub_is_remote: bool = field(default=False, init=False)
    """つないだ Hub が別の機械用のもの（Hub ファイルに ``tls`` がある）か。QGIS の返す
    パスは、その機械のパスになる。"""
    _owns_client: bool = field(default=False, init=False)
    _connecting: asyncio.Future[AutomationClient] | None = field(default=None, init=False)
    _closed: bool = field(default=False, init=False)

    async def get_client(self) -> AutomationClient:
        """接続済み `AutomationClient` を返す。未接続ならつなぐ。

        同時に呼ばれても、つなぐのは 1 回だけ。結果（失敗も）をみなで分ける。呼んだ側の
        1 つが取り消されても、ほかが待っているので、つなぐのは続ける。

        `ConnectionRefusedError` 等の接続失敗は上位に素通しする。tool 層で
        ユーザー向けエラー JSON に整形する。
        """
        if self._closed:
            raise NotConnectedError("the gateway is shutting down")
        if self.client is not None:
            return self.client
        if self.hub_file is None:
            raise RuntimeError("GatewayContext has neither hub_file nor injected client")
        if self._connecting is None:
            self._connecting = asyncio.ensure_future(self._connect(self.hub_file))
        connecting = self._connecting
        try:
            return await asyncio.shield(connecting)
        except asyncio.CancelledError:
            if connecting.cancelled():  # 取り消されたのはこの呼び出しではなく、close() が止めた
                raise NotConnectedError("the gateway is shutting down") from None
            raise

    async def _connect(self, hub_file: Path) -> AutomationClient:
        """新しくつなぎ、共有する接続にする。`get_client` だけが呼ぶ。"""
        try:
            # McpGateway は Role.MCP_GATEWAY として Hub に自己申告する。
            # これにより Hub が Worker 転送時に `caller_role=MCP_GATEWAY` を
            # 付与し、Worker 側で Tier 3（`test.*`）ハンドラへのアクセスが
            # 自動的に遮断される（ADR-0001 §12.7）。
            c = AutomationClient(hub_file=hub_file, origin=self.origin, role=Role.MCP_GATEWAY)
            await c.connect()
            logger.info(
                "Connected to the Hub at %s (Hub qgis-puppeteer %s)",
                c.address,
                c.hub_package_version or "?",
            )
            self.client = c
            self._owns_client = True
            self.hub_is_remote = _is_remote_hub(hub_file)
            return c
        finally:
            self._connecting = None

    @property
    def hub_location(self) -> str:
        """エラーメッセージに出す、つなぐ先（Hub ファイルの場所）。"""
        if self.hub_file is not None:
            return str(self.hub_file)
        return "injected client"

    async def close(self) -> None:
        """終わる。自前で接続した client だけ close する（注入された client は触らない）。

        つないでいる途中なら、それも止める。このあとの `get_client()` はつながない。
        """
        self._closed = True
        if self._connecting is not None:
            self._connecting.cancel()
            await asyncio.gather(self._connecting, return_exceptions=True)
        if self.client is not None:
            await self.reset_client(self.client)

    async def reset_client(self, failed: AutomationClient) -> None:
        """切れた接続 ``failed`` を捨てる。次の `get_client()` がつなぎ直す。

        接続は並行の呼び出しで共有している。今の接続が ``failed`` のときだけ捨てる。遅れて
        失敗に気付いた呼び出しが、ほかの呼び出しの張り直した接続を閉じないため。
        注入された client（テスト用）は触らない。
        """
        if self.client is not failed or not self._owns_client:
            return
        self.client = None
        self._owns_client = False
        try:
            await failed.close()
        except Exception:  # noqa: BLE001 - best-effort
            logger.debug("close() failed during reset", exc_info=True)


def _is_remote_hub(hub_file: Path) -> bool:
    """別の機械からつなぐための Hub ファイル（``tls`` がある）か。"""
    try:
        return read_hub_file(hub_file).tls is not None
    except OSError:  # つないだ直後に消えた・書き換え中
        return False


@asynccontextmanager
async def default_lifespan(
    server: MCPServer,
) -> AsyncIterator[GatewayContext]:
    """Hub ファイルの場所を覚えた `GatewayContext` を返すだけ。接続は遅延させる。

    Hub ファイルは `QPUPPETEER_HUB_FILE`、無ければ既定の場所。
    """
    ctx = GatewayContext(hub_file=resolve_hub_file_path())
    if os.environ.get(ENV_RECORD) == "1":
        # 記録先が書けなくても gateway は立てる（記録無しで動く方がまし）
        try:
            ctx.recorder.start("session")
        except OSError:
            logger.warning(
                "Could not start the MCP recording; continuing without it", exc_info=True
            )
    try:
        yield ctx
    finally:
        ctx.recorder.stop()
        await ctx.close()


def gateway_of(ctx: Context) -> GatewayContext:
    """lifespan で作った共有状態。"""
    return ctx.state


async def connect_or_exc(
    gateway: GatewayContext,
) -> AutomationClient | BaseException:
    """Hub 接続を試み、成功なら client、接続失敗ならその例外を（投げずに）返す。

    TCP / ハンドシェイク / register のどこで失敗しても「Hub が使えない」に
    畳む。register 失敗（`RegisterError`）は再接続で新しい Hub に弾かれた
    ケースで、ここで拾わないと tool の外へ抜けて本文の無いエラーになる。
    """
    try:
        return await gateway.get_client()
    except (
        ConnectionRefusedError,
        OSError,
        asyncio.TimeoutError,
        TimeoutError,
        AutomationClientError,
    ) as e:  # noqa: BLE001 - intentional
        logger.warning(
            "Hub unreachable (Hub file %s): %s: %s", gateway.hub_location, type(e).__name__, e
        )
        return e
