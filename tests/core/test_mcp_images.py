"""``qgis_render_map`` が、いま描いた画像だけを結果に添えるか。

QGIS の返すパスは QGIS の機械のもの。手元の同じパスに別のファイルがあっても、描いた地図と
して見せない。
"""

from __future__ import annotations

import base64
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from qgis_puppeteer.gateways import connection
from qgis_puppeteer.gateways._mcp_server import Context
from qgis_puppeteer.gateways.connection import GatewayContext
from qgis_puppeteer.gateways.mcp import build_gateway
from qgis_puppeteer.hub_file import HubFileInfo, write_hub_file

SERVER = build_gateway()
PNG = b"\x89PNG\r\n\x1a\n"


class _Qgis:
    """``qgis_render_map`` に答える、つなぎ済みの client の代わり。"""

    address = "127.0.0.1:1"
    hub_package_version = "0"

    def __init__(self, render: Callable[[dict[str, Any]], str]) -> None:
        self.render = render

    async def connect(self) -> None: ...

    async def close(self) -> None: ...

    async def call(self, _command: str, params: dict[str, Any], **_kwargs: Any) -> Any:
        return {"success": True, "path": self.render(params)}


async def _render(ctx: GatewayContext, **arguments: Any) -> tuple[dict[str, Any], bytes | None]:
    """(本文の JSON, 添えられた画像)。"""
    params = {"name": "qgis_render_map", "arguments": arguments}
    result = await SERVER.handle("tools/call", params, Context(ctx))
    assert not result["isError"]
    text, *images = result["content"]
    return json.loads(text["text"]), base64.b64decode(images[0]["data"]) if images else None


def _local(render: Callable[[dict[str, Any]], str]) -> GatewayContext:
    return GatewayContext(client=_Qgis(render))  # type: ignore[arg-type]


def _writes(data: bytes) -> Callable[[dict[str, Any]], str]:
    def render(params: dict[str, Any]) -> str:
        # QGIS と同じく、隣に書いてから置き換える
        scratch = Path(params["output_path"] + ".tmp")
        scratch.write_bytes(data)
        os.replace(scratch, params["output_path"])
        return params["output_path"]

    return render


async def test_a_new_image_is_attached(tmp_path: Path) -> None:
    path = str(tmp_path / "map.png")
    body, image = await _render(_local(_writes(PNG + b"new")), output_path=path)
    assert image == PNG + b"new"
    assert body == {"success": True, "path": path}


async def test_an_image_written_over_an_old_one_is_attached(tmp_path: Path) -> None:
    """同じ大きさで続けて描いても、書き直したものは新しい。"""
    path = tmp_path / "map.png"
    path.write_bytes(PNG + b"old")
    _, image = await _render(_local(_writes(PNG + b"new")), output_path=str(path), overwrite=True)
    assert image == PNG + b"new"


async def test_an_image_in_a_temporary_file_is_attached(tmp_path: Path) -> None:
    def render(_params: dict[str, Any]) -> str:
        path = tmp_path / "qgis_render_1.png"
        path.write_bytes(PNG)
        return str(path)

    _, image = await _render(_local(render))
    assert image == PNG


@pytest.mark.parametrize("asked", [True, False])
async def test_an_old_image_at_the_same_path_is_not_attached(tmp_path: Path, asked: bool) -> None:
    path = tmp_path / "map.png"
    path.write_bytes(PNG + b"old")
    if not asked:  # 一時ファイルは、頼む前の様子が分からないので時刻で見る
        os.utime(path, (time.time() - 60, time.time() - 60))
    arguments = {"output_path": str(path), "overwrite": True} if asked else {}
    body, image = await _render(_local(lambda _params: str(path)), **arguments)
    assert image is None
    assert "older than this rendering" in body["inline_image"]


async def test_a_file_that_is_not_an_image_is_not_attached(tmp_path: Path) -> None:
    path = str(tmp_path / "map.png")
    body, image = await _render(_local(_writes(b"secret text")), output_path=path)
    assert image is None
    assert "not a PNG" in body["inline_image"]
    assert "secret text" not in json.dumps(body)


@pytest.mark.parametrize("tls", [None, {"fingerprint_sha256": "AB"}])
async def test_only_the_hub_of_this_machine_has_its_images_attached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tls: dict[str, Any] | None
) -> None:
    """Hub ファイルに ``tls`` があれば別の機械。手元のファイルは開きもしない。"""
    hub_file = tmp_path / "hub.json"
    write_hub_file(hub_file, HubFileInfo(addresses=("127.0.0.1:1",), token="t", tls=tls))
    qgis = _Qgis(_writes(PNG + b"local"))
    monkeypatch.setattr(connection, "AutomationClient", lambda **_kwargs: qgis)
    path = str(tmp_path / "map.png")
    body, image = await _render(GatewayContext(hub_file=hub_file), output_path=path)
    assert body["path"] == path
    if tls is None:
        assert image == PNG + b"local"
    else:
        assert image is None
        assert "another machine" in body["inline_image"]
