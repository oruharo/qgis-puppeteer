"""セッションの QGIS を起こし直す。"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from pytest_qgis_puppeteer._plugin.settings import bool_setting
from pytest_qgis_puppeteer._plugin.state import CONFIG_ATTR_RESTART_SESSION_QGIS, SessionQgis
from pytest_qgis_puppeteer._settings import ENV_DEV_MODE

logger = logging.getLogger(__name__)


def wants_session_restart(config: pytest.Config, item: pytest.Item, *, fresh: bool) -> bool:
    """``@pytest.mark.qgis_restart_before`` で、このテストの前に起こし直すか（#19）。

    ``fresh_qgis`` のテストは session の QGIS を使わないので起こし直さない。
    """
    del config
    return not fresh and item.get_closest_marker("qgis_restart_before") is not None


def restart_session_qgis(
    config: pytest.Config, session: Any, nodeid: str, *, reason: str = "prior test failed"
) -> None:
    """失敗の後、session の QGIS を起こし直す（#11）。

    起こし直せなければ flag を残す（次に ``qgis`` を使うテストでもう一度試す）。
    ``session`` が `SessionQgis` でない（dev モード、または ``qgis_process`` を
    override している）なら起こし直せないので、警告して flag を捨てる。
    """
    if not isinstance(session, SessionQgis):
        setattr(config, CONFIG_ATTR_RESTART_SESSION_QGIS, False)
        logger.warning(
            "qgis_auto_fresh_after_failure = session has no effect: the session QGIS "
            "is not one this plugin started (dev mode, %s=1, or an overridden "
            "qgis_process fixture), so it is not restarted",
            ENV_DEV_MODE,
        )
        return
    logger.info("Restarting the session QGIS before %s (%s)", nodeid, reason)
    session.restart()
    setattr(config, CONFIG_ATTR_RESTART_SESSION_QGIS, False)


def resolve_auto_fresh_after_failure(config: pytest.Config) -> str | None:
    """``qgis_auto_fresh_after_failure`` ini を解釈する。

    - ``"session"`` → ``"session"``：session の QGIS を起こし直す（#11）
    - truthy（"true"/"yes"/"1"/"on"）→ ``"test"``：次の 1 本を fresh_qgis にする
    - falsy（既定の "false"/"no"/"0"/"off"）→ None：何もしない（QGIS の起動は重いので
      opt-in）
    - それ以外 → ``UsageError``
    """
    raw = config.getini("qgis_auto_fresh_after_failure")
    if raw is None or raw == "":
        return None
    if str(raw).strip().lower() == "session":
        return "session"
    enabled = bool_setting(config, "qgis_auto_fresh_after_failure", also=("session",))
    return "test" if enabled else None
