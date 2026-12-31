# QGIS に型情報が無いので、名前はすべて Any として扱う（pyright 用。実行時には使わない）。
from typing import Any

def __getattr__(name: str) -> Any: ...
