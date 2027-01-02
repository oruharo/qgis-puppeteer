"""画像の保存先を確かめ、できた画像だけをそこへ置く（`qgis_screenshot` / `qgis_render_map`）。

既にあるファイルは、``overwrite`` が無ければ触らない。上書きするときも、新しい画像が
できるまで元のファイルを消さない。QGIS に依存しない。
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

# QGIS が画像の隣に書く位置のファイル（``QgsMapCanvas.saveAsImage``）
WORLD_FILE_SUFFIX = ".pgw"


def check_output_path(output_path: Any, overwrite: Any, *, world_file: bool = False) -> dict | None:
    """保存先がだめなら失敗の dict、よければ None。省略（None）はいつもよい。

    Args:
        world_file: 隣に ``.pgw`` も書くか。書くなら、それも上書きしないか確かめる。
    """
    if not isinstance(overwrite, bool):
        return _invalid(f"overwrite must be true or false, not {overwrite!r}")
    if output_path is None:
        return None
    if not isinstance(output_path, str):
        return _invalid(f"output_path must be a string, not {output_path!r}")
    path = Path(output_path)
    if not path.is_absolute():
        return _invalid(
            f"output_path must be an absolute path, not {output_path!r} "
            "(QGIS writes the file, from its own working folder)"
        )
    if path.suffix.lower() != ".png":
        return _invalid(f"output_path must end with .png, not {output_path!r}")
    if path.is_dir():
        return _invalid(f"output_path is a folder: {output_path}")
    if overwrite:
        return None
    for existing in (path, path.with_suffix(WORLD_FILE_SUFFIX)) if world_file else (path,):
        if os.path.lexists(existing):
            return {
                "success": False,
                "error": "file_exists",
                "message": (
                    f"{existing} already exists and was not changed; "
                    "choose another output_path, or pass overwrite=true to replace it"
                ),
                "path": str(existing),
            }
    return None


@contextmanager
def scratch_image(output_path: str) -> Iterator[str]:
    """画像を書くための、``output_path`` の隣の一時フォルダの中のパス。抜けると消える。"""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # 置き換えが一度で済むよう、同じフォルダ（同じドライブ）に作る
    folder = tempfile.mkdtemp(prefix=".qgis_puppeteer-", dir=path.parent)
    try:
        yield os.path.join(folder, "image.png")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def put_in_place(scratch: str, output_path: str) -> None:
    """できた画像（と、あれば位置のファイル）を ``output_path`` に置く。"""
    os.replace(scratch, output_path)
    world_file = Path(scratch).with_suffix(WORLD_FILE_SUFFIX)
    if world_file.exists():
        os.replace(world_file, Path(output_path).with_suffix(WORLD_FILE_SUFFIX))


def _invalid(message: str) -> dict:
    return {"success": False, "error": "invalid_argument", "message": message}
