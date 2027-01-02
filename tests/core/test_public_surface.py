"""外から見える形（命令・MCP のツール・公開する名前）が、知らないうちに変わらないか。

形は ``tests/surface/*.json`` に書き出してある。わざと変えたときは、環境変数
``QPUPPETEER_UPDATE_SURFACE=1`` を付けてテストを流すと書き直される。差分を見てから
コミットし、利用者に影響するなら CHANGELOG にも書く。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from tests.surface import check_surface


def test_commands_and_their_parameters() -> None:
    from qgis_puppeteer.qgis_plugin.handlers import PARAMETERS

    check_surface("commands", {name: sorted(PARAMETERS[name]) for name in sorted(PARAMETERS)})


def test_public_names() -> None:
    import qgis_puppeteer

    assert all(hasattr(qgis_puppeteer, name) for name in qgis_puppeteer.__all__)
    check_surface("names", sorted(qgis_puppeteer.__all__))


def test_mcp_tools() -> None:
    pytest.importorskip("mcp")
    from qgis_puppeteer.gateways.mcp import build_gateway

    from tests.core._mcp_helpers import sdk_client

    async def tools() -> list[dict[str, Any]]:
        async with sdk_client(build_gateway()) as client:
            listed = (await client.list_tools()).tools
            return [tool.model_dump(mode="json", exclude_none=True) for tool in listed]

    check_surface("mcp_tools", asyncio.run(tools()))
