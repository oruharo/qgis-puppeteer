"""命令の表から作った MCP のツールが、Worker に何を送るか（ADR-0009 D2）。"""

from __future__ import annotations

import asyncio
import functools
from typing import Any

import pytest
from qgis_puppeteer.commands import COMMANDS
from qgis_puppeteer.gateways._mcp_server import Context
from qgis_puppeteer.gateways.connection import GatewayContext
from qgis_puppeteer.gateways.mcp import build_gateway


class _Client:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any], str | None, float | None]] = []

    async def call(
        self, command: str, params: dict[str, Any], *, instance: str | None, timeout_s: float | None
    ) -> dict[str, Any]:
        self.sent.append((command, params, instance, timeout_s))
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


@pytest.mark.parametrize("given", [{}, {"once": True}])
def test_once_is_always_sent(given: dict[str, Any]) -> None:
    """前の版の Worker の既定は false。送らないと、確認に答え続ける handler になる。"""
    _, params, *_ = _sent(
        "qgis_register_dialog_handler",
        {"name": "h", "predicate": {}, "action": "accept", **given},
    )
    assert params == {"name": "h", "predicate": {}, "action": "accept", "once": True}


def test_the_tools_keep_their_arguments_when_wraps_does_not_copy_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Python 3.14 の functools.wraps は、関数に直接書いた ``__annotations__`` を写さない。"""
    names = tuple(n for n in functools.WRAPPER_ASSIGNMENTS if n != "__annotations__")
    wraps = functools.wraps
    monkeypatch.setattr(functools, "wraps", lambda fn: wraps(fn, assigned=names))
    _, params, *_ = _sent("qgis_select", {"selector": {"object_name": "c"}, "value": 1})
    assert params == {"selector": {"object_name": "c"}, "value": 1}


def test_a_required_argument_is_sent_even_when_it_is_null() -> None:
    _, params, *_ = _sent("qgis_select", {"selector": {"object_name": "c"}, "value": None})
    assert params == {"selector": {"object_name": "c"}, "value": None}


def test_the_gateways_own_arguments_do_not_reach_the_worker() -> None:
    sent = _sent("qgis_render_map", {"include_image": False, "timeout_s": 90, "instance": "@a"})
    assert sent == ("qgis_render_map", {}, "@a", 90)


@pytest.mark.parametrize("name", sorted(n for n, c in COMMANDS.items() if c.title is None))
def test_the_test_commands_are_not_tools(name: str) -> None:
    assert name.startswith("test.")
