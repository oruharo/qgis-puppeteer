"""QGIS が起動したときに出たメッセージを取っておく。"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from pytest_qgis_puppeteer import _message_check
from pytest_qgis_puppeteer._plugin.checks import read_messages
from pytest_qgis_puppeteer._plugin.settings import is_dev_mode, resolve_fail_on_message_level
from pytest_qgis_puppeteer._plugin.state import (
    CONFIG_ATTR_STARTUP_MESSAGES,
    CONFIG_ATTR_STARTUP_PROBLEMS,
)
from pytest_qgis_puppeteer._routing import Target, get_default, usable
from pytest_qgis_puppeteer.automation_client import E2EAutomationClient

logger = logging.getLogger(__name__)


def capture_startup_messages(
    config: pytest.Config,
    client: E2EAutomationClient,
    *,
    key: str,
    description: str,
    instance: str | None,
    ready_instance_id: str | None = None,
    kind: str = "session",
) -> list[dict[str, Any]]:
    """その QGIS の起動の間に出たメッセージを、QGIS ごとに 1 回だけ取っておく（#15）。

    取る前に ``pytest_qgis_ready`` を呼び、ホストの準備（ログインを待つ、など）を
    済ませてもらう（#19）。フックが例外を出したら取らずにそのまま出す（次に
    その QGIS を使うテストでもう一度呼ぶ）。

    テスト本体の直前に判定のため記録を空にするので、起動からそこまでの分は
    ここで取らないと残らない。起動が終わった時点ではなく、その QGIS を初めて
    使うテストの準備で取るのは、起動の後もプロジェクトの読み込みが続くことが
    あるため。``qgis_fail_on_message_level`` が有効なら、同じレベルと ini の
    許可リストで判定し、引っかかったものを最後のまとめ用に積む。
    """
    store: dict[str, list[dict[str, Any]]] | None = getattr(
        config, CONFIG_ATTR_STARTUP_MESSAGES, None
    )
    if store is None:
        store = {}
        setattr(config, CONFIG_ATTR_STARTUP_MESSAGES, store)
    if key in store:
        return store[key]
    if is_dev_mode():
        # 既に動いている QGIS の「起動の間」はもう過ぎている
        store[key] = []
        return store[key]
    with client.unrecorded():
        hook = getattr(config, "hook", None)
        if hook is not None and hasattr(hook, "pytest_qgis_ready"):
            before = get_default(client)
            if ready_instance_id is not None and hasattr(client, "use_instance"):
                # フックの client は、準備する QGIS に向ける（ほかの QGIS が先に居ても）
                client.use_instance(ready_instance_id)
            try:
                hook.pytest_qgis_ready(
                    config=config, client=client, instance_id=ready_instance_id, kind=kind
                )
            finally:
                if hasattr(client, "use_instance"):
                    client.use_instance(usable(before))
        try:
            messages = read_messages(client, Target(instance))
        except Exception as exc:  # noqa: BLE001 - 取れなくてもテストは進める
            logger.warning(
                "Could not read the startup messages of the %s: %s",
                description,
                exc,
                exc_info=True,
            )
            messages = []
    store[key] = messages
    level = resolve_fail_on_message_level(config)
    if level is not None:
        bad = _message_check.unexpected_messages(messages, config, min_level=level)
        if bad:
            problems: list[dict[str, Any]] = getattr(config, CONFIG_ATTR_STARTUP_PROBLEMS, [])
            problems.append({"qgis": description, "level": level, "messages": bad})
            setattr(config, CONFIG_ATTR_STARTUP_PROBLEMS, problems)
            logger.warning(
                "%d message(s) at level %s or above while the %s started; "
                "the session will fail (see the summary)",
                len(bad),
                level,
                description,
            )
    return messages
