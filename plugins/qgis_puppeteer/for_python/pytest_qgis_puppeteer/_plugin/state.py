"""1 回のテストの間、hook と fixture が受け渡す値の置き場所。"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable
from typing import Any

import pytest

from pytest_qgis_puppeteer._action_recorder import ActionRecorder
from pytest_qgis_puppeteer._environments import EnvironmentSpec
from pytest_qgis_puppeteer._report_secrets import Secrets, secrets_in
from pytest_qgis_puppeteer._routing import Silent, Targets, get_default, note_replaced, qgis_targets

logger = logging.getLogger(__name__)

DEFAULT_HUB_LISTEN_TIMEOUT_S = 10.0

DEFAULT_WORKER_REGISTER_TIMEOUT_S = 60.0

DEFAULT_QGIS_GRACEFUL_SHUTDOWN_TIMEOUT_S = 15.0

# QGIS spawn 関連
ENV_QGIS_BIN = "QPUPPETEER_QGIS_BIN"

ENV_QGIS_PYTHON = "QPUPPETEER_QGIS_PYTHON"

ENV_QGIS_ARGS = "QPUPPETEER_QGIS_ARGS"

# `qgis_command` を指定すると `qgis_bin + qgis_args` の代わりに使われる。
# ホストアプリ独自の launcher (ホスト固有の env や DB 接続情報を立てる .bat 等)
# を介して QGIS を起動するシナリオで使う。`QPUPPETEER_HUB_FILE` 等の env は
# 引き続き子プロセスに継承される（launcher 側でそれを QGIS に渡す責任）。
ENV_QGIS_COMMAND = "QPUPPETEER_QGIS_COMMAND"

# diagnostic bundle 出力先（cwd 基準）
DEFAULT_DIAG_DIR = "outputs/diagnostics"

# Hub stderr/stdout は drain thread で buffer に貯める。失敗時 diagnostic dump で
# 末尾を tail する。memory 抑制のため最大行数で truncate する。
HUB_LOG_TAIL_LINES = 500

# `pytest.Config` に乗せる attribute 名（_environments_config）。`getattr` で安全に
# アクセスできるよう一意なプレフィックスを付ける。
CONFIG_ATTR_ENV_CONFIG = "_qgis_puppeteer_envs_config"

CONFIG_ATTR_ACTIVE_ENV = "_qgis_puppeteer_active_env"

# ADR-0003 Phase 2: meta-parent モードで子 invocation を回す env 名のタプル。
# None なら single-env モード（または env 機能未使用）。
CONFIG_ATTR_META_ENVS = "_qgis_puppeteer_meta_envs"

CONFIG_ATTR_HUB_STDOUT_BUF = "_qgis_puppeteer_hub_stdout"

CONFIG_ATTR_HUB_STDERR_BUF = "_qgis_puppeteer_hub_stderr"

# ADR-0004 Phase 2: fresh_qgis で spawn 中の worker を nodeid → SpawnedWorker で
# tracking する。makereport(call) で diag bundle に spawn_stdout/stderr を書き出す
# ために fixture teardown より先に reference を取れるようにする。
CONFIG_ATTR_ACTIVE_FRESH_WORKERS = "_qgis_puppeteer_active_fresh_workers"

# ADR-0002 §17.5 失敗連鎖防止: 「直前テストが call で failed した」flag。
# 次テストの setup phase で読まれて fresh_qgis marker が動的付与されたあとクリアされる。
CONFIG_ATTR_PRIOR_TEST_FAILED = "_qgis_puppeteer_prior_test_failed"

# #11: ``qgis_auto_fresh_after_failure = session`` のとき「session の QGIS を起こし
# 直す」flag。次に ``qgis`` を使うテストの setup で読まれ、起こし直したらクリアされる。
CONFIG_ATTR_RESTART_SESSION_QGIS = "_qgis_puppeteer_restart_session_qgis"

# session の QGIS（`SessionQgis`）。``qgis`` fixture が置く
CONFIG_ATTR_SESSION_QGIS = "_qgis_puppeteer_session_qgis"

# #15: QGIS の起動の間に出たメッセージ（QGIS の key → メッセージ）と、判定に
# 引っかかったもの（[{"qgis": 説明, "level": ..., "messages": [...]}]）。最後のまとめに出す
CONFIG_ATTR_STARTUP_MESSAGES = "_qgis_puppeteer_startup_messages"

CONFIG_ATTR_STARTUP_PROBLEMS = "_qgis_puppeteer_startup_problems"

# pytest-xdist の worker が、上の問題を親に渡すときの ``workeroutput`` のキー
WORKEROUTPUT_STARTUP_PROBLEMS = "qgis_puppeteer_startup_problems"

# #15: そのテストが動く QGIS の key（qgis_startup_messages fixture が読む）。qgis fixture
# の準備が済んだ印でもある（準備の失敗を「落ちた」に数えるかを、これで決める）
STARTUP_KEY = pytest.StashKey[str]()

# #28: テストの始めに読んだ状態（テストのあとと比べる）
LEFTOVER_BASELINE_KEY = pytest.StashKey[dict]()

# #28: call で落ちたか（落ちたテストの残った状態は、エラーを重ねずに警告にする）
CALL_FAILED_KEY = pytest.StashKey[bool]()

# テスト本体の直前に未捕捉例外の記録を消せた QGIS と、消せなかった（もう居ない）QGIS
EXCEPTIONS_CLEARED_KEY = pytest.StashKey[set]()
# 報告した例外とメッセージ（``_not_reported``）。config に置く
CONFIG_ATTR_REPORTED = "_qgis_puppeteer_reported_records"

EXCEPTIONS_UNREACHABLE_KEY = pytest.StashKey[set]()

# このテストの中で、時間内に応答しなかった QGIS（もう聞かない）
_SILENT_KEY = pytest.StashKey[Silent]()

# 最後に作った `Silent`（次のテストが、前のテストで応答しなかった QGIS を知るため）
_CONFIG_ATTR_LAST_SILENT = "_qgis_puppeteer_last_silent"

# このテストが使わない QGIS（fresh_qgis のテストでの session の QGIS）。検査しない
UNUSED_QGIS_KEY = pytest.StashKey[frozenset]()

# 検査できなかった（設定の名前, 理由）
UNCHECKED_KEY = pytest.StashKey[list]()

# 本体の直前の宛先。本体が変えても、後片付けの前にここへ戻す
ROUTE_AT_CALL_KEY = pytest.StashKey[Any]()

# 報告に出してはいけない値（パスワード欄に入れたもの）
_SECRETS_KEY = pytest.StashKey[Secrets]()

# そのうち、パスワードと分かった値の全部。QGIS のメッセージには、前のテストの分も残っている
_CONFIG_ATTR_HIDDEN_VALUES = "_qgis_puppeteer_hidden_values"

# fixture が use_instance で決めた宛先（`_routing.Routes`）
CONFIG_ATTR_ROUTES = "_qgis_puppeteer_routes"

# ADR-0003 Phase 3: 子側で test outcomes を集計するための buffer
# (counts dict + failed_tests list + start time)。``pytest_sessionfinish`` で
# ``_env_stats.json`` に書き出される。
CONFIG_ATTR_ENV_STATS = "_qgis_puppeteer_env_stats"

# 複数の env を回した親が、子の JUnit XML をまとめたもの（書き出し先, tree）。
# pytest 自身の junitxml が空のレポートを書いた後に、pytest_unconfigure で上書きする
CONFIG_ATTR_MERGED_JUNIT = "_qgis_puppeteer_merged_junit"

# 集約レポートの schema_version（``summary.json`` / ``_env_stats.json``）
SUMMARY_SCHEMA_VERSION = 1

# 子 invocation が「自分は meta-parent から呼ばれた」と分かるよう env 変数で signal する。
# 子側ではこの env を見て更なる recursion を抑止する保険として使う。
ENV_META_CHILD = "QPUPPETEER_META_CHILD"


def get_active_env(config: pytest.Config) -> EnvironmentSpec | None:
    """plugin 内部用 accessor。fixture から active env 設定を取得。"""
    return getattr(config, CONFIG_ATTR_ACTIVE_ENV, None)


class SessionQgis:
    """session の QGIS（`qgis_process` fixture の値）。

    `spawn_qgis` を ``ExitStack`` で持つので、session の途中で止めて起こし
    直せる。失敗したテストが残したもの（閉じ忘れのダイアログなど）で後続が
    落ち続けるのを止めるため（#11）。

    Attributes:
        worker: 今の session の QGIS。止めている間は None。
        startup_messages: 今の QGIS の起動の間に出た QgsMessageLog のメッセージ
            （#15）。最初に ``qgis`` fixture を使うテストの準備で入る。それまでは None。
    """

    def __init__(self, spawn: Callable[[], contextlib.AbstractContextManager[Any]]) -> None:
        self._spawn = spawn
        self._stack: contextlib.ExitStack | None = None
        self.worker: Any = None
        self.startup_messages: list[dict[str, Any]] | None = None
        # 起こした回数。2 回目以降は起こし直し（pytest_qgis_ready の kind="restart"）
        self.start_count = 0
        # 宛先がこの QGIS なら、起こし直したあとも追いかける client（qgis fixture が渡す）
        self._client: Any = None
        self._last_instance_id: str | None = None
        self._was_target = False

    def follow(self, client: Any) -> None:
        """``client`` の宛先がこの QGIS のとき、起こし直したら新しい QGIS に向け直す。"""
        self._client = client

    def start(self) -> None:
        """QGIS を起こし、コマンドを処理できるまで待つ。"""
        if self._stack is not None:
            return
        stack = contextlib.ExitStack()
        try:
            self.worker = stack.enter_context(self._spawn())
            self.startup_messages = None
            self.start_count += 1
            self._stack = stack
            self._retarget()
        except BaseException:
            # 起きた直後の Ctrl+C でも QGIS を残さない
            self._stack = None
            self.worker = None
            stack.close()
            raise

    def stop(self) -> None:
        """QGIS を閉じる（`spawn.stop_registered_worker`）。止まっていれば何もしない。"""
        stack, self._stack = self._stack, None
        instance_id = getattr(self.worker, "instance_id", None)
        if instance_id is not None:
            self._last_instance_id = instance_id
            self._was_target = get_default(self._client) == instance_id
        self.worker = None
        if stack is not None:
            stack.close()

    def wait_for_exit(self, timeout_s: float = 30.0) -> None:
        """QGIS が自分で終わるのを待つ。止まっていれば何もしない。

        終了の操作（メニューの終了、メインウィンドウを閉じる）のテストで、そのあとに使う。
        閉じる依頼はしない。このあと QGIS を使うなら ``restart()`` で起こす。

        Raises:
            TimeoutError: ``timeout_s`` 秒たっても終わらない
        """
        from pytest_qgis_puppeteer.spawn import wait_for_process_exit

        worker = self.worker
        if worker is not None and not wait_for_process_exit(worker.pid, timeout_s=timeout_s):
            raise TimeoutError(f"QGIS (pid {worker.pid}) was still running after {timeout_s}s")

    def _retarget(self) -> None:
        """前の QGIS に向いていた宛先を、起こし直した QGIS に向ける。"""
        old, new = self._last_instance_id, getattr(self.worker, "instance_id", None)
        if old is None or new is None or old == new:
            return
        note_replaced(old, new)
        if self._was_target and self._client is not None:
            self._client.use_instance(new)
        self._was_target = False

    def restart(self) -> None:
        """QGIS を閉じて、同じ設定で起こし直す。

        起こし直した QGIS は instance_id が変わる。テストの途中で呼んでも、``qgis`` /
        ``qgis_client`` の宛先は新しい QGIS に向く。``qgis_hub_ready`` の値（最初の
        instance_id）は古くなる。
        """
        started = time.monotonic()
        self.stop()
        self.start()
        logger.info(
            "Session QGIS restarted in %.1fs (instance_id=%s)",
            time.monotonic() - started,
            getattr(self.worker, "instance_id", None),
        )


def silent_of(item: pytest.Item) -> Silent:
    """このテストの中で応答しなかった QGIS。"""
    stash = getattr(item, "stash", None)
    if stash is None:
        return Silent()
    if _SILENT_KEY not in stash:
        config = getattr(item, "config", None)
        stash[_SILENT_KEY] = Silent(getattr(config, _CONFIG_ATTR_LAST_SILENT, None))
        if config is not None:
            setattr(config, _CONFIG_ATTR_LAST_SILENT, stash[_SILENT_KEY])
    return stash[_SILENT_KEY]


def targets_of(item: pytest.Item, client: Any) -> Targets:
    """このテストの前後に聞く QGIS。"""
    stash = getattr(item, "stash", None)
    exclude = stash.get(UNUSED_QGIS_KEY, frozenset()) if stash is not None else frozenset()
    return qgis_targets(client, exclude=exclude, answered=answered_instances(client))


def answered_instances(client: Any) -> set[str]:
    """このテストの呼び出しに答えた QGIS（呼び出しの宛先に書いた名前）。"""
    recorder = getattr(client, "get_recorder", lambda: None)()
    if recorder is None:
        return set()
    return {a.instance for a in recorder.actions() if a.error is None and a.instance is not None}


def uses_automation_client(item: pytest.Item) -> bool:
    """fixture を持つのは関数のテストだけ。ほかのプラグインの独自の Item には無い。"""
    return "qgis_client" in getattr(item, "fixturenames", ())


def try_get_automation_client(item: pytest.Item) -> Any | None:
    """fixture 解決済みなら ``qgis_client`` を返す。なければ None。

    ``pytest_runtest_call`` 時点では funcargs が populated なので
    ``item.funcargs.get("qgis_client")`` で取れる。fixture を使わない test
    では None を返す。
    """
    if not uses_automation_client(item):
        return None
    try:
        return getattr(item, "funcargs", {}).get("qgis_client")
    except Exception:  # noqa: BLE001
        return None


def secrets_of(item: pytest.Item, excinfo: pytest.ExceptionInfo[Any] | None = None) -> Secrets:
    """報告に出してはいけない値。前の段（本体など）で見つけたものも含む。

    捕まえたログの節は、あとの段（後片付け）の報告にも繰り返し入るため。パスワードと
    分かった値は、あとのテストでも消す（起こしたままの QGIS のメッセージに残っている）。
    """
    found = secrets_in(excinfo.value) if excinfo is not None else Secrets()
    client = try_get_automation_client(item)
    recorder = getattr(client, "get_recorder", lambda: None)()
    if isinstance(recorder, ActionRecorder):
        # 入れるのには成功し、そのあとで落ちたとき。テストの変数に残っていると表示される
        found.add(recorder.hidden_values())
    config = getattr(item, "config", None)
    if config is not None:
        known = getattr(config, _CONFIG_ATTR_HIDDEN_VALUES, frozenset()) | found.known
        setattr(config, _CONFIG_ATTR_HIDDEN_VALUES, known)
        found.known |= known
    stash = getattr(item, "stash", None)
    if stash is None:
        return found
    if _SECRETS_KEY not in stash:
        stash[_SECRETS_KEY] = Secrets()
    stash[_SECRETS_KEY].add(found)
    return stash[_SECRETS_KEY]
