from __future__ import annotations

import pytest
from pytest_qgis_puppeteer import spawn


@pytest.fixture(autouse=True)
def _no_qgis_was_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    """止めた QGIS の名前を、次のテストに持ち越さない（どのテストも ``w-1`` などを使う）。"""
    monkeypatch.setattr(spawn, "_stopped_instances", set())
