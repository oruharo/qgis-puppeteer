"""MCP のクライアントに渡す説明の長さ。

Claude Code は、server instructions と 1 つのツールの説明を、それぞれ 2,048 文字で切ると
いう報告がある。切られた分は、呼ぶモデルに届かない。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from qgis_puppeteer.gateways._mcp_server import Context
from qgis_puppeteer.gateways.mcp import build_gateway

LIMIT = 2000


def _ask(method: str) -> dict[str, Any]:
    return asyncio.run(build_gateway().handle(method, {}, Context(None)))


TOOLS: list[dict[str, Any]] = _ask("tools/list")["tools"]


def test_the_instructions_are_not_cut() -> None:
    assert len(_ask("initialize")["instructions"]) <= LIMIT


@pytest.mark.parametrize("tool", TOOLS, ids=lambda t: t["name"])
def test_a_tool_description_is_not_cut(tool: dict[str, Any]) -> None:
    assert 0 < len(tool["description"]) <= LIMIT


def test_the_tools_in_the_instructions_exist() -> None:
    words = _ask("initialize")["instructions"].replace("(", " ").replace(",", " ").split()
    named = {w.strip(".:;") for w in words if w.startswith("qgis_")}
    assert named
    assert named <= {t["name"] for t in TOOLS}
