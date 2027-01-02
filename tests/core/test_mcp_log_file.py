"""gateway のログファイル。いくつもの gateway が同じファイルに書いても、記録を失わない。"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest
from qgis_puppeteer.gateways.mcp import SharedRotatingFileHandler


def _handler(path: Path) -> SharedRotatingFileHandler:
    return SharedRotatingFileHandler(path, maxBytes=30, backupCount=2, encoding="utf-8")


def _write(handler: logging.Handler, text: str) -> None:
    handler.emit(logging.makeLogRecord({"msg": text}))


def test_old_files_are_kept_in_order(tmp_path: Path) -> None:
    handler = _handler(tmp_path / "g.log")
    for i in range(4):
        _write(handler, f"{i}" * 20)
    handler.close()
    found = {p.name: p.read_text(encoding="utf-8").strip()[0] for p in tmp_path.iterdir()}
    assert found == {"g.log": "3", "g.log.1": "2", "g.log.2": "1"}


def test_a_file_that_cannot_be_renamed_is_written_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows では、ほかの gateway が開いているファイルの名前を変えられない。"""
    handler = _handler(tmp_path / "g.log")
    tries: list[str] = []

    def busy(source: str, _target: str) -> None:
        tries.append(source)
        raise PermissionError

    with monkeypatch.context() as m:
        m.setattr(os, "replace", busy)
        for i in range(3):
            _write(handler, f"{i}" * 20)
    assert len(tries) == 1  # 毎行は試さない
    lines = (tmp_path / "g.log").read_text(encoding="utf-8").splitlines()
    assert [line[0] for line in lines] == ["0", "1", "2"]

    handler._retry_at = 0.0  # しばらくたった
    _write(handler, "3" * 20)
    handler.close()
    assert (tmp_path / "g.log").read_text(encoding="utf-8").strip() == "3" * 20
    assert sorted(p.name for p in tmp_path.iterdir()) == ["g.log", "g.log.1"]


def test_two_gateways_keep_every_line(tmp_path: Path) -> None:
    first, second = _handler(tmp_path / "g.log"), _handler(tmp_path / "g.log")
    _write(first, "a" * 25)
    _write(second, "b" * 25)
    _write(first, "c" * 25)
    first.close()
    second.close()
    text = "".join(p.read_text(encoding="utf-8") for p in tmp_path.iterdir())
    assert all(letter * 25 in text for letter in "abc")
