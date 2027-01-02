"""命令の表から作った MCP のツールが、Worker に何を送るか（ADR-0009 D2）。"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from qgis_puppeteer.commands import COMMANDS
from qgis_puppeteer.gateways._mcp_server import Context
from qgis_puppeteer.gateways.connection import GatewayContext
from qgis_puppeteer.gateways.mcp import build_gateway


class _Client:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any], str | None, int | None]] = []

    async def call(
        self, command: str, params: dict[str, Any], *, instance: str | None, timeout_ms: int | None
    ) -> dict[str, Any]:
        self.sent.append((command, params, instance, timeout_ms))
        return {"success": True}


def _sent(name: str, arguments: dict[str, Any]) -> tuple[Any, ...]:
    client = _Client()
    context = Context(GatewayContext(client=client))  # type: ignore[arg-type]
    call = {"name": name, "arguments": arguments}
    result = asyncio.run(build_gateway().handle("tools/call", call, context))
    assert client.sent, result
    return client.sent[0]


def test_the_shown_defaults_are_not_sent() -> None:
    """cell と start は一緒に使えない。start=0 と書かれただけで断られてはいけない。"""
    selector = {"object_name": "t"}
    arguments = {"selector": selector, "cell": 3, "start": 0, "role": "display", "path": None}
    _, params, *_ = _sent("qgis_read_rows", arguments)
    assert params == {"selector": selector, "cell": 3}


def test_false_is_sent_when_it_is_not_the_default() -> None:
    _, params, *_ = _sent(
        "qgis_select_features", {"layer_name": "a", "expression": "", "wait": False}
    )
    assert params == {"layer_name": "a", "expression": "", "wait": False}


def test_a_required_argument_is_sent_even_when_it_is_null() -> None:
    _, params, *_ = _sent("qgis_select", {"selector": {"object_name": "c"}, "value": None})
    assert params == {"selector": {"object_name": "c"}, "value": None}


def test_the_gateways_own_arguments_do_not_reach_the_worker() -> None:
    sent = _sent("qgis_render_map", {"include_image": False, "timeout_s": 90, "instance": "@a"})
    assert sent == ("qgis_render_map", {}, "@a", 90000)


@pytest.mark.parametrize("name", sorted(n for n, c in COMMANDS.items() if c.title is None))
def test_the_test_commands_are_not_tools(name: str) -> None:
    assert name.startswith("test.")
