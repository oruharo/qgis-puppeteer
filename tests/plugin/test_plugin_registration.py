"""`qgis_plugin/plugin.py`：登録の結果で、起動ファイルとメッセージバーがどうなるか。

QGIS も Qt も無い環境で動かすため、`qgis` と `Worker` は偽物にする。起動ファイルの
読み書き（`mcp_launcher`）は本物で、場所だけ一時フォルダに向ける。
"""

from __future__ import annotations

import importlib
import json
import sys
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock

import pytest
from qgis_puppeteer.qgis_plugin import mcp_launcher
from qgis_puppeteer.qgis_plugin.mcp_launcher import LauncherTarget

PLUGIN_MODULE = "qgis_puppeteer.qgis_plugin.plugin"
REFUSED = "protocol_version_mismatch: ..."


class _Signal:
    def __init__(self) -> None:
        self._slots: list[Callable[..., Any]] = []

    def connect(self, slot: Callable[..., Any]) -> None:
        self._slots.append(slot)

    def emit(self, *args: object) -> None:
        for slot in self._slots:
            slot(*args)


class _Worker:
    update_project: Any = None

    def __init__(self, **kwargs: object) -> None:
        self.project = kwargs["project"]
        self.registered = _Signal()
        self.unregistered = _Signal()
        self.register_failed = _Signal()
        self.hub_startup_failed = _Signal()

    def connect_to_hub(self) -> None:
        pass


class _Action:
    def __init__(self, text: str, _parent: object) -> None:
        self.text = text
        self.triggered = _Signal()


class _Qgis:
    """偽の QGIS で起こしたプラグイン。"""

    def __init__(self, module: Any, clipboard: MagicMock) -> None:
        self.iface = MagicMock()
        self._clipboard = clipboard
        self._plugin = module.QgisPuppeteerPlugin(self.iface)
        self._plugin._register_handlers = lambda: None
        self._plugin._start_dialog_handler_polling = lambda: None

    def start(self) -> _Worker:
        self._plugin.initGui()
        return self._plugin._worker

    def project_opened(self) -> None:
        self._plugin._on_project_file_changed()

    def copy(self, text: str) -> str | None:
        """メニューの項目を選ぶ。クリップボードに入ったもの（入らなければ None）。"""
        self._clipboard.setText.reset_mock()
        actions = [call.args[1] for call in self.iface.addPluginToMenu.call_args_list]
        next(a for a in actions if a.text == text).triggered.emit(False)
        call = self._clipboard.setText.call_args
        return call.args[0] if call else None

    def messages(self) -> list[tuple[str, int]]:
        """メッセージバーに出した文と、消えるまでの秒（0 なら閉じるまで残る）。"""
        calls = self.iface.messageBar().pushMessage.call_args_list
        return [(c.args[1], c.kwargs["duration"]) for c in calls]


@pytest.fixture
def qgis(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Qgis]:
    clipboard = MagicMock()
    stubs: dict[str, dict[str, object]] = {
        "qgis": {},
        "qgis_puppeteer.qgis_tools.queued": {"is_held": lambda: False},
        "qgis.PyQt": {},
        "qgis.PyQt.QtCore": {
            n: MagicMock() for n in ("QCoreApplication", "QEventLoop", "Qt", "QTimer")
        },
        "qgis.PyQt.QtWidgets": {
            "QAction": _Action,
            "QApplication": MagicMock(clipboard=lambda: clipboard),
        },
        "qgis.core": {n: MagicMock() for n in ("Qgis", "QgsApplication", "QgsProject")},
        "qgis_puppeteer.worker": {"Worker": _Worker},
    }
    for name, members in stubs.items():
        module = ModuleType(name)
        vars(module).update(members)
        monkeypatch.setitem(sys.modules, name, module)
    for name in ("QPUPPETEER_HUB_FILE", "QPUPPETEER_LAUNCH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delitem(sys.modules, PLUGIN_MODULE, raising=False)
    yield _Qgis(importlib.import_module(PLUGIN_MODULE), clipboard)
    sys.modules.pop(PLUGIN_MODULE, None)


@pytest.fixture
def launcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home" / "mcp.cmd"
    monkeypatch.setattr(mcp_launcher, "launcher_path", lambda: path)
    return path


def _mine() -> LauncherTarget:
    mine = mcp_launcher.own_target()
    assert mine is not None
    return mine


def _other_plugin(path: Path, folder: Path, version: str = "0.0.1") -> LauncherTarget:
    """起動ファイルを、別のプロファイルの ``version`` のプラグインに向けておく。"""
    folder.mkdir()
    script = folder / "_mcp_bootstrap.py"
    script.write_text("")
    target = LauncherTarget(python=sys.executable, script=str(script), version=version)
    mcp_launcher.update_launcher(path, target)
    return target


class TestLauncher:
    """起動ファイルの向きは、Hub につながった QGIS だけが変える。"""

    def test_a_refused_newer_plugin_leaves_it(
        self, qgis: _Qgis, launcher: Path, tmp_path: Path
    ) -> None:
        running = _other_plugin(launcher, tmp_path / "old")
        worker = qgis.start()
        assert mcp_launcher.read_target(launcher) == running
        worker.register_failed.emit(REFUSED)
        assert mcp_launcher.read_target(launcher) == running

    def test_a_registered_newer_plugin_takes_it(
        self, qgis: _Qgis, launcher: Path, tmp_path: Path
    ) -> None:
        _other_plugin(launcher, tmp_path / "old")
        qgis.start().registered.emit("w-1")
        assert mcp_launcher.read_target(launcher) == _mine()

    def test_registering_again_leaves_it(self, qgis: _Qgis, launcher: Path) -> None:
        """動いている間にフォルダが新しくなり、別の QGIS がその版を書いたあとのつなぎ直し。"""
        worker = qgis.start()
        worker.registered.emit("w-1")
        later = replace(_mine(), version="999.0.0")
        mcp_launcher.update_launcher(launcher, later)
        worker.registered.emit("w-2")
        assert mcp_launcher.read_target(launcher) == later

    @pytest.mark.parametrize("before", ["missing", "dead"])
    def test_it_is_made_before_the_hub_answers(
        self, qgis: _Qgis, launcher: Path, tmp_path: Path, before: str
    ) -> None:
        """初めて使う人や、Hub を起こせなかった QGIS でも、メニューで写した設定が動く。"""
        if before == "dead":
            Path(_other_plugin(launcher, tmp_path / "gone", "999.0.0").script).unlink()
        qgis.start()
        assert mcp_launcher.read_target(launcher) == _mine()

    @pytest.mark.parametrize("result", ["waiting", "refused", "no hub", "registered"])
    def test_the_menu_copies_a_launcher_that_exists(
        self, qgis: _Qgis, launcher: Path, result: str
    ) -> None:
        worker = qgis.start()
        if result == "refused":
            worker.register_failed.emit(REFUSED)
        elif result == "no hub":
            worker.hub_startup_failed.emit("...")
        elif result == "registered":
            worker.registered.emit("w-1")
        assert launcher.is_file()
        desktop = qgis.copy("Copy Claude Desktop configuration")
        assert desktop is not None
        server = json.loads(desktop)["mcpServers"]["qgis-puppeteer"]
        assert str(launcher) in [server["command"], *server["args"]]
        assert str(launcher) in (qgis.copy("Copy Claude Code command") or "")

    def test_a_qgis_with_its_own_hub_file_never_touches_it(
        self, qgis: _Qgis, launcher: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("QPUPPETEER_HUB_FILE", str(tmp_path / "hub.json"))
        worker = qgis.start()
        worker.registered.emit("w-1")
        assert not launcher.exists()


class TestMessages:
    def test_a_refusal_stays_until_it_is_closed(self, qgis: _Qgis, launcher: Path) -> None:
        qgis.start().register_failed.emit(REFUSED)
        assert qgis.messages() == [(f"QGIS Puppeteer: register failed ({REFUSED})", 0)]

    def test_a_notice_goes_away_by_itself(self, qgis: _Qgis, launcher: Path) -> None:
        qgis.start().registered.emit("w-1")
        assert qgis.messages() == [("QGIS Puppeteer: w-1", 5)]


class TestProjectLocation:
    """Hub の一覧・ログ・診断に出る、いま開いているプロジェクトの場所。"""

    @pytest.mark.parametrize(
        ("file_name", "shown"),
        [
            ("", None),
            ("C:/data/key=town/project.qgz", "C:/data/key=town/project.qgz"),
            (
                "geopackage:C:/data/a.gpkg?projectName=town",
                "geopackage:C:/data/a.gpkg?projectName=town",
            ),
            (
                "postgresql://alice:S3%3Acr%40et@db:5432?dbname=gis&schema=s&project=town",
                "postgresql://alice:***@db:5432?dbname=gis&schema=s&project=town",
            ),
            (
                "oracle://alice:S3cret@db:1521?dbname=gis&schema=s&project=town",
                "oracle://alice:***@db:1521?dbname=gis&schema=s&project=town",
            ),
        ],
    )
    def test_it_has_no_password(
        self, qgis: _Qgis, launcher: Path, file_name: str, shown: str | None
    ) -> None:
        sys.modules["qgis.core"].QgsProject.instance().fileName.return_value = file_name
        worker = qgis.start()
        assert worker.project == shown

        worker.update_project = MagicMock()  # 開き直したときも同じ
        qgis.project_opened()
        worker.update_project.assert_called_once_with(shown)


def test_commands_of_another_plugin_are_taken_once(
    qgis: _Qgis, launcher: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """起動の間に 2 回探しても、登録できたコマンドの 2 回目の登録をしない（ERROR を出さない）。"""
    plugins: dict[str, object] = {"early": object()}
    utils = ModuleType("qgis.utils")
    vars(utils)["plugins"] = plugins
    monkeypatch.setitem(sys.modules, "qgis.utils", utils)
    builds: list[str] = []
    more: dict[str, object] = {}
    for name in ("early", "late"):
        api = ModuleType(f"{name}.puppeteer_api")
        vars(api)["build_handlers"] = lambda iface, name=name: (
            builds.append(name) or {f"{name}.run": dict} | (more if name == "early" else {})
        )
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
        monkeypatch.setitem(sys.modules, api.__name__, api)
    worker = qgis.start()
    registered: list[str] = []
    worker.register_handler = lambda command, _handler: registered.append(command)  # type: ignore[attr-defined]

    qgis._plugin._discover_extension_handlers()
    plugins["late"] = object()
    more["early.more"] = dict  # 1 回目には無かったコマンド
    qgis._plugin._discover_extension_handlers()

    assert builds == ["early", "early", "late"]
    assert registered == ["early.run", "early.more", "late.run"]
    assert not caplog.records
