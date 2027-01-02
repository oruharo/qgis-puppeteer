"""pytest のメソッドが、命令の表（``qgis_puppeteer.commands``）とずれていないか（ADR-0009 D2）。

メソッドは、エディタの補完と型のために手で書いている。命令に引数を足したときに、メソッドへ
足し忘れるのを見つける。
"""

from __future__ import annotations

import inspect

import pytest
from pytest_qgis_puppeteer.automation_client import E2EAutomationClient
from qgis_puppeteer.commands import COMMANDS

# メソッドの無い命令。足すか、ここに理由を書くかを決める
NO_METHOD = {
    "qgis_execute_with_permission",  # 許可を尋ねる相手がいない（テストは信頼モードで動かす）
    "qgis_get_whitelist",
    "qgis_clear_session_permissions",
    "qgis_get_leftover_state",  # fixture が使う
    "qgis_clear_dialog_handlers",  # fixture が使う
}
# 命令には無い、pytest の側だけの引数
ONLY_IN_METHOD = {
    "instance": "どの QGIS に送るか（全部のメソッドにある）",
    "timeout_s": "返事を待つ秒数",
    "persist": "テストが終わっても規則を残すか",
}
# メソッドに無い引数・違う名前・違う既定値。減らすだけで、足さない
KNOWN = {
    "qgis_screenshot": {"overwrite"},  # いつも上書きする
    "qgis_render_map": {"overwrite"},
    "qgis_read_rows": {"cell"},  # read_cell にある
    "qgis_check_actionability": {"operation"},
    "qgis_register_dialog_handler": {"action", "name", "once"},
    "test.signal_spy_start": {"signal"},  # signal_name
    "test.wait_for_signal": {"signal"},
}
RENAMED = {"signal_name"}


def _method_name(command: str) -> str:
    return command.removeprefix("qgis_").removeprefix("test.")


def test_every_command_has_a_method() -> None:
    missing = {name for name in COMMANDS if not hasattr(E2EAutomationClient, _method_name(name))}
    assert missing == NO_METHOD


@pytest.mark.parametrize("name", sorted(COMMANDS.keys() - NO_METHOD))
def test_the_method_takes_what_the_command_takes(name: str) -> None:
    method = inspect.signature(getattr(E2EAutomationClient, _method_name(name))).parameters
    command = {param.name: param for param in COMMANDS[name].params}

    extra = method.keys() - command.keys() - {"self"}
    assert extra - RENAMED <= ONLY_IN_METHOD.keys()

    differs = set()
    for key, param in command.items():
        expected = inspect.Parameter.empty if param.required else param.default
        if key not in method or method[key].default != expected:
            differs.add(key)
    assert differs == KNOWN.get(name, set())
