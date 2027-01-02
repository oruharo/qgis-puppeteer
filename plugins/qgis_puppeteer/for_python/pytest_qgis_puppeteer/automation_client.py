"""`qgis_puppeteer.AutomationClient` の E2E 用同期ラッパ。

pytest fixture は sync で書くのが素直なので、非同期 API を薄く同期化する。
内部で単一の asyncio event loop を保持し、各メソッドで `run_until_complete`
を呼ぶ形（session 全期間で 1 ループ再利用なので connect/call/close の文脈が
切れない）。

## 提供 API

- `connect()` / `close()` / `list_instances()` / `wait_for_worker()` / `call()`
- 便利メソッド（ADR-0002 §2）: `execute_python` / `snapshot_ui` /
  `click_widget` / `fill` / `select` / `check` / `uncheck` / `set_value` /
  `screenshot` / canvas extent / 選択フィーチャ / `wait_for_*` の同期ラッパ。Worker 側のコマンド名は
  命令の表（`qgis_puppeteer.commands`）と対応する。

`wait_for_*` は Worker 側に専用 handler が無いため、`snapshot_ui(
include_main_window=True)` を `poll_interval_s` 間隔で繰り返し呼んで条件成立
を判定する。timeout 時は `TimeoutError` を上げる（ADR-0002 §11 の Locator
推奨 250ms に揃える）。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import warnings
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Any

from qgis_puppeteer.client import (
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    AutomationClient,
    ConfirmationRequiredError,
    InstanceInfo,
    NonSerializableResultError,
    NotConnectedError,
    RegistrationRejectedError,
    RequestError,
    WorkerCodeError,
    find_rejection,
)
from qgis_puppeteer.deadline import Deadline
from qgis_puppeteer.hub_file import resolve_hub_file_path
from qgis_puppeteer.hub_state import select_by_selector
from qgis_puppeteer.protocol import ErrorCode, RejectedRegistration, Role, error_code_value
from qgis_puppeteer.selector_match import check_selector
from qgis_puppeteer.waiting import (
    evaluate,
    evaluate_window,
    read_window,
    undecided_by_ambiguity,
)

from pytest_qgis_puppeteer._asking import NoAnswerError, ambiguous_error, ask

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pytest_qgis_puppeteer._action_recorder import ActionRecorder

logger = logging.getLogger("pytest_qgis_puppeteer.automation_client")


class ModalBlockedError(RuntimeError):
    """プロジェクト読み込みがモーダルに遮られて進まない時に上がる例外。

    例えばログインダイアログ等のモーダルが開いていると、ユーザが応答する
    まで QGIS 側のプロジェクト読み込みが止まる。`wait_for_project_loaded`
    がその間 `list_layers` を空で受け続けて timeout する代わりに、本例外で
    早期に「モーダル block である」ことを呼び出し側に通知する。

    `modal` 属性に `snapshot_ui` から抜き出したモーダル辞書を持つので、
    テスト側で原因のダイアログを特定して diagnostics に残せる。
    """

    def __init__(self, message: str, *, modal: dict[str, Any]) -> None:
        super().__init__(message)
        self.modal = modal


class QgisCommandError(RuntimeError):
    """QGIS がコマンドに ``success: false`` で答えた（レイヤが無い、画像を保存できない、など）。

    失敗の dict をそのまま返すと、戻り値を見ないテストが、できていないのに気付かず
    進む。``command`` にコマンド名、``error`` に Worker の error（コードか説明の文）、
    ``result`` に戻り値全体を持つ。例外にせず dict を見たいときは
    :meth:`E2EAutomationClient.call` を使う。
    """

    def __init__(self, command: str, result: dict[str, Any]) -> None:
        self.command = command
        self.result = result
        self.error = result.get("error")
        details = {k: v for k, v in result.items() if k not in ("success", "error")}
        super().__init__(f"{command} failed: {self.error} {details}")


class WidgetOperationError(QgisCommandError):
    """``click_widget`` や値の操作（``fill`` など）が ``success: false`` を返した（#23）。

    ``error`` は error コード（``widget_not_found`` / ``widget_disabled`` /
    ``index_out_of_range`` / ``value_not_applied`` など）、``widget`` は対象の要約。
    """

    def __init__(self, command: str, result: dict[str, Any]) -> None:
        super().__init__(command, result)
        self.widget = result.get("widget")


class QgisUnusedDialogHandlerWarning(UserWarning):
    """``once`` の dialog handler が、一度も確認に答えずに外された（#40）。

    来るはずの確認が来なかった（predicate が当たらなかった、確認の出る操作が
    動かなかった）ことを知らせる。``-W error::...`` で失敗にもできる。
    """


@dataclass(frozen=True)
class _DialogHandlerEntry:
    """テストの終わりに外す handler の記録（#40）。"""

    name: str
    instance: str | None
    predicate: dict[str, Any]
    button: str | None
    once: bool
    # テストの終わりに外せなかった。QGIS に残っていて、あとの確認に答えうる
    kept: bool = False


def _unused_message(entry: _DialogHandlerEntry, where: str) -> str:
    button = f", button={entry.button!r}" if entry.button is not None else ""
    return (
        f"dialog handler {entry.name!r} (predicate={entry.predicate!r}{button}) answered no "
        f"dialog before the end of {where}"
    )


def _checked(command: str, result: Any) -> Any:
    """結果をそのまま返す。``success: false`` なら :class:`QgisCommandError`。"""
    if isinstance(result, dict) and result.get("success") is False:
        raise QgisCommandError(command, result)
    return result


def _found_spy(command: str, spy_id: int, result: Any) -> Any:
    """spy の記録をそのまま返す。記録が無ければ :class:`QgisCommandError`。

    無い記録を「0 回」と読むと、「発火しないこと」を確かめるテストが必ず通る。
    """
    if isinstance(result, dict) and result.get("found") is False:
        message = (
            f"no signal spy with spy_id={spy_id}: it was stopped, or signal_spy_start() found "
            "no widget (matched=False)"
        )
        raise QgisCommandError(
            command, {**result, "success": False, "error": "spy_not_found", "message": message}
        )
    return _checked(command, result)


def _raise_for_widget_result(command: str, result: Any) -> None:
    """``success: false`` なら :class:`WidgetOperationError` にする。"""
    if isinstance(result, dict) and result.get("success") is False:
        raise WidgetOperationError(command, result)


@dataclass(frozen=True)
class ExecResult:
    """``execute_python_detailed`` の戻り値（handler 応答の typed ビュー）。

    値モード ``execute_python`` と違い **コード失敗でも raise しない**。成否や
    stdout / 非直列化状態を自分で検査したいとき用。``raw`` に元 dict を保持する。
    """

    success: bool
    result_set: bool
    value: Any
    result_serializable: bool
    stdout: str
    stderr: str
    error: str | None = None
    traceback: str | None = None
    result_type: str | None = None
    result_repr: str | None = None
    requires_confirmation: bool = False
    permission_level: str | None = None
    risk_level: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_payload(cls, payload: Any) -> ExecResult:
        """handler の結果 dict（または非 dict）から ExecResult を構築する。"""
        d = payload if isinstance(payload, dict) else {}
        return cls(
            success=bool(d.get("success", False)),
            result_set=bool(d.get("result_set", False)),
            value=d.get("result"),
            result_serializable=bool(d.get("result_serializable", True)),
            stdout=str(d.get("stdout", "")),
            stderr=str(d.get("stderr", "")),
            error=d.get("error"),
            traceback=d.get("traceback"),
            result_type=d.get("result_type"),
            result_repr=d.get("result_repr"),
            requires_confirmation=bool(d.get("requires_confirmation", False)),
            permission_level=d.get("permission_level"),
            risk_level=d.get("risk_level"),
            raw=dict(d),
        )


def _raise_for_execute_result(result: Any) -> None:
    """``execute_python`` 結果 dict を検査し、コード失敗なら例外へ変換する。

    - ``requires_confirmation`` → :class:`ConfirmationRequiredError`
    - その他の ``success=False`` → :class:`WorkerCodeError`

    非直列化（``result_serializable=False``）の判定は値モード側で別途行う
    （detailed モードでは raise しないため、ここには含めない）。
    ``success`` が True、または dict でない戻り値は no-op。
    """
    if not isinstance(result, dict) or result.get("success", True):
        return
    if result.get("requires_confirmation"):
        raise ConfirmationRequiredError(result.get("risk_level"))
    raise WorkerCodeError(
        result.get("error") or result.get("message"),
        result.get("traceback"),
        stdout=result.get("stdout"),
        stderr=result.get("stderr"),
    )


def _with_wait(params: dict[str, Any], wait: bool) -> dict[str, Any]:
    """``wait=False`` のときだけ params に ``wait`` を足す（#21）。

    既定の呼び出しは今までと同じ形のまま送る（``wait`` を知らない古い plugin でも、
    記録された操作の形でも、変わらないように）。
    """
    return params if wait else {**params, "wait": False}


def _in_any_window(selector: dict[str, Any]) -> dict[str, Any]:
    """探す窓を書いていない selector を、見えている窓の全部から探す形にする。"""
    chain = selector.get("_scope_chain") or []
    outermost = chain[0] if chain else selector
    if "scope" in outermost or "root_object_name" in outermost:
        return selector
    if chain:
        return {**selector, "_scope_chain": [{**outermost, "scope": "any"}, *chain[1:]]}
    return {**selector, "scope": "any"}


def _absolute_path(path: str) -> str:
    """QGIS に渡す保存先。相対パスは、pytest の作業フォルダからの絶対パスにする。

    QGIS の作業フォルダは pytest と違うので、QGIS は相対パスを断る。別の OS の QGIS に
    つないでいることもある（WSL の pytest から Windows の QGIS など）ので、どちらかの OS で
    絶対パスなら、そのまま渡す。
    """
    if PureWindowsPath(path).is_absolute() or PurePosixPath(path).is_absolute():
        return path
    return os.path.abspath(path)


# QGIS が答えられない状態だったことを示すエラー。文字列なのは、Hub のほうが新しいと、
# この版の ErrorCode に無いコードも来るため
_QGIS_NOT_ANSWERING = frozenset(
    {"instance_timeout", "instance_lost", "instance_disconnected", "instance_not_found"}
)


def _may_still_answer(exc: BaseException) -> bool:
    """この失敗のあとも、QGIS に次のコマンドを頼んでよいか。

    時間切れ・切断のあとに頼むと、また同じだけ待つ。Ctrl+C（KeyboardInterrupt）の
    あとは、すぐに止まる。
    """
    if isinstance(exc, RequestError):
        return error_code_value(exc.code) not in _QGIS_NOT_ANSWERING
    return isinstance(exc, Exception) and not isinstance(
        exc, (NotConnectedError, OSError, TimeoutError, asyncio.TimeoutError)
    )


# `wait_for_ready` の probe で「まだ経路が通っていない」とみなすエラー。
# これ以外（コマンド不明なども含む）は Worker が応答した証拠なので ready 扱い。
_NOT_ROUTED_YET = (
    ErrorCode.INSTANCE_NOT_FOUND,
    ErrorCode.INSTANCE_DISCONNECTED,
    "instance_lost",  # 確かめている間に QGIS が切れた（新しい Hub だけが返す）
    ErrorCode.INSTANCE_TIMEOUT,
)


# 使えるかを確かめる問い合わせ（wait_for_ready）の答えを待つ、最短の秒数
_PROBE_ANSWER_S = 1.0

# つないだままの接続が切れていないかを見る間、ループを動かす秒数
_NOTICE_CLOSED_S = 0.05


def _close_loop(loop: asyncio.AbstractEventLoop) -> None:
    """event loop を、残ったタスクを止めてから閉じる（Ctrl+C で途中のこともある）。"""
    try:
        tasks = asyncio.all_tasks(loop)
        for task in tasks:
            task.cancel()
        if tasks:
            loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
    finally:
        loop.close()


class E2EAutomationClient:
    """AutomationClient の pytest 向け同期ラッパ。

    内部で `asyncio.new_event_loop()` を 1 つ持ち、接続・close・call の全てを
    同じループ上で完結させる。fixture の session scope と相性が良い（接続を
    切らずに複数テスト間で再利用できる）。
    """

    def __init__(
        self,
        *,
        hub_file: str | os.PathLike[str] | None = None,
        address: str | None = None,
        origin: str = "http://localhost",
    ) -> None:
        self._origin = origin
        # Hub のアドレスと挨拶の token を読む Hub ファイル。省略時は
        # QPUPPETEER_HUB_FILE、それも無ければ既定の場所（qgis_puppeteer.hub_file）
        self._hub_file = hub_file
        # Hub ファイルの addresses の代わりにつなぐ宛先（token と TLS の指紋は
        # ファイルから。pytest の --qgis-hub-address）
        self._address = address
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client: AutomationClient | None = None
        # use_instance() で sticky に設定するデフォルト instance。``call(...)`` の
        # `instance=None` 時にこちらが使われる。multi-instance テスト
        # （`spawn_qgis()` 併用 / `@pytest.mark.fresh_qgis` 等）で routing 制御に使う。
        self._default_instance: str | None = None
        # ADR-0002 §13 / B5a: 各 ``call(...)`` を timeline に記録する recorder。
        # session fixture が test 開始前に attach、failure 時に jsonl で dump する。
        # None なら no-op（既存テスト互換、後付け attach）。
        self._recorder: ActionRecorder | None = None
        # B5b: per-action screenshot capture 中フラグ。True の間 call() は recorder
        # への記録を **skip** する（screenshot 取得自体は qgis_screenshot を内部で
        # 呼ぶため、recorder に二重記録すると jsonl が膨らむ + 再帰条件が複雑になる）。
        self._capture_in_progress = False
        # register_dialog_handler で登録した、テストの終わりに外す handler（#40）。
        # キーは (instance, name)。persist=True のものは入れない
        self._dialog_handlers: dict[tuple[str | None, str], _DialogHandlerEntry] = {}
        self._dialog_handler_count = 0

    # ------------------------------------------------------------
    # ライフサイクル
    # ------------------------------------------------------------

    def connect(self) -> None:
        """Hub に WebSocket 接続する。つながっていれば何もしない。

        失敗したら例外を出し、つなぐ前の状態に戻る。もう一度呼べばつなぎ直す。接続が
        切れていたときも、つなぎ直す。
        """
        loop, client = self._loop, self._client
        if loop is None or client is None:
            loop = asyncio.new_event_loop()
            client = AutomationClient(
                origin=self._origin,
                role=Role.AUTOMATION_CLIENT,
                hub_file=self._hub_file,
                address=self._address,
            )
        else:
            # ループは呼び出しの間しか動かない。その間に切れていたら、ここで気付く
            loop.run_until_complete(asyncio.sleep(_NOTICE_CLOSED_S))
        try:
            loop.run_until_complete(client.connect())
        except BaseException:
            self._client = self._loop = None
            _close_loop(loop)
            raise
        if client is self._client:
            return
        self._loop, self._client = loop, client
        logger.info(
            "E2EAutomationClient connected to %s (Hub qgis-puppeteer %s)",
            client.address,
            client.hub_package_version or "?",
        )

    def _hub_location(self) -> str:
        """エラーに出す Hub の場所：つないだアドレス、まだなら Hub ファイル。"""
        if self._client is not None and self._client.address is not None:
            return f"{self._client.address} ({self.hub_file})"
        return str(self.hub_file)

    @property
    def hub_file(self) -> Path:
        """挨拶の token を読む Hub ファイル（省略時に実際に使うパス）。

        起こす QGIS にも同じファイルを渡す（``spawn_qgis``）。
        """
        return resolve_hub_file_path(self._hub_file)

    @property
    def hub_package_version(self) -> str | None:
        """つないでいる Hub のライブラリの版（connect 前・旧 Hub は None）。"""
        return self._client.hub_package_version if self._client is not None else None

    def close(self) -> None:
        """Hub への接続と event loop を閉じる。二重 close は安全。"""
        loop, client = self._loop, self._client
        self._client = self._loop = None
        if client is not None and loop is not None:
            try:
                loop.run_until_complete(client.close())
            except Exception:  # noqa: BLE001 - best-effort on teardown
                logger.warning("close() raised during teardown", exc_info=True)
            finally:
                _close_loop(loop)

    # ------------------------------------------------------------
    # 基本 API
    # ------------------------------------------------------------

    def list_instances(self) -> list[InstanceInfo]:
        """Hub が管理している Worker 一覧を取得する。"""
        client, loop = self._require_connected()
        return loop.run_until_complete(client.list_instances())

    def abandon_launch(self, launch_token: str) -> None:
        """この launch_token で起こした QGIS をもう待たない、と Hub に知らせる（#16）。"""
        client, loop = self._require_connected()
        loop.run_until_complete(client.abandon_launch(launch_token))

    def list_rejected(self) -> list[RejectedRegistration]:
        """Hub が断った Worker の登録を返す（#13）。旧 Hub では常に空。"""
        client, loop = self._require_connected()
        return loop.run_until_complete(client.list_rejected())

    def call(
        self,
        command: str,
        params: dict[str, Any] | None = None,
        *,
        instance: str | None = None,
        timeout_s: float | None = None,
    ) -> Any:
        """Worker コマンドを 1 つ呼ぶ同期ラッパ。

        戻り値は Worker 側 handler の result をそのまま返す（dict/list/str/None）。
        ``success: false`` の dict も例外にしない（便利メソッドは例外にする）。
        `RequestError` / `TimeoutError` 等の例外は素通しするので、pytest の
        `assert`・`pytest.raises` でそのまま拾える。

        ``instance`` 解決の優先順位:

        1. 明示的に渡された ``instance`` 引数（per-call override）
        2. ``use_instance(...)`` で設定した sticky な default
        3. ``None``（Hub の default routing に委ねる）

        ``timeout_s`` は QGIS の応答を待つ秒数（省くと 30 秒）。過ぎると
        ``RequestError``（``instance_timeout``）になり、処理は QGIS で続いている
        かもしれない。QGIS の GUI が 5 分ほど塞がると、Hub が接続を切る。
        """
        client, loop = self._require_connected()
        effective_instance = instance if instance is not None else self._default_instance
        recorder = self._recorder
        actual_params = params or {}
        options: dict[str, Any] = {"instance": effective_instance}
        if timeout_s is not None:
            options["timeout_ms"] = max(1, int(timeout_s * 1000))
        # recorder が無い、または per-action screenshot 取得中の再帰呼び出しなら
        # 記録なしの素通しパス（既存 sync API と完全互換）。
        if recorder is None or self._capture_in_progress:
            return loop.run_until_complete(client.call(command, actual_params, **options))

        # B5a: recorder attached の場合は所要時間と error を timeline に記録する。
        # `loop.run_until_complete` の周りを wrap するだけ（call 自体の semantics は不変）。
        # B5b: action 完了後に per-action screenshot を撮って record の screenshot_path に
        # 紐付ける（``recorder.screenshot_dir`` が設定されている場合のみ）。
        start = time.monotonic()
        try:
            result = loop.run_until_complete(client.call(command, actual_params, **options))
        except BaseException as exc:
            duration_ms = (time.monotonic() - start) * 1000.0
            ss_path = (
                self._capture_action_screenshot_safe(recorder, command=command)
                if _may_still_answer(exc)
                else None
            )
            recorder.record(
                command=command,
                params=actual_params,
                error=exc,
                instance=effective_instance,
                duration_ms=duration_ms,
                screenshot_path=ss_path,
            )
            raise
        else:
            duration_ms = (time.monotonic() - start) * 1000.0
            ss_path = self._capture_action_screenshot_safe(recorder, command=command)
            recorder.record(
                command=command,
                params=actual_params,
                result=result,
                instance=effective_instance,
                duration_ms=duration_ms,
                screenshot_path=ss_path,
            )
            return result

    def _capture_action_screenshot_safe(
        self, recorder: ActionRecorder, *, command: str
    ) -> str | None:
        """B5b: action 完了直後に screenshot を撮り、bundle 相対 path を返す。

        ``recorder.screenshot_dir`` が None の場合は no-op（None 返却）。
        ``command == "qgis_screenshot"`` の場合も skip する（user が明示 screenshot を
        撮ったので per-action capture は不要、ファイルが二重に出るだけ）。
        失敗は best-effort で握り潰し、warn ログだけ出す（test 本体の失敗を上書きしない）。

        返却 path は ``"screenshots/<seq>.png"`` の **bundle dir 相対 path**。
        recorder.screenshot_dir は test 中は ``_pending/`` 配下を指すが、失敗時に
        plugin 側が ``_pending/<test>`` を ``<bundle>/screenshots`` に rename するため、
        相対 path で記録しておけば成功 / 失敗どちらでも jsonl の link が壊れない。
        """
        if recorder.screenshot_dir is None:
            return None
        if command == "qgis_screenshot":
            # ユーザ自身の screenshot 呼び出しは per-action capture をスキップ
            # （重複保存になる）。record() 側は通常通り記録される。
            return None
        try:
            out_path = recorder.next_screenshot_path()
        except RuntimeError:
            # screenshot_dir が race で None に戻った等。silent skip。
            return None
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # 再帰防止フラグを立てて screenshot を撮る。flag が立っている間 call() は
        # recorder.record() を skip する。
        self._capture_in_progress = True
        try:
            self.screenshot(output_path=str(out_path))
        except QgisCommandError as e:
            # ようこそ画面が出ているあいだなど。操作のたびに起きるので、警告にしない
            logger.debug("no per-action screenshot: command=%s: %s", command, e)
            return None
        except Exception:  # noqa: BLE001 - capture failure must not mask test outcome
            logger.warning(
                "per-action screenshot failed: command=%s path=%s",
                command,
                out_path,
                exc_info=True,
            )
            return None
        finally:
            self._capture_in_progress = False
        # bundle dir 相対 path として記録（rename 後も整合する）
        return f"screenshots/{out_path.name}"

    def use_instance(self, instance_id: str | None) -> None:
        """以降の ``call(...)`` で使う default instance を設定する。

        multi-instance テスト（``spawn_qgis()`` で追加 Worker を立てる、
        ``@pytest.mark.fresh_qgis`` でテスト粒度の Worker 切替 等）で、
        個々の call に ``instance=`` を渡さなくても routing が固定される。

        ``None`` を渡すと sticky 設定をクリアし、Hub の default routing に戻る。

        Args:
            instance_id: target Worker の identifier、または ``None``。

        Examples:
            >>> with spawn_qgis(...) as worker:
            ...     client.use_instance(worker.instance_id)
            ...     client.execute_python("...")  # → fresh worker に行く
            >>> client.use_instance(None)  # 元に戻す
        """
        self._default_instance = instance_id

    def get_default_instance(self) -> str | None:
        """現在の sticky default instance を返す（``use_instance`` の getter）。

        テストで一時的に default を退避・復元するときに使う。
        """
        return self._default_instance

    # ------------------------------------------------------------
    # ADR-0002 §13 / §15: action recorder + step
    # ------------------------------------------------------------

    def set_recorder(self, recorder: ActionRecorder | None) -> None:
        """各 ``call(...)`` の timeline を蓄積する recorder を attach / detach する。

        recorder が attach された状態で ``call(...)`` を呼ぶと、所要時間 / params /
        result（または error）が ``ActionRecord`` として recorder に蓄えられる。
        テスト失敗時に ``recorder.dump_jsonl(...)`` で diagnostic bundle に書き出す
        ことを想定（plugin 側 fixture が制御）。

        ``None`` を渡すと記録を停止する。これは ``call(...)`` の semantics を変えない
        no-op パスに切り替えるだけで、既存の sync API は完全互換。

        Args:
            recorder: 既存 ``ActionRecorder`` または ``None``。
        """
        self._recorder = recorder

    def get_recorder(self) -> ActionRecorder | None:
        """attach 済み recorder を返す（無い場合は None）。テストや diag dump で使う。"""
        return self._recorder

    @contextmanager
    def unrecorded(self) -> Iterator[None]:
        """この中の ``call(...)`` を timeline に記録しない（操作後のスクリーンショットも撮らない）。

        QGIS を閉じるなど、テストの操作ではない呼び出し用。失敗の後に session の
        QGIS を起こし直すと、閉じる依頼が次のテストの記録に入り、閉じかけの
        QGIS を撮ろうとして失敗していた（#11）。
        """
        recorder = self._recorder
        self._recorder = None
        try:
            yield
        finally:
            self._recorder = recorder

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        """論理ステップを recorder の step stack に push し、ネスト構造を timeline に残す。

        recorder が attach されていない（None）場合は **真の no-op**。step 自体は
        失敗しないので、test を書く側は recorder の有無を意識せず常に step を使える。

        Args:
            name: ステップ名（例: "ログイン"、"feature 検索"）。

        Examples:
            >>> with qgis.step("ログイン"):
            ...     qgis.locator({"object_name": "username"}).fill("alice")
            ...     qgis.locator({"object_name": "login_btn"}).click()
        """
        recorder = self._recorder
        if recorder is None:
            yield
            return
        with recorder.step(name):
            yield

    # ------------------------------------------------------------
    # 便利メソッド（基本セット）
    # ------------------------------------------------------------

    def list_layers(self, *, instance: str | None = None) -> Any:
        """`qgis_list_layers` を呼ぶ。戻り値は Worker 側 handler 形式に依存。

        Raises:
            QgisCommandError: 一覧を作れなかった。
        """
        return _checked("qgis_list_layers", self.call("qgis_list_layers", {}, instance=instance))

    def wait_for_worker(
        self,
        *,
        timeout_s: float = 30.0,
        poll_interval_s: float = 0.25,
    ) -> str:
        """Worker が 1 つ以上 Hub に register するまで待つ。

        QGIS subprocess を起動した直後は Worker が register するまで数秒〜
        十数秒かかるので、`list_instances` を poll する。既定 30 秒タイムアウト。
        Hub 上で ``unresponsive``（register 後に GUI スレッドが塞がっている）
        なものは「まだ使えない」ので数えない。

        Returns:
            先頭 Worker の `instance_id`（単一 Worker 想定）。
        """
        last_count = -1
        for _ in Deadline(timeout_s).polls(poll_interval_s):
            instances = [i for i in self.list_instances() if i.state == "active"]
            if instances:
                logger.info(
                    "Worker ready: instance_id=%s (label=%s)",
                    instances[0].instance_id,
                    instances[0].label,
                )
                return instances[0].instance_id
            if last_count != 0:
                logger.debug("Waiting for Worker to register...")
                last_count = 0
        raise TimeoutError(
            f"No QGIS Worker registered to Hub within {timeout_s}s (hub={self._hub_location()})"
        )

    # ------------------------------------------------------------
    # 便利メソッド（Worker コマンド薄ラッパ）
    # ------------------------------------------------------------

    def wait_for_ready(
        self,
        selector: str | None = None,
        *,
        timeout_s: float = 60.0,
        poll_interval_s: float = 0.25,
        require_project: bool = False,
        probe_command: str = "qgis_get_canvas_extent",
        on_poll: Callable[[], None] | None = None,
    ) -> str:
        """Worker が **呼び出しを処理できる** 状態になるまで待ち、instance_id を返す。

        `wait_for_worker` は「register 済みの active が居る」までしか見ない。
        register 直後の QGIS はプロジェクト読み込みで GUI スレッドが塞がって
        いることがあり、そこへ投げた最初のコマンドは空くまで返らない（実測では
        一覧に載ってから全レイヤが揃うまで 20 秒の開きがあった）。ここでは
        2 段で確認する:

        1. ``state == "active"`` の instance が selector に一致する
        2. その instance に軽い read-only コマンドを投げて応答が返る
           （= GUI スレッドが空いている）

        2 の往復は GUI が塞がっていれば空くまで返らないので、それ自体が
        readiness の観測になる。重いプロジェクトでは ``timeout_s``（fixture
        経由なら ini の ``qgis_startup_timeout``）を伸ばすこと。

        Args:
            selector: ``launch_token`` / ``@label`` / ``label`` / ``instance_id`` /
                プロジェクト名。None なら active の先頭（単一 Worker 想定で、
                `wait_for_worker` と同じ挙動）。
            require_project: プロジェクトの読み込み完了（``project`` が入る）まで
                待つ。レイヤを触るテスト向け。プロジェクトを開かない QGIS では
                永久に満たされないので付けないこと。
            probe_command: 往復に使う read-only コマンド。
            on_poll: まだ使える状態でないと分かるたびに、次を待つ前に呼ぶ。例外を
                上げると待つのをやめ、その例外がそのまま出る。待っている Worker が
                来ないと分かったとき（起こしたプロセスが失敗して終わった、など）に、
                ``timeout_s`` を待たずに打ち切るのに使う。

        Raises:
            TimeoutError: ``timeout_s`` 以内に使える状態にならなかった。
            RegistrationRejectedError: selector が launch_token で、その Worker の
                登録を Hub が断った（理由と QGIS の pid は ``rejection`` に入る）。
        """
        client, loop = self._require_connected()
        deadline = Deadline(timeout_s)
        seen: list[InstanceInfo] = []
        for _ in deadline.polls(poll_interval_s):
            seen = self.list_instances()
            candidates = [i for i in seen if i.state == "active"]
            if require_project:
                candidates = [i for i in candidates if i.project]
            if selector is None:
                candidate = candidates[0] if candidates else None
            else:
                matched = select_by_selector(selector, candidates)
                candidate = matched[0] if len(matched) == 1 else None
                if candidate is None:
                    # 断られた Worker はつなぎ直さないので、待っても来ない（#13）
                    rejection = find_rejection(selector, self.list_rejected())
                    if rejection is not None:
                        raise RegistrationRejectedError(rejection)

            if candidate is not None:
                try:
                    loop.run_until_complete(
                        client.call(
                            probe_command,
                            {},
                            instance=candidate.instance_id,
                            timeout_ms=int(deadline.to_answer(at_least=_PROBE_ANSWER_S) * 1000),
                        )
                    )
                    routed = True
                except RequestError as e:
                    # Worker が応答したなら（コマンド不明でも）経路は通っている。
                    # 経路そのものの失敗だけ「まだ」とみなして待ち直す。
                    routed = e.code not in _NOT_ROUTED_YET
                except (TimeoutError, asyncio.TimeoutError):
                    break
                if routed:
                    logger.info(
                        "Worker ready: instance_id=%s (label=%s, project=%r)",
                        candidate.instance_id,
                        candidate.label,
                        candidate.project,
                    )
                    return candidate.instance_id

            if on_poll is not None:
                on_poll()

        raise TimeoutError(
            f"No QGIS Worker became usable within {timeout_s}s (hub={self._hub_location()}"
            + (f", selector={selector!r}" if selector is not None else "")
            + (", require_project=True" if require_project else "")
            + "); last seen: "
            + repr([(i.label, i.state, i.project) for i in seen])
        )

    def execute_python(
        self, code: str, *, instance: str | None = None, timeout_s: float | None = None
    ) -> Any:
        """`qgis_execute_python` を呼び、コードが捕捉した **値** を返す。

        値を返したいときは Worker 側コードで **``_result`` に代入** する（明示
        規約。式の自動評価のような構文依存の魔法は持たない）::

            n = qgis.execute_python("_result = len(QgsProject.instance().mapLayers())")
            assert n == 0

        ``_result`` を代入しなければ ``None``（＝副作用専用呼び出し）。値は JSON
        直列化可能なら型を保って返る（int / str / list / dict / bool / None）。

        **fail-fast**（テストが silent に誤らないよう、失敗は必ず例外にする）:

        - コード内で例外 → :class:`WorkerCodeError`（真因の traceback が載る）
        - ``_result`` が JSON 直列化不可（QGIS layer 等）→
          :class:`NonSerializableResultError`（Worker 側で素データへ変換せよ）
        - confirm ゲート（信頼モード未設定）→ :class:`ConfirmationRequiredError`

        stdout / stderr や成否そのものを検査したい場合は
        :meth:`execute_python_detailed` を使う（そちらはコード失敗で raise しない）。

        Args:
            code: 実行する Python コード。値は ``_result`` に代入する。
            instance: 対象 instance selector（未指定は sticky / Hub default）。
            timeout_s: 終わるのを待つ秒数（省くと 30 秒。:meth:`call` と同じ）。

        Returns:
            ``_result`` の値（JSON 直列化可能な型）。未代入なら ``None``。

        Raises:
            WorkerCodeError: コード実行が例外で失敗。
            NonSerializableResultError: ``_result`` が JSON 直列化不可。
            ConfirmationRequiredError: confirm が必要（信頼モード未設定）。
        """
        result = self.call(
            "qgis_execute_python", {"code": code}, instance=instance, timeout_s=timeout_s
        )
        _raise_for_execute_result(result)
        if isinstance(result, dict) and result.get("result_serializable") is False:
            raise NonSerializableResultError(result.get("result_type"), result.get("result_repr"))
        return result.get("result") if isinstance(result, dict) else result

    def execute_python_detailed(
        self, code: str, *, instance: str | None = None, timeout_s: float | None = None
    ) -> ExecResult:
        """`qgis_execute_python` を呼び、:class:`ExecResult` を返す（inspection 用）。

        :meth:`execute_python` と違い **コード失敗でも raise しない**。``.success`` /
        ``.value`` / ``.result_set`` / ``.stdout`` / ``.stderr`` / ``.traceback`` /
        ``.result_serializable`` / ``.requires_confirmation`` を自分で検査する。

        stdout が欲しい、成否を分岐したい、非直列化を許容して repr を見たい、等の
        ケース向け。接続断などプロトコル層の例外（``RequestError`` 等）はそのまま
        伝播する（コードの実行結果とは別レイヤのため）。``timeout_s`` は
        :meth:`call` と同じ。
        """
        result = self.call(
            "qgis_execute_python", {"code": code}, instance=instance, timeout_s=timeout_s
        )
        return ExecResult.from_payload(result)

    def snapshot_ui(
        self,
        *,
        max_depth: int = 8,
        include_invisible: bool = False,
        include_main_window: bool = False,
        instance: str | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """`qgis_snapshot_ui` を呼ぶ。戻り値は `qgis_tools.ui.snapshot_ui` のスキーマ
        （`active_modal` / `visible_dialogs` / `active_window` / `main_window`）。
        ``timeout_s`` は :meth:`call` と同じ。
        """
        return self.call(
            "qgis_snapshot_ui",
            {
                "max_depth": max_depth,
                "include_invisible": include_invisible,
                "include_main_window": include_main_window,
            },
            instance=instance,
            timeout_s=timeout_s,
        )

    def click_widget(
        self,
        selector: dict[str, Any],
        *,
        wait: bool = True,
        kind: str = "left",
        cell: dict[str, Any] | int | None = None,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """`qgis_click_widget` を呼ぶ。selector 仕様は `qgis_tools.ui.find_widget`。

        ``wait=False`` は click を QGIS 側のイベントループに積んですぐ返す（#21）。
        押すと ``exec()`` の確認（``QMessageBox.question`` など）を出すボタン用で、
        確認には dialog handler（``action="button"``）で答える。click の中で出た
        失敗は戻り値ではなく ``get_recent_exceptions()`` に残る。

        ``kind`` は ``"left"``（既定）/ ``"double"`` / ``"right"``、``cell`` は表・
        ツリー・リストの行（``{"row": N}`` か ``{"text": セルの文字, "column": 見出し}``、
        #24。ツリーの子の行は ``{"path": ["グループ", "レイヤ"]}``、#30）。``cell``
        付きならそのセルの位置に、``kind`` が左以外なら Qt のマウスのイベントで押す。
        右クリックで開くメニューは ``wait=False`` で積み、``scope="popup"`` で項目を
        選ぶ。

        Raises:
            WidgetOperationError: 押せなかった（見つからない・無効など、#23）。
        """
        params: dict[str, Any] = {"selector": selector}
        if kind != "left":
            params["kind"] = kind
        if cell is not None:
            params["cell"] = cell
        result = self.call("qgis_click_widget", _with_wait(params, wait), instance=instance)
        _raise_for_widget_result("qgis_click_widget", result)
        return result

    def read_rows(
        self,
        selector: dict[str, Any],
        *,
        start: int = 0,
        max_rows: int | None = None,
        path: list[str | int] | None = None,
        role: str | int = "display",
        instance: str | None = None,
    ) -> dict[str, Any]:
        """表・ツリー・リストの行を、snapshot の上限なしに読む（`qgis_read_rows`、#36）。

        Worker は 1 回に 1000 行までを返すので、ここで分けて読んでつなぐ。
        ``max_rows=None`` は ``start`` から最後まで。``path`` はツリーの段（#30 と同じ形）、
        ``role`` は読む値（``"display"`` / ``"edit"`` / ``"user"`` / ``"check"`` /
        ``"tooltip"`` か Qt のロールの番号）。

        Returns:
            ``{"columns": [...], "rows": [[...]], "row_count": n, "start": start}``
            （リストは ``columns`` 無し）。

        Raises:
            WidgetOperationError: 読めなかった（見つからない・表でない・path が無いなど）。
        """
        rows: list[list[Any]] = []
        position = start
        result: dict[str, Any] = {}
        while True:
            want = None if max_rows is None else max_rows - len(rows)
            params: dict[str, Any] = {"selector": selector, "start": position, "role": role}
            if want is not None:
                params["max_rows"] = want
            if path is not None:
                params["path"] = path
            result = self.call("qgis_read_rows", params, instance=instance)
            _raise_for_widget_result("qgis_read_rows", result)
            chunk = result.get("rows") or []
            rows.extend(chunk)
            position += len(chunk)
            done = position >= int(result.get("row_count") or 0)
            if done or not chunk or (max_rows is not None and len(rows) >= max_rows):
                break
        out = {"rows": rows, "row_count": result.get("row_count"), "start": start}
        if "columns" in result:
            out["columns"] = result["columns"]
        return out

    def read_cell(
        self,
        selector: dict[str, Any],
        cell: dict[str, Any] | int,
        *,
        role: str | int = "display",
        instance: str | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """表・ツリー・リストの 1 つのセルを読む（``qgis_read_rows`` の ``cell``）。

        ``cell`` の形は :meth:`click_widget` と同じ。``role="check"`` でチェックの状態
        （``"checked"`` / ``"unchecked"`` / ``"partial"``、チェックの無いセルは None）。
        ``timeout_s`` は :meth:`call` と同じ。

        Returns:
            ``{"cell": {"row", "column", "path"}, "value": 値}``。

        Raises:
            WidgetOperationError: 読めなかった（見つからない・行が無いなど）。
        """
        params = {"selector": selector, "cell": cell, "role": role}
        result = self.call("qgis_read_rows", params, instance=instance, timeout_s=timeout_s)
        _raise_for_widget_result("qgis_read_rows", result)
        return result

    def close_widget(
        self,
        selector: dict[str, Any],
        *,
        wait: bool = True,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """`qgis_close_widget` を呼ぶ。selector の widget の窓を × と同じく閉じる（#34）。

        ``closeEvent`` が走る。閉じるのを断った窓は ``closed: False``。閉じるときに
        確認を ``exec()`` で出す窓は ``wait=False`` にして、確認には dialog handler か
        Locator で答える。

        Raises:
            WidgetOperationError: 閉じられなかった（見つからない・メインウィンドウなど）。
        """
        result = self.call(
            "qgis_close_widget", _with_wait({"selector": selector}, wait), instance=instance
        )
        _raise_for_widget_result("qgis_close_widget", result)
        return result

    def fill(
        self,
        selector: dict[str, Any],
        value: Any,
        *,
        wait: bool = True,
        verify: bool = True,
        commit: bool = True,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """`qgis_fill` を呼ぶ：人と同じく入力欄に打ち、欄を離れる（ADR-0007 D1・D4）。

        入力欄・スピンボックス・日付・時刻・``QgsFileWidget`` が相手。ほかの部品は
        ``wrong_method``。``wait`` / ``verify`` と戻り値は :meth:`set_value` と同じ。
        ``commit=False`` は欄に残る（離れるには :meth:`blur`）。
        通常は待ってくれる ``Locator.fill`` を使う。

        Raises:
            WidgetOperationError: 入れられなかった（途中の入力は ``input_not_acceptable``、
                人には打てない値は ``no_user_path``）、または入った値が違った（#23）。
        """
        return self._value_operation(
            "qgis_fill", selector, value, wait, verify, None, instance, commit=commit
        )

    def blur(self, selector: dict[str, Any], *, instance: str | None = None) -> dict[str, Any]:
        """`qgis_blur` を呼ぶ：欄を離れる（``fill(commit=False)`` のあと）。

        フォーカスがその部品の中に無ければ何もしない（``left: False``）。

        Raises:
            WidgetOperationError: 途中の入力で確定しなかった（``input_not_acceptable``）など。
        """
        result = self.call("qgis_blur", {"selector": selector}, instance=instance)
        _raise_for_widget_result("qgis_blur", result)
        return result

    def select(
        self,
        selector: dict[str, Any],
        value: Any,
        *,
        wait: bool = True,
        verify: bool = True,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """`qgis_select` を呼ぶ：コンボの項目・タブ・行を選ぶ（人の操作の段）。

        Raises:
            WidgetOperationError: 選べなかった（候補に無い、合わない部品など）。
        """
        return self._value_operation("qgis_select", selector, value, wait, verify, None, instance)

    def check(
        self,
        selector: dict[str, Any],
        *,
        wait: bool = True,
        verify: bool = True,
        cell: dict[str, Any] | int | None = None,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """`qgis_check` を呼ぶ：チェックを付ける。``cell`` なら表・ツリー・リストのその行。

        Raises:
            WidgetOperationError: 付けられなかった。
        """
        return self._value_operation("qgis_check", selector, None, wait, verify, cell, instance)

    def uncheck(
        self,
        selector: dict[str, Any],
        *,
        wait: bool = True,
        verify: bool = True,
        cell: dict[str, Any] | int | None = None,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """`qgis_uncheck` を呼ぶ：チェックを外す。``cell`` は :meth:`check` と同じ。

        Raises:
            WidgetOperationError: 外せなかった（グループの中で排他のラジオボタンなど）。
        """
        return self._value_operation("qgis_uncheck", selector, None, wait, verify, cell, instance)

    def set_value(
        self,
        selector: dict[str, Any],
        value: Any,
        *,
        wait: bool = True,
        verify: bool = True,
        cell: dict[str, Any] | int | None = None,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """`qgis_set_value` を呼ぶ：プログラムから値を入れる（状況作りの段。前提を作るとき専用）。

        部品の setter を呼ぶので、人の操作の合図は出ず、アプリは人が操作したときのようには
        反応しない。見えるか・モーダルに覆われているかは確かめない。

        入れたあとの値は ``value_after`` に返る。頼んだ値と違えば（Qt が黙って
        丸めた・切り詰めた・無視した）失敗になる（#23）。``verify=False`` で
        比べない。

        ``wait=False`` は値を入れる処理を積んですぐ返す（#21）。値の変更に結ばれた
        処理が ``exec()`` の確認を出す場合用。``prior_value`` は積む前の値。入れる前に
        分かる失敗（範囲外の番号など）だけが例外になり、入れたあとの失敗は
        ``get_recent_exceptions()`` に残る。

        ``cell`` 付きなら、表・ツリー・リストのその行のチェックを付け外す（``value`` は
        真偽値。``cell`` の形は :meth:`click_widget` と同じ）。値は ``"checked"`` /
        ``"unchecked"`` / ``"partial"`` で返る。

        Raises:
            WidgetOperationError: 入れられなかった、または入った値が違った（#23）。
        """
        return self._value_operation(
            "qgis_set_value", selector, value, wait, verify, cell, instance
        )

    def _value_operation(
        self,
        command: str,
        selector: dict[str, Any],
        value: Any,
        wait: bool,
        verify: bool,
        cell: dict[str, Any] | int | None,
        instance: str | None,
        *,
        commit: bool = True,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"selector": selector}
        if command not in ("qgis_check", "qgis_uncheck"):
            params["value"] = value
        if not verify:
            params["verify"] = False
        if not commit:
            params["commit"] = False
        if cell is not None:
            params["cell"] = cell
        result = self.call(command, _with_wait(params, wait), instance=instance)
        _raise_for_widget_result(command, result)
        return result

    def screenshot(
        self,
        *,
        output_path: str | None = None,
        width: int | None = None,
        height: int | None = None,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """`qgis_screenshot` を呼ぶ：マップキャンバスに今映っている画像を保存する。

        写るのはキャンバスだけ。サイズはキャンバス次第で、`width` / `height` は
        キャンバスの無い headless のときだけ効く。戻り値の ``width`` /
        ``height`` は保存した画像の実サイズ。画像を比べるなら `render_map()`
        を使う。`None` の引数は省略して送る。まだ何も描いていないキャンバスは
        背景色だけの画像になる。ようこそ画面が出ているあいだ（プロジェクトも
        レイヤも開いていない）は撮れない。`output_path` は ``.png``。相対パスは
        pytest の作業フォルダから数え、既にあるファイルは上書きする。

        地図が描き終わるまで最大 10 秒待つ。終わらなければ途中の画像を保存し、戻り値の
        ``complete`` が False になり、``warning`` が付く。

        Raises:
            QgisCommandError: 撮れなかった、または保存できなかった。
        """
        params: dict[str, Any] = {"overwrite": True}
        if output_path is not None:
            params["output_path"] = _absolute_path(output_path)
        if width is not None:
            params["width"] = width
        if height is not None:
            params["height"] = height
        return _checked("qgis_screenshot", self.call("qgis_screenshot", params, instance=instance))

    def render_map(
        self,
        *,
        output_path: str | None = None,
        extent: tuple[float, float, float, float] | list[float] | None = None,
        crs: str | None = None,
        width: int | None = None,
        height: int | None = None,
        dpi: float | None = None,
        layers: list[str] | None = None,
        background_color: str | None = None,
        antialiasing: bool = True,
        draw_labels: bool = True,
        draw_selection: bool = True,
        instance: str | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """`qgis_render_map` を呼ぶ：条件を固定して地図を PNG に描画する。

        `screenshot()` と違い、キャンバスの大きさや画面の表示スケールに左右され
        ないので、画像スナップショットの比較に使える。`extent` は `crs` の座標で
        ``(xmin, ymin, xmax, ymax)``。出力の縦横比に合わせて広げられ、実際に描いた
        範囲は戻り値の ``extent`` に入る。`None` の引数は送らない（Worker 側の
        既定：キャンバスの範囲・CRS・表示中レイヤ、800 x 600、96 dpi）。

        戻り値の ``render_errors`` にはレイヤごとの描画エラー、``skipped_layers`` には
        描かれなかったレイヤと理由（壊れている・縮尺の範囲外 など）が入る。画像だけ
        比べていると見逃すので、どちらも空であることを確かめるとよい。

        `output_path` は ``.png``。相対パスは pytest の作業フォルダから数え、既にある
        ファイルは上書きする。描くのに 30 秒を超えそうなら ``timeout_s`` を延ばす
        （:meth:`call` と同じ）。

        Raises:
            QgisCommandError: 描けなかった（知らない CRS など）、または保存できなかった。
        """
        params: dict[str, Any] = {
            "antialiasing": antialiasing,
            "draw_labels": draw_labels,
            "draw_selection": draw_selection,
            "overwrite": True,
        }
        optional = {
            "output_path": None if output_path is None else _absolute_path(output_path),
            "extent": list(extent) if extent is not None else None,
            "crs": crs,
            "width": width,
            "height": height,
            "dpi": dpi,
            "layers": layers,
            "background_color": background_color,
        }
        params.update({k: v for k, v in optional.items() if v is not None})
        return _checked(
            "qgis_render_map",
            self.call("qgis_render_map", params, instance=instance, timeout_s=timeout_s),
        )

    def get_canvas_extent(self, *, instance: str | None = None) -> dict[str, Any]:
        """`qgis_get_canvas_extent` を呼ぶ。

        Raises:
            QgisCommandError: 読めなかった（キャンバスが無い、など）。
        """
        return _checked(
            "qgis_get_canvas_extent", self.call("qgis_get_canvas_extent", {}, instance=instance)
        )

    def set_canvas_extent(
        self,
        xmin: float,
        ymin: float,
        xmax: float,
        ymax: float,
        *,
        wait: bool = True,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """`qgis_set_canvas_extent` を呼ぶ。``wait`` は `click_widget` と同じ（#21）。

        座標は地図の CRS（結果の ``crs``）。結果の ``extent`` は変えたあとに読み直した
        範囲（キャンバスの縦横比に合わせて広がる。``wait=False`` では無い）、
        ``requested_extent`` は頼んだ範囲。

        Raises:
            QgisCommandError: 変えられなかった（キャンバスが無い、など）。
        """
        result = self.call(
            "qgis_set_canvas_extent",
            _with_wait({"xmin": xmin, "ymin": ymin, "xmax": xmax, "ymax": ymax}, wait),
            instance=instance,
        )
        return _checked("qgis_set_canvas_extent", result)

    def get_selected_features(
        self,
        layer_name: str,
        *,
        limit: int = 100,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """`qgis_get_selected_features` を呼ぶ。

        Raises:
            QgisCommandError: レイヤが無い、ベクタレイヤでない、など。
        """
        result = self.call(
            "qgis_get_selected_features",
            {"layer_name": layer_name, "limit": limit},
            instance=instance,
        )
        return _checked("qgis_get_selected_features", result)

    # ------------------------------------------------------------
    # test.* namespace（ADR-0002 Roadmap "Worker test handler 追加"）
    # 利用するには Worker 側で QPUPPETEER_ALLOW_TEST_HANDLERS=1 が立っている必要がある。
    # ------------------------------------------------------------

    def signal_spy_start(
        self,
        selector: dict[str, Any],
        signal_name: str,
        *,
        max_emissions: int | None = None,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """``test.signal_spy_start``: widget の signal に spy を attach する。

        Returns:
            ``{spy_id, matched, diagnostics}``。``matched=False`` のときは widget
            解決に失敗（``diagnostics`` に reason / candidates）、``spy_id=-1``。

        Raises:
            QgisCommandError: selector の書き間違い（``invalid_selector``）。
        """
        params: dict[str, Any] = {"selector": selector, "signal": signal_name}
        if max_emissions is not None:
            params["max_emissions"] = int(max_emissions)
        return _checked(
            "test.signal_spy_start",
            self.call("test.signal_spy_start", params, instance=instance),
        )

    def signal_spy_get_emissions(
        self,
        spy_id: int,
        *,
        since_index: int = 0,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """``test.signal_spy_get_emissions``: 蓄積された emissions を取得。

        ``since_index`` に前回の ``next_index`` を渡すと、それ以降の差分のみを取れる。
        ``count`` は発火の回数で、``max_emissions`` を超えて捨てた分（``dropped``）も入る。

        Raises:
            QgisCommandError: その spy が無い（``spy_not_found``。止めた、または widget が
                見つからず始まっていない）。
        """
        result = self.call(
            "test.signal_spy_get_emissions",
            {"spy_id": int(spy_id), "since_index": int(since_index)},
            instance=instance,
        )
        return _found_spy("test.signal_spy_get_emissions", spy_id, result)

    def signal_spy_count(
        self,
        spy_id: int,
        *,
        instance: str | None = None,
    ) -> int:
        """``test.signal_spy_count``: 発火の回数だけを軽量に取得する（捨てた分も入る）。

        Raises:
            QgisCommandError: その spy が無い（:meth:`signal_spy_get_emissions` と同じ）。
        """
        result = self.call(
            "test.signal_spy_count",
            {"spy_id": int(spy_id)},
            instance=instance,
        )
        return int(_found_spy("test.signal_spy_count", spy_id, result)["count"])

    def signal_spy_stop(
        self,
        spy_id: int,
        *,
        instance: str | None = None,
    ) -> bool:
        """``test.signal_spy_stop``: spy を解除して registry から外す。

        Returns:
            ``True`` if removed, ``False`` if spy_id was unknown.
        """
        result = self.call(
            "test.signal_spy_stop",
            {"spy_id": int(spy_id)},
            instance=instance,
        )
        return bool(result.get("ok", False)) if isinstance(result, dict) else False

    def wait_for_signal(
        self,
        selector: dict[str, Any],
        signal_name: str,
        *,
        timeout_ms: int = 5000,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """``test.wait_for_signal``: signal が emit するまで blocking 待機。

        Returns:
            ``{fired, args, timed_out, matched, diagnostics?}``。``matched=False``
            なら widget 解決失敗、``timed_out=True`` なら timeout、``fired=True``
            なら captured ``args`` が JSON safe なリストで入る。

        Raises:
            QgisCommandError: selector の書き間違い（``invalid_selector``）。
        """
        # QGIS の中で timeout_ms だけ待つので、応答はそれに、ふつうの呼び出しの分を足して待つ
        result = self.call(
            "test.wait_for_signal",
            {
                "selector": selector,
                "signal": signal_name,
                "timeout_ms": int(timeout_ms),
            },
            instance=instance,
            timeout_s=int(timeout_ms) / 1000 + DEFAULT_REQUEST_TIMEOUT_SECONDS,
        )
        return _checked("test.wait_for_signal", result)

    def get_recent_exceptions(
        self,
        *,
        limit: int | None = None,
        instance: str | None = None,
    ) -> list[dict[str, Any]]:
        """Worker 側 ``sys.excepthook`` リングバッファに溜まった未捕捉例外を取る。

        ADR-0002 §17 / Roadmap "Qt 未捕捉例外 → fail 連動" のクライアント側 API。
        plugin の auto-fail 機構（既定 ON）が利用するが、test 内から手動で照会
        しても良い。

        Returns:
            list of dict （古い順）。各レコードは ``ts`` / ``type`` / ``message``
            / ``traceback`` / ``thread``。
        """
        params: dict[str, Any] = {}
        if limit is not None:
            params["limit"] = int(limit)
        result = self.call("qgis_get_recent_exceptions", params, instance=instance)
        excs = result.get("exceptions") if isinstance(result, dict) else None
        return list(excs) if isinstance(excs, list) else []

    def get_recent_messages(
        self,
        *,
        min_level: str | None = None,
        tags: list[str] | None = None,
        sources: list[str] | None = None,
        after_seq: int | None = None,
        limit: int | None = None,
        instance: str | None = None,
    ) -> list[dict[str, Any]]:
        """Worker が記録した QgsMessageLog のメッセージを古い順に取る（#5）。

        例外を捕まえてログに流すプラグインの失敗は ``get_recent_exceptions()`` に
        出ない。こちらで拾う。メッセージバーに出たものも ``source="message_bar"``
        で入る。

        Args:
            min_level: ``"info"`` / ``"warning"`` / ``"critical"``。これ以上の重さだけ。
            tags: このタグのどれかに一致するものだけ。
            sources: ``["log"]`` / ``["message_bar"]`` で絞る。
            after_seq: この通し番号より後だけ（各レコードの ``seq``）。
            limit: 絞り込んだ後の末尾 N 件。

        Returns:
            各レコードは ``seq`` / ``ts`` / ``level`` / ``tag`` / ``message`` /
            ``source`` / ``thread``。

        Raises:
            ValueError: 引数を Worker が受け付けなかった（不明な ``min_level`` 等）。
        """
        optional = {
            "min_level": min_level,
            "tags": tags,
            "sources": sources,
            "after_seq": after_seq,
            "limit": limit,
        }
        params = {k: v for k, v in optional.items() if v is not None}
        result = self.call("qgis_get_recent_messages", params, instance=instance)
        if isinstance(result, dict) and result.get("success") is False:
            raise ValueError(str(result.get("error")))
        messages = result.get("messages") if isinstance(result, dict) else None
        return list(messages) if isinstance(messages, list) else []

    def clear_recent_messages(self, *, instance: str | None = None) -> None:
        """Worker のメッセージ記録を空にする（通し番号は戻らない）。"""
        self.call("qgis_clear_recent_messages", {}, instance=instance)

    def clear_recent_exceptions(self, *, instance: str | None = None) -> None:
        """Worker 側 例外バッファをクリアする（test setup でリセット用）。"""
        self.call("qgis_clear_recent_exceptions", {}, instance=instance)

    def select_features(
        self,
        layer_name: str,
        expression: str,
        *,
        wait: bool = True,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """`qgis_select_features` を呼ぶ。

        ``wait`` は `click_widget` と同じ（#21）。``wait=False`` では
        ``selected_count`` は返らない。

        Raises:
            QgisCommandError: レイヤが無い、ベクタレイヤでない、など。
        """
        result = self.call(
            "qgis_select_features",
            _with_wait({"layer_name": layer_name, "expression": expression}, wait),
            instance=instance,
        )
        return _checked("qgis_select_features", result)

    def get_layer_info(self, layer_name: str, *, instance: str | None = None) -> dict[str, Any]:
        """`qgis_get_layer_info` を呼ぶ。

        Raises:
            QgisCommandError: レイヤが無い、など。
        """
        result = self.call("qgis_get_layer_info", {"layer_name": layer_name}, instance=instance)
        return _checked("qgis_get_layer_info", result)

    # ------------------------------------------------------------
    # 確認に答える handler（#40）
    # ------------------------------------------------------------

    def register_dialog_handler(
        self,
        predicate: dict[str, Any],
        *,
        action: str = "button",
        button: str | None = None,
        once: bool = True,
        name: str | None = None,
        persist: bool = False,
        instance: str | None = None,
    ) -> str:
        """出てくる確認（モーダルの窓・ポップアップ）に自動で答える handler を登録する。

        ``qgis_register_dialog_handler`` を呼ぶ。``predicate`` はモーダルに当てる
        selector（``class`` / ``object_name`` / ``title`` / ``class_inherits`` など）。
        ``action="button"`` は ``button`` のボタンを押す（``"Yes"`` / ``"No"`` /
        ``"Ok"`` などの標準ボタン名か、ボタンの文言）。ほかに ``"accept"`` /
        ``"reject"`` / ``"close"``。``once=True`` は 1 度答えたら外れる。

        テスト中に登録したものは、``qgis`` fixture の後片付けで外す。そのとき残っていた
        ``once`` の handler（来るはずの確認が来なかった）は
        :class:`QgisUnusedDialogHandlerWarning` で知らせる。``persist=True`` の
        handler は外さない（session の fixture で登録するもの。QGIS を起こし直すと消える）。

        Returns:
            登録した名前（``name`` を省くと自動で付ける）。

        Raises:
            ValueError: QGIS 側が登録を断った（``button`` が無い、知らない ``action`` など）。
        """
        if name is None:
            self._dialog_handler_count += 1
            name = f"pytest-dialog-handler-{self._dialog_handler_count}"
        params: dict[str, Any] = {
            "name": name,
            "predicate": dict(predicate),
            "action": action,
            "once": once,
        }
        if button is not None:
            params["button"] = button
        result = self.call("qgis_register_dialog_handler", params, instance=instance)
        if not isinstance(result, dict) or result.get("success") is not True:
            raise ValueError(f"qgis_register_dialog_handler failed: {result!r}")
        key = (self._resolve_instance(instance), name)
        if persist:
            self._dialog_handlers.pop(key, None)
        else:
            self._dialog_handlers[key] = _DialogHandlerEntry(
                name=name, instance=key[0], predicate=dict(predicate), button=button, once=once
            )
        return name

    def unregister_dialog_handler(self, name: str, *, instance: str | None = None) -> bool:
        """``name`` の handler を外す。

        登録されていれば True（``once`` で使い切っていれば False）。
        """
        result = self.call("qgis_unregister_dialog_handler", {"name": name}, instance=instance)
        # 応答が無かったら記録を残す（QGIS に残っている。テストの終わりにもう一度外す）
        self._dialog_handlers.pop((self._resolve_instance(instance), name), None)
        return isinstance(result, dict) and result.get("success") is True

    def list_dialog_handlers(self, *, instance: str | None = None) -> list[dict[str, Any]]:
        """登録されている handler の一覧。

        各要素は ``name`` / ``predicate`` / ``action`` / ``once`` / ``button``。
        """
        result = self.call("qgis_list_dialog_handlers", {}, instance=instance)
        handlers = result.get("handlers") if isinstance(result, dict) else None
        return list(handlers) if isinstance(handlers, list) else []

    @contextmanager
    def dialog_handler(
        self,
        predicate: dict[str, Any],
        *,
        action: str = "button",
        button: str | None = None,
        once: bool = True,
        name: str | None = None,
        instance: str | None = None,
    ) -> Iterator[str]:
        """``with`` の間だけ handler を登録する。抜けるときに外す。

        ``once`` の handler が抜けるときまで使われなかったら（来るはずの確認が
        来なかった）、:class:`QgisUnusedDialogHandlerWarning` で知らせる。
        """
        registered = self.register_dialog_handler(
            predicate, action=action, button=button, once=once, name=name, instance=instance
        )
        entry = self._dialog_handlers.get((self._resolve_instance(instance), registered))
        try:
            yield registered
        finally:
            unused = self.unregister_dialog_handler(registered, instance=instance) and once
            if unused and entry is not None:
                warnings.warn(
                    QgisUnusedDialogHandlerWarning(_unused_message(entry, "the with block")),
                    stacklevel=3,
                )

    def _release_dialog_handlers(self, *, kept_only: bool = False) -> list[_DialogHandlerEntry]:
        """テストで登録した handler を外し、使われずに残っていた ``once`` の handler を返す。

        ``qgis`` fixture の後片付けから呼ぶ。QGIS が応答せず外せなかったものは記録に残す
        （忘れると、回復した QGIS で次のテストの確認に答える）。``kept_only`` は、その
        残したものだけを外し直す。QGIS がもう居なければ、記録だけ捨てる。
        """
        from pytest_qgis_puppeteer.spawn import was_stopped

        unused: list[_DialogHandlerEntry] = []
        not_answering: set[str | None] = set()
        for key, entry in list(self._dialog_handlers.items()):
            if kept_only and not entry.kept:
                continue
            if entry.instance is not None and was_stopped(entry.instance):
                del self._dialog_handlers[key]
                continue
            if entry.instance in not_answering:
                self._dialog_handlers[key] = replace(entry, kept=True)
                continue
            try:
                found = self.unregister_dialog_handler(entry.name, instance=entry.instance)
            except Exception as exc:  # noqa: BLE001 - 後片付け。QGIS がもう居ないこともある
                logger.warning("could not unregister dialog handler %r", entry.name, exc_info=True)
                code = error_code_value(exc.code) if isinstance(exc, RequestError) else None
                if code == "instance_not_found":
                    del self._dialog_handlers[key]
                else:
                    self._dialog_handlers[key] = replace(entry, kept=True)
                    not_answering.add(entry.instance)
                continue
            # 宛先を決めずに登録したものは、外すときの宛先と違う名前で記録していることがある
            self._dialog_handlers.pop(key, None)
            if found and entry.once and not entry.kept:
                unused.append(entry)
        return unused

    def _kept_dialog_handlers(self) -> set[str | None]:
        """外せなかった handler が残っている QGIS。"""
        return {entry.instance for entry in self._dialog_handlers.values() if entry.kept}

    def _resolve_instance(self, instance: str | None) -> str | None:
        return instance if instance is not None else self._default_instance

    def inspect_widget(
        self,
        selector: dict[str, Any],
        *,
        operation: str | None = None,
        snapshot: bool = False,
        instance: str | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """部品を 1 つ探し、今の状態と値をまとめて読む（``qgis_inspect_widget``、ADR-0009 D1）。

        待たない。ふつうは `Locator` と ``expect`` を使う。

        Args:
            operation: ``actionable`` を決める操作（``"click"`` / ``"fill"`` /
                ``"set_value"`` など。省くと ``"click"`` の条件）。Worker が操作の直前に
                確かめるのと同じ条件。
            snapshot: その部品の写し（:meth:`snapshot_ui` の 1 つ分）も ``snapshot`` に入れる。
            timeout_s: :meth:`call` と同じ。

        Returns:
            ``status``（``found`` / ``not_found`` / ``ambiguous`` / ``elsewhere``）・
            ``count``（当たった、見えている数）・``actionable``。``found`` なら ``widget``・
            ``visible``・``enabled``・``not_covered``・``editable``・``geometry`` と、部品に
            あれば ``value``・``text``・``checked``・``row_count``・``masked``。見つからない
            理由や候補は ``diagnostics``。

        Raises:
            QgisCommandError: selector の書き間違い（``error`` が ``"invalid_selector"``）。
        """
        params: dict[str, Any] = {"selector": selector}
        if operation is not None:
            params["operation"] = operation
        if snapshot:
            params["snapshot"] = True
        return _checked(
            "qgis_inspect_widget",
            self.call("qgis_inspect_widget", params, instance=instance, timeout_s=timeout_s),
        )

    def canvas_mouse(
        self,
        action: str = "click",
        point: Sequence[float] | None = None,
        *,
        points: Sequence[Sequence[float]] | None = None,
        button: str = "left",
        modifiers: Sequence[str] | None = None,
        crs: str | None = None,
        pixel: bool = False,
        steps: int | None = None,
        delta: int | None = None,
        canvas: dict[str, Any] | None = None,
        wait: bool = True,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """`qgis_canvas_mouse` を呼ぶ（#26）。ふだんは :meth:`canvas` の道具から使う。

        Raises:
            WidgetOperationError: 送れなかった（地図の外の点、キャンバスが無い、など）。
        """
        params: dict[str, Any] = {"action": action}
        if point is not None:
            params["point"] = list(point)
        if points is not None:
            params["points"] = [list(p) for p in points]
        if button != "left":
            params["button"] = button
        if modifiers:
            params["modifiers"] = list(modifiers)
        if crs is not None:
            params["crs"] = crs
        if pixel:
            params["pixel"] = True
        if steps is not None:
            params["steps"] = steps
        if delta is not None:
            params["delta"] = delta
        if canvas is not None:
            params["canvas"] = canvas
        result = self.call("qgis_canvas_mouse", _with_wait(params, wait), instance=instance)
        _raise_for_widget_result("qgis_canvas_mouse", result)
        return result

    def press_key(
        self,
        key: str | None = None,
        *,
        text: str | None = None,
        action: str = "tap",
        modifiers: Sequence[str] | None = None,
        target: str | dict[str, Any] = "canvas",
        canvas: dict[str, Any] | None = None,
        wait: bool = True,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """`qgis_press_key` を呼ぶ（#26）。ふだんは :meth:`canvas` の道具から使う。

        Raises:
            WidgetOperationError: 送れなかった（知らないキー、送り先が無い、など）。
        """
        params: dict[str, Any] = {}
        if key is not None:
            params["key"] = key
        if text is not None:
            params["text"] = text
        if action != "tap":
            params["action"] = action
        if modifiers:
            params["modifiers"] = list(modifiers)
        if target != "canvas":
            params["target"] = target
        if canvas is not None:
            params["canvas"] = canvas
        result = self.call("qgis_press_key", _with_wait(params, wait), instance=instance)
        _raise_for_widget_result("qgis_press_key", result)
        return result

    def canvas(
        self,
        selector: dict[str, Any] | None = None,
        *,
        crs: str | None = None,
        instance: str | None = None,
    ) -> Any:
        """地図のキャンバスを操作する道具 :class:`~pytest_qgis_puppeteer.canvas.Canvas`（#26）。

        ``selector`` を省くと QGIS のメインのキャンバス。ダイアログの中の小さな
        キャンバスなどは selector で指す。``crs`` を付けると、その道具に渡す座標を
        その CRS で読む（既定はキャンバスの CRS）。
        """
        from pytest_qgis_puppeteer.canvas import Canvas

        return Canvas(self, selector, crs=crs, instance=instance)

    def locator(
        self,
        selector: dict[str, Any],
        *,
        instance: str | None = None,
        default_timeout_s: float = 5.0,
        stable: bool = False,
    ) -> Any:
        """`Locator` を生成する。`selector` 仕様は `qgis_tools.ui.find_widget` と同じ。

        ``stable=True`` で auto-wait に geometry stability check を有効化する
        （ADR-0002 §8.3、アニメ中操作の吸収）。既定 False（普通 widget は最初から
        stable で、stable 待ちは追加 1 RTT を使う opt-in）。

        circular import 回避のため遅延 import している。
        """
        from pytest_qgis_puppeteer.locator import Locator

        return Locator(
            self,
            selector,
            instance=instance,
            default_timeout_s=default_timeout_s,
            stable=stable,
        )

    # ------------------------------------------------------------
    # 便利メソッド（poll ベースの待機系）
    # ------------------------------------------------------------

    def wait_for_modal(
        self,
        title_contains: str,
        *,
        timeout_s: float = 5.0,
        poll_interval_s: float = 0.25,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """`active_modal` の title に `title_contains` が部分一致するまで poll。

        Returns:
            条件を満たした時の `active_modal` 辞書（snapshot から抜き出したもの）。

        Raises:
            TimeoutError: `timeout_s` 以内にマッチする modal が現れなかった。
        """
        return self._wait_for_window(
            "modal",
            title_contains,
            f"No modal with title containing {title_contains!r} appeared",
            timeout_s=timeout_s,
            poll_interval_s=poll_interval_s,
            instance=instance,
        )

    def wait_for_modal_closed(
        self,
        *,
        timeout_s: float = 5.0,
        poll_interval_s: float = 0.25,
        instance: str | None = None,
    ) -> None:
        """`active_modal` が消えるまで poll。

        Raises:
            TimeoutError: `timeout_s` 以内に modal が閉じなかった。
        """
        self._wait_for_window(
            "modal_closed",
            None,
            "Active modal did not close",
            timeout_s=timeout_s,
            poll_interval_s=poll_interval_s,
            instance=instance,
        )

    def wait_for_popup(
        self,
        title_contains: str | None = None,
        *,
        timeout_s: float = 5.0,
        poll_interval_s: float = 0.25,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """ポップアップ（`QMenu.exec()` のメニューなど）が出るまで poll（#27）。

        `title_contains` を付ければ、題名にそれを含むポップアップが出るまで待つ
        （メニューなら `QMenu.title()`）。メニュー付きのボタンを `click(wait=False)`
        で押したあと、項目を `scope="popup"` で選ぶ前に使う。

        Returns:
            条件を満たした時の `active_popup` 辞書（メニューなら `menu_items` 付き）。

        Raises:
            TimeoutError: `timeout_s` 以内にマッチするポップアップが現れなかった。
        """
        what = "" if title_contains is None else f" with title containing {title_contains!r}"
        # 題名の & を除いても比べる（"&Layer" を "Layer" で待てる）
        return self._wait_for_window(
            "popup",
            title_contains,
            f"No popup{what} appeared",
            timeout_s=timeout_s,
            poll_interval_s=poll_interval_s,
            instance=instance,
        )

    def wait_for_popup_closed(
        self,
        *,
        timeout_s: float = 5.0,
        poll_interval_s: float = 0.25,
        instance: str | None = None,
    ) -> None:
        """ポップアップが閉じるまで poll（#27）。

        Raises:
            TimeoutError: `timeout_s` 以内にポップアップが閉じなかった。
        """
        self._wait_for_window(
            "popup_closed",
            None,
            "Active popup did not close",
            timeout_s=timeout_s,
            poll_interval_s=poll_interval_s,
            instance=instance,
        )

    def _wait_for_window(
        self,
        until: str,
        title_contains: str | None,
        failure: str,
        *,
        timeout_s: float,
        poll_interval_s: float,
        instance: str | None,
    ) -> dict[str, Any]:
        """モーダル・ポップアップが ``until`` になるまで待ち、その窓を返す（閉じたなら空）。"""
        deadline = Deadline(timeout_s)
        for _ in deadline.polls(poll_interval_s):
            snap = self._answer(
                lambda wait: self.snapshot_ui(instance=instance, timeout_s=wait), deadline, failure
            )
            window = read_window(until, snap)
            if evaluate_window(until, window, title_contains):
                return window or {}
        raise TimeoutError(f"{failure} within {timeout_s}s")

    @staticmethod
    def _answer(call: Callable[[float], Any], deadline: Deadline, failure: str) -> Any:
        """待っている間の問い合わせ。QGIS が期限まで答えなければ TimeoutError。"""
        try:
            return ask(call, deadline)
        except NoAnswerError as exc:
            raise TimeoutError(f"{failure}: {exc}") from exc

    def wait_for_widget(
        self,
        selector: dict[str, Any],
        *,
        visible: bool = True,
        timeout_s: float = 5.0,
        poll_interval_s: float = 0.25,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """selector に一致するウィジェットが指定の可視状態になるまで poll。

        ``scope`` も ``root_object_name`` も書かなければ、見えている窓の全部から探す
        （``Locator`` は、前に出ている窓だけを探す）。

        Args:
            visible: True なら可視で見つかるまで待つ。False なら非表示
                または非存在になるまで待つ。

        Returns:
            見つけたウィジェットの写し（:meth:`snapshot_ui` の 1 つ分と同じ形）。
            ``visible=False`` なら空の dict。

        Raises:
            InvalidSelectorError: selector の書き間違い。
            SelectorAmbiguousError: ``timeout_s`` たっても、複数に当たったままだった。
            TimeoutError: 条件成立前に `timeout_s` を超えた。
        """
        check_selector(selector)
        wanted = _in_any_window(selector)
        deadline = Deadline(timeout_s)
        failure = f"Widget matching {selector!r} did not reach visible={visible}"
        state: dict[str, Any] = {}
        for _ in deadline.polls(poll_interval_s):
            state = self._answer(
                lambda wait: self.inspect_widget(
                    wanted, snapshot=visible, instance=instance, timeout_s=wait
                ),
                deadline,
                failure,
            )
            if evaluate("visible" if visible else "hidden", state):
                return state["snapshot"] if visible else {}
        if undecided_by_ambiguity(state, "visible"):
            raise ambiguous_error(selector, state)
        raise TimeoutError(f"{failure} within {timeout_s}s")

    def wait_for_project_loaded(
        self,
        *,
        timeout_s: float = 60.0,
        poll_interval_s: float = 0.5,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """プロジェクトが読み込まれて layer が取得可能になるまで待つ。

        QGIS を `--project <path>` で起動した場合、QGIS Puppeteer プラグインの register
        完了（= `wait_for_worker` が返ったタイミング）は QGIS メインウィンドウ
        表示直後で、プロジェクト読み込みは async で後から走る。そのため
        register 直後に `qgis_list_layers` を呼ぶと空で返ることがある（smoke
        test で `count=0` が観測された root cause）。本メソッドは layer
        数が 1 以上になるまで poll する。

        モーダルが開いている場合は読み込みが止まっているので、
        `ModalBlockedError` を raise して早期に break する（ログインダイアログ
        などでユーザ応答待ちになっているケースが典型）。

        Args:
            timeout_s: 待機上限（既定 60 秒。大プロジェクト + 複数 PostGIS
                layer の読み込みは数十秒かかることがあるため長め）。
            poll_interval_s: poll 間隔（既定 0.5 秒。snapshot と list_layers
                の 2 連打になるので短すぎると Worker が詰まる）。
            instance: 対象 Worker。単一 Worker の場合は省略可。

        Returns:
            成功時は `qgis_list_layers` の結果辞書（`{layers: [...], count: N}`）。

        Raises:
            ModalBlockedError: 読み込み途中でモーダルが検出された。
            TimeoutError: `timeout_s` 内に layer > 0 にならなかった。
        """
        deadline = Deadline(timeout_s)
        failure = "Project did not finish loading"
        last_count = 0
        for _ in deadline.polls(poll_interval_s):
            # モーダルがあれば QGIS 側はそこで止まっている可能性大。読み込み
            # 再開の見込みがないので専用例外で早期に break する。
            snap = self._answer(
                lambda wait: self.snapshot_ui(instance=instance, timeout_s=wait), deadline, failure
            )
            modal = snap.get("active_modal")
            if isinstance(modal, dict):
                raise ModalBlockedError(
                    f"Project load blocked by modal: "
                    f"title={modal.get('title')!r} "
                    f"class={modal.get('class')!r}",
                    modal=modal,
                )
            # 読み込みの途中の失敗は待つので、例外にしない call() を使う
            result = self._answer(
                lambda wait: self.call("qgis_list_layers", {}, instance=instance, timeout_s=wait),
                deadline,
                failure,
            )
            layers = result.get("layers", []) if isinstance(result, dict) else []
            if layers:
                logger.info("Project loaded: %d layers available", len(layers))
                return result if isinstance(result, dict) else {"layers": layers}
            last_count = len(layers)
        raise TimeoutError(f"{failure} within {timeout_s}s (last list_layers count={last_count})")

    # ------------------------------------------------------------
    # internal
    # ------------------------------------------------------------

    def _require_connected(
        self,
    ) -> tuple[AutomationClient, asyncio.AbstractEventLoop]:
        if self._client is None or self._loop is None:
            raise RuntimeError("E2EAutomationClient.connect() has not been called yet")
        return self._client, self._loop
