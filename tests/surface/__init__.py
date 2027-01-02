"""外から見える形を書き出したもの（``*.json``）と、それと比べる関数。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

UPDATE = "QPUPPETEER_UPDATE_SURFACE"


def check_surface(name: str, actual: Any) -> None:
    path = Path(__file__).parent / f"{name}.json"
    if os.environ.get(UPDATE) == "1":
        text = json.dumps(actual, ensure_ascii=False, indent=2) + "\n"
        path.write_bytes(text.encode("utf-8"))
    expected = json.loads(path.read_text(encoding="utf-8"))
    assert actual == expected, f"if this change is meant, run the test again with {UPDATE}=1"
