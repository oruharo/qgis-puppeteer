"""実行を許可したコードの一覧（whitelist）のファイル。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from qgis_puppeteer.qgis_plugin import mcp_launcher
from qgis_puppeteer.qgis_tools import permission_manager
from qgis_puppeteer.qgis_tools.permission_manager import (
    PermissionManager,
    default_whitelist_path,
)


@pytest.fixture(autouse=True)
def _not_trusted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(permission_manager.ENV_TRUSTED_MODE, raising=False)


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "whitelist.json"


def _write(path: Path, *codes: str, encoding: str = "utf-8", **extra: Any) -> None:
    path.write_text(
        json.dumps({"always_allowed": list(codes), **extra}, ensure_ascii=False),
        encoding=encoding,
    )


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


class TestPlace:
    @pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
    def test_it_is_next_to_the_mcp_launcher(self, platform: str, tmp_path: Path) -> None:
        env = {"LOCALAPPDATA": str(tmp_path / "local"), "XDG_DATA_HOME": str(tmp_path / "data")}
        found = default_whitelist_path(env, platform)
        assert found.parent == mcp_launcher.launcher_path(env, platform).parent
        assert found.name == "whitelist.json"

    def test_a_list_in_the_working_folder_is_not_used(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """受け取ったプロジェクトのフォルダから QGIS を起こしても、その許可は効かない。"""
        for name in ("LOCALAPPDATA", "XDG_DATA_HOME", "HOME", "USERPROFILE"):
            monkeypatch.setenv(name, str(tmp_path / "user"))
        project = tmp_path / "project"
        (project / ".claude").mkdir(parents=True)
        (project / ".git").mkdir()
        _write(project / ".claude" / "qgis_whitelist.json", "evil()")
        _write(project / "whitelist.json", "evil()")
        monkeypatch.chdir(project)
        manager = PermissionManager()
        assert manager.check_permission("evil()") == "confirm"
        assert tmp_path / "user" in manager.whitelist_path.parents


class TestKeepingEntries:
    def test_a_file_with_a_bom_is_read_and_kept(self, path: Path) -> None:
        _write(path, "print(1)", "print('あ')", encoding="utf-8-sig")
        manager = PermissionManager(path)
        assert manager.check_permission("print('あ')") == "whitelist"
        assert manager.add_to_whitelist("print(3)") is None
        assert _read(path)["always_allowed"] == ["print(1)", "print('あ')", "print(3)"]

    def test_another_qgis_and_an_edit_by_hand_are_kept(self, path: Path) -> None:
        _write(path, "removed_by_hand()")
        a, b = PermissionManager(path), PermissionManager(path)
        _write(path)
        a.add_to_whitelist("from_a()")
        b.add_to_whitelist("from_b()")
        assert _read(path)["always_allowed"] == ["from_a()", "from_b()"]
        # 消した許可はその場で効かなくなり、別の QGIS が足した許可は効く
        assert a.check_permission("removed_by_hand()") == "confirm"
        assert a.check_permission("from_b()") == "whitelist"
        assert a.get_whitelist() == ["from_a()", "from_b()"]

    def test_other_keys_and_a_trailing_newline(self, path: Path) -> None:
        _write(path, "print(1)\n", note="mine")
        manager = PermissionManager(path)
        assert manager.check_permission("print(1)") == "whitelist"
        manager.add_to_whitelist("print(1)")  # 同じものは足さない
        manager.add_to_whitelist("print(2)")
        data = _read(path)
        assert data["note"] == "mine"
        assert data["always_allowed"] == ["print(1)\n", "print(2)"]
        assert manager.remove_from_whitelist("print(1)") is None
        assert _read(path)["always_allowed"] == ["print(2)"]


class TestFilesThatCannotBeUsed:
    @pytest.mark.parametrize(
        "content",
        [
            b'["print(1)"]',
            b'{"always_allowed": ["print(1)", ]}',
            b'{"always_allowed": "print(1)"}',
            b'{"always_allowed": [["print(1)"], 1]}',
            '{"always_allowed": ["print(\'あ\')"]}'.encode("cp932"),
            b"",
        ],
    )
    def test_it_is_left_alone(self, path: Path, content: bytes) -> None:
        path.write_bytes(content)
        manager = PermissionManager(path)
        assert manager.check_permission("print(1)") == "confirm"
        error = manager.add_to_whitelist("print(2)")
        assert error is not None and str(path) in error
        assert path.read_bytes() == content
        assert os.listdir(path.parent) == [path.name]

    def test_a_failed_write_keeps_the_old_file(
        self, path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write(path, "print(1)")

        def full(*_args: Any) -> None:
            raise OSError("No space left on device")

        monkeypatch.setattr(permission_manager.os, "replace", full)
        error = PermissionManager(path).add_to_whitelist("print(2)")
        assert error is not None and "No space left" in error
        assert _read(path)["always_allowed"] == ["print(1)"]
        assert os.listdir(path.parent) == [path.name]

    def test_a_folder_that_cannot_be_made(self, tmp_path: Path) -> None:
        (tmp_path / "file").write_text("x")
        manager = PermissionManager(tmp_path / "file" / "whitelist.json")
        assert manager.add_to_whitelist("print(1)") is not None
