"""Worker プロセス本体（Qt 配線 + ライフサイクル管理）。

`QWebSocket` で Hub に逆向き接続し、`WorkerState` に委譲しながら request を handler に
dispatch する。

## 責務

- つなぐたびに Hub ファイルを読み（auto-spawn なら ``ensure_hub`` で生きた Hub を
  確かめ、いなければ起こす）、そのアドレスに dial out（`QWebSocket.open`）する
- Hub の hello を受けたら、同じ Hub ファイルの token で proof を作って register を
  送る（`qgis_puppeteer.handshake`）
- register_ack の hub_proof を確かめ、instance_id を受理（`registered` シグナル発火）
- request を handler に dispatch して response を返送
- 切断時に auto-reconnect（`QTimer` で遅延再試行）
- 明示的終了時は `bye` を送ってクリーンに閉じる

## スレッドモデル

QGIS プラグインから呼ばれる想定で、単一 Qt メインスレッド上で動作。
handler は同期関数で、呼び出し中は Qt イベントループがブロックされる点に注意
（長時間処理は Worker 側で QThread 等を使うべき）。

## request の順番

届いた request はいったん並べ、届いているメッセージを読み終えてから、届いた順に動かす。
読んだその場で動かすと、すぐ後ろに届いている取り消し（cancel）を読む前に走ってしまう。

handler の中でイベントループが回っている間（handler が開いたモーダルなダイアログなど）も、
次の request を動かす。ダイアログを閉じる操作が、閉じるのを待っている操作を追い越せる。
その間に届いた request は、その場で動かす。前から並んでいた request は、Hub に ping を
送り、pong が読めたら動かす。pong は、ソケットを読むループの中でだけ届く。タイマーだけで
動かすと、ソケットを止めてイベントを進めている間（撮影の待ちなど）にも割り込んでしまう。
"""

from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path

from qgis_puppeteer._qt import (
    QAbstractSocket,
    QObject,
    QTimer,
    QUrl,
    QWebSocket,
    QWebSocketProtocol,
    pyqtSignal,
)
from qgis_puppeteer._websocket import DEFAULT_MAX_MESSAGE_BYTES
from qgis_puppeteer.handshake import (
    ack_is_trusted,
    choose_protocol_version,
    client_proof,
    generate_nonce,
)
from qgis_puppeteer.hub_file import (
    HubFileError,
    HubFileInfo,
    read_hub_file,
    resolve_hub_file_path,
)
from qgis_puppeteer.hub_spawn import HubStartupError, ensure_hub
from qgis_puppeteer.protocol import (
    Cancel,
    Error,
    ErrorCode,
    Evicted,
    Hello,
    ProtocolDecodeError,
    RegisterAck,
    Request,
    Response,
    decode_message,
    encode_message,
    reply_to_undecodable,
)
from qgis_puppeteer.worker_state import (
    Handler,
    WorkerConfig,
    WorkerRegisterError,
    WorkerState,
    next_reconnect_delay_ms,
    register_failure_reason,
)

logger = logging.getLogger("qgis_puppeteer.worker")

DEFAULT_ORIGIN: str = "http://localhost"
DEFAULT_RECONNECT_DELAY_MS: int = 1_000
# 止めている間（hold_requests）に来た request を、次に見るまでの間隔
HOLD_RETRY_MS: int = 20
# 応答の大きさの上限。クライアントはこれより大きいメッセージを受けると接続ごと切る
MAX_RESPONSE_BYTES: int = DEFAULT_MAX_MESSAGE_BYTES


# ============================================================
# Worker 本体
# ============================================================


class Worker(QObject):
    """Hub に接続して Request を handler に dispatch する Qt クライアント。

    Signals:
        registered(str): register_ack 成功時に instance_id を載せて発火
        unregistered(): 切断時（grace 期間への移行）
        register_failed(str): 登録を断られた、または takeover で外された場合
            （非復帰。理由を載せる）
        hub_startup_failed(str): auto-spawn 有効時に、初回の接続で Hub を起こせなかった場合
    """

    registered = pyqtSignal(str)
    unregistered = pyqtSignal()
    register_failed = pyqtSignal(str)
    hub_startup_failed = pyqtSignal(str)

    def __init__(
        self,
        *,
        hub_file: str | os.PathLike[str] | None = None,
        origin: str = DEFAULT_ORIGIN,
        pid: int | None = None,
        label: str | None = None,
        project: str | None = None,
        launch_token: str | None = None,
        conflict_policy: str | None = None,
        auto_reconnect: bool = True,
        reconnect_delay_ms: int = DEFAULT_RECONNECT_DELAY_MS,
        hub_spawn_command: Sequence[str] | None = None,
        hub_spawn_env: dict[str, str] | None = None,
        hub_log_file: Path | None = None,
        hold_requests: Callable[[], bool] | None = None,
        parent: QObject | None = None,
    ) -> None:
        """
        Args:
            hub_file: アドレスと token を読む Hub ファイル。None なら
                ``QPUPPETEER_HUB_FILE``、それも無ければ既定の場所（``qgis_puppeteer.hub_file``）
            hub_spawn_command: Hub を起こすコマンド。指定すると auto-spawn：つなぐたびに
                生きた Hub を確かめ、いなければ起こす（``qgis_puppeteer.hub_spawn.ensure_hub``）。
                None なら Hub ファイルを読むだけ（Hub は誰かが起こしている）
            hub_spawn_env: 起こす Hub に渡す環境変数。None なら親の環境を継承
            hub_log_file: 起こす Hub の標準出力・標準エラーの受け皿
            hold_requests: True を返す間は、届いた request を動かさずに並べておく
                （動かしている操作が、割り込まれてはいけない待ちの途中にいる）
        """
        super().__init__(parent)
        self._hub_file = resolve_hub_file_path(hub_file)
        # 今つないでいる（つなごうとしている）Hub の token。つなぐたびに Hub ファイルから
        self._token: str | None = None
        # 挨拶の途中：(token, hub の nonce, 自分の nonce)。register_ack で使う
        self._handshake: tuple[str, str, str] | None = None
        self._origin = origin
        self._auto_reconnect = auto_reconnect
        self._reconnect_delay_ms = reconnect_delay_ms
        self._hub_spawn_command = (
            tuple(hub_spawn_command) if hub_spawn_command is not None else None
        )
        # subprocess に渡す環境変数（PYTHONPATH など）。None なら親環境を継承。
        self._hub_spawn_env = dict(hub_spawn_env) if hub_spawn_env is not None else None
        self._hub_log_file = hub_log_file

        self._state = WorkerState(
            config=WorkerConfig(
                pid=pid if pid is not None else os.getpid(),
                label=label,
                project=project,
                launch_token=launch_token,
                conflict_policy=conflict_policy,
            )
        )

        # QWebSocket：Origin をコンストラクタ引数で指定（ハンドシェイクで使われる）
        self._ws = QWebSocket(origin, QWebSocketProtocol.Version.Version13, self)
        self._ws.connected.connect(self._on_connected)
        self._ws.disconnected.connect(self._on_disconnected)
        self._ws.textMessageReceived.connect(self._on_text_message)
        # QWebSocket の error シグナルは Qt 6.5 で errorOccurred に変わった
        # （Qt 5 と 6.4 までには errorOccurred が無い）
        error_signal = getattr(self._ws, "errorOccurred", None) or self._ws.error
        error_signal.connect(self._on_socket_error)

        # 再接続タイマー。接続だけでなく Hub の立て直しも通す（_reconnect）。
        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setSingleShot(True)
        self._reconnect_timer.timeout.connect(self._reconnect)
        # 連続失敗回数（バックオフ用）。register できたら 0 に戻る。
        self._reconnect_failures: int = 0

        # 届いて、まだ動かしていない request
        self._waiting: list[Request] = []
        self._hold_requests = hold_requests
        # 動かしている最中の request の数（handler の中のイベントループで重なる）
        self._running: int = 0
        self._request_timer = QTimer(self)
        self._request_timer.setSingleShot(True)
        self._request_timer.timeout.connect(self._run_next)
        # 最後に送った ping の番号。その pong だけを、次の request を動かす合図にする
        self._ping_number: int = 0
        self._ws.pong.connect(self._on_pong)

        # 明示的 disconnect 中なら auto-reconnect を抑止
        self._closing: bool = False

    # ------------------------------------------------------------
    # 公開 API
    # ------------------------------------------------------------

    def register_core_handler(
        self,
        command: str,
        handler: Handler,
        *,
        allow_overwrite: bool = False,
    ) -> None:
        """Core（`qgis_*`）ハンドラを登録する。

        本パッケージ内部（`qgis_tools.*` → `qgis_plugin/handlers.py`
        経由）専用。外部 Plugin / Test からは `register_handler` を使う。
        """
        self._state.register_core_handler(command, handler, allow_overwrite=allow_overwrite)

    def register_handler(
        self,
        command: str,
        handler: Handler,
        *,
        allow_overwrite: bool = False,
    ) -> None:
        """外部（ほかのプラグイン / テスト用の `test.*`）からのハンドラ登録。

        namespace 検証を通す。詳細は `WorkerState.register_handler` を参照。
        """
        self._state.register_handler(command, handler, allow_overwrite=allow_overwrite)

    def unregister_handler(self, command: str) -> None:
        """command 名のハンドラを削除する。"""
        self._state.unregister_handler(command)

    @property
    def instance_id(self) -> str | None:
        """現在の instance_id（未登録なら None）。"""
        return self._state.instance_id

    @property
    def is_registered(self) -> bool:
        return self._state.is_registered

    def update_project(self, project: str | None) -> None:
        """開いているプロジェクトが変わったことを Hub に伝える。

        register は plugin ロード時の 1 回きりで、そのときはまだプロジェクトが
        開いていないことがある。登録済みなら update_info を送り、未登録なら次の
        register に載せる。register を送って返事を待っている間に変わったら、登録できた
        あとで送る。
        """
        self._state.set_project(project)
        self._report_project()

    def _report_project(self) -> None:
        """Hub に最後に伝えた project と違えば、update_info を送る。"""
        project = self._state.config.project
        if project == self._state.reported_project:
            return
        msg = self._state.build_update_info(self._new_msg_id())
        if msg is None:
            return
        try:
            self._ws.sendTextMessage(encode_message(msg))
        except Exception:  # pragma: no cover - 送信失敗は次の register で追いつく
            logger.debug("Failed to send update_info", exc_info=True)
            return
        self._state.reported_project = project
        logger.info("Worker project -> %r", project)

    @property
    def hub_file(self) -> Path:
        """アドレスと token を読む Hub ファイル。"""
        return self._hub_file

    def connect_to_hub(self) -> None:
        """Hub への接続を開始する（非同期、`registered` シグナルで完了通知）。

        auto-spawn（``hub_spawn_command`` を指定）なら、WebSocket 接続前に
        ``ensure_hub`` を同期実行して生きた Hub を確かめる（いなければ起こす）。
        起こせなければ `hub_startup_failed` を発火して接続しない。
        auto-spawn でなければ Hub ファイルを読み、読めなければ再接続を予約する。
        """
        self._closing = False
        self._reconnect_failures = 0
        self._connect(give_up=True)

    def _connect(self, *, give_up: bool) -> None:
        """Hub ファイルからアドレスと token を取ってつなぐ。取れなければ再接続を予約する。"""
        info = self._find_hub(give_up=give_up)
        if info is None:
            if not self._closing:
                self._reconnect_failures += 1
                self._schedule_reconnect()
            return
        self._open_socket(info)

    def _find_hub(self, *, give_up: bool) -> HubFileInfo | None:
        """今の Hub の Hub ファイルの中身。取れなければ None。

        auto-spawn なら ``ensure_hub``（生きた Hub を確かめ、いなければ起こす）。
        ``give_up=True``（初回接続）で起こせなければ `hub_startup_failed` を発火して
        auto-reconnect も止める（プラグインがメッセージバーで知らせる）。
        ``give_up=False``（再接続）ならログだけ出して再試行に任せる。
        Hub が一時的に消えただけで Worker が永久に諦めるのは困る。

        auto-spawn でなければ Hub ファイルを読むだけ（Hub は誰かが起こしている）。
        """
        if self._hub_spawn_command is None:
            try:
                return read_hub_file(self._hub_file)
            except HubFileError as e:
                logger.warning("Cannot read the Hub file; will retry: %s", e)
                return None
        try:
            return ensure_hub(
                hub_file=self._hub_file,
                command=list(self._hub_spawn_command),
                log_file=self._hub_log_file,
                env=(dict(self._hub_spawn_env) if self._hub_spawn_env is not None else None),
            ).info
        except HubStartupError as e:
            if not give_up:
                logger.warning(
                    "No live Hub and could not (re)start one (attempt %d): %s",
                    self._reconnect_failures + 1,
                    e,
                )
                return None
            logger.warning("Hub startup failed: %s", e)
            self._closing = True
            self._reconnect_timer.stop()
            self.hub_startup_failed.emit(str(e))
            return None

    def disconnect_from_hub(self, *, send_bye: bool = True, let_hub_close: bool = False) -> None:
        """Hub から明示的に切断する。

        send_bye=True なら登録済みの場合に bye を送る（Hub は grace を経ずに
        即エントリ削除）。auto-reconnect はキャンセルされる。

        let_hub_close=True なら、bye を送ったあとの接続は、bye を読んだ Hub に閉じて
        もらう。Qt 5 の close() はその場でソケットを閉じる。まだ読んでいないメッセージが
        あると OS が接続を強制的に切り、Hub は bye を読めず、QGIS が落ちたとみなす。
        """
        self._closing = True
        self._reconnect_timer.stop()
        self._forget_waiting()

        if send_bye and self._state.is_registered:
            bye = self._state.build_bye(self._new_msg_id())
            if bye is not None:
                try:
                    self._ws.sendTextMessage(encode_message(bye))
                    self._ws.flush()  # QGIS がこのまま終わっても、Hub に届くように
                    if let_hub_close:
                        return
                except Exception:
                    logger.debug("Failed to send bye", exc_info=True)

        # 閉じる（disconnected シグナルが来るが closing=True で reconnect 抑止）
        self._ws.close()

    # ------------------------------------------------------------
    # 内部：接続制御
    # ------------------------------------------------------------

    def _open_socket(self, info: HubFileInfo) -> None:
        """Hub ファイルの最初のアドレスへ WebSocket ハンドシェイクを開始する。

        Hub は同じ機械にいるので、最初のアドレス（127.0.0.1）でつなぐ。
        """
        state = self._ws.state()
        if state not in (
            QAbstractSocket.SocketState.UnconnectedState,
            QAbstractSocket.SocketState.ClosingState,
        ):
            logger.debug("Skipping open(): socket already in state %s", state)
            return
        if not info.addresses:
            logger.warning("The Hub file %s has no address; will retry", self._hub_file)
            self._reconnect_failures += 1
            self._schedule_reconnect()
            return
        self._token = info.token
        url = QUrl(f"ws://{info.addresses[0]}")
        logger.info("Worker connecting to %s", url.toString())
        self._ws.open(url)

    def _schedule_reconnect(self) -> None:
        if not self._auto_reconnect or self._closing:
            return
        if self._reconnect_timer.isActive():
            return
        delay = next_reconnect_delay_ms(self._reconnect_failures, self._reconnect_delay_ms)
        logger.info("Worker reconnecting in %d ms", delay)
        self._reconnect_timer.start(delay)

    def _reconnect(self) -> None:
        """再接続タイマーの着火先。Hub ファイルを読み直してから繋ぐ。

        Hub が起き直すとポートも token も変わるので、毎回 Hub ファイルを読む。
        auto-spawn なら Hub が消えていれば起こし直す（生きていれば挨拶 1 回で済む）。
        """
        if self._closing:
            return
        self._connect(give_up=False)

    # ------------------------------------------------------------
    # 内部：Qt シグナルハンドラ
    # ------------------------------------------------------------

    def _on_connected(self) -> None:
        """ハンドシェイク成功。register は Hub の hello を受けてから送る。"""
        self._handshake = None
        self._forget_waiting()
        # 前の接続で登録していても、この接続の相手はまだ確かめていない
        self._state.on_disconnect()

    def _on_disconnected(self) -> None:
        """切断：状態を更新し、必要なら再接続を予約。"""
        self._handshake = None
        self._forget_waiting()
        was_registered = self._state.is_registered
        self._state.on_disconnect()
        if was_registered:
            self.unregistered.emit()
        else:
            # 繋がらなかった（接続拒否など）= 1 回の失敗。登録済みからの切断は
            # 新しい障害なので数えず、まず素早く 1 回目を試す。
            self._reconnect_failures += 1
        self._schedule_reconnect()

    def _on_text_message(self, text: str) -> None:
        try:
            msg = decode_message(text)
        except ProtocolDecodeError as e:
            logger.warning("Worker decode error: %s", e)
            # 知らない type（新しい Hub から来た、など）でも、id があれば答えて
            # 送り主を待たせない
            reply = reply_to_undecodable(e, receiver="QGIS")
            if reply is not None:
                try:
                    self._ws.sendTextMessage(encode_message(reply))
                except Exception:
                    logger.exception("Failed to answer an undecodable message")
            return

        if isinstance(msg, Hello):
            self._handle_hello(msg)
        elif isinstance(msg, RegisterAck):
            self._handle_register_ack(msg)
        elif isinstance(msg, Request):
            if not self._state.is_registered:
                # 相手が本物の Hub かをまだ確かめていない（hub_proof は register_ack に
                # 載る）か、もう切れている。どちらも実行しない
                logger.warning("Ignoring a request before registration; closing the connection")
                self._ws.close()
                return
            if self._closing:  # bye を送った。Hub が、送り主に切れたことを知らせる
                return
            self._waiting.append(msg)
            if self._running:
                self._run_next()
            elif not self._request_timer.isActive():
                self._request_timer.start(0)
        elif isinstance(msg, Cancel):
            self._handle_cancel(msg)
        elif isinstance(msg, Evicted):
            self._handle_evicted(msg)
        else:
            logger.warning("Worker received unexpected message type %s", msg.type.value)

    def _handle_hello(self, hello: Hello) -> None:
        """Hub の挨拶に、Hub ファイルの token で作った proof 付きの register で答える。

        token は、つなぐときにアドレスと一緒に Hub ファイルから読んだもの。
        """
        token = self._token
        if token is None:  # pragma: no cover - _open_socket が必ず入れる
            self._ws.close()
            return
        nonce = generate_nonce()
        self._handshake = (token, hello.nonce, nonce)
        msg = self._state.build_register(
            self._new_msg_id(),
            nonce=nonce,
            proof=client_proof(token, hello.nonce, nonce),
            protocol_version=choose_protocol_version(hello.protocol),
        )
        self._ws.sendTextMessage(encode_message(msg))

    def _handle_register_ack(self, ack: RegisterAck) -> None:
        handshake, self._handshake = self._handshake, None
        if handshake is None or not ack_is_trusted(
            ack, token=handshake[0], client_nonce=handshake[2], hub_nonce=handshake[1]
        ):
            # token を知らない相手（Hub ではない、または別の Hub）。言うことを
            # 聞かない（launch_abandoned で QGIS を閉じたりしない）。切って再接続に任せる
            logger.warning(
                "Ignoring a register_ack without a valid Hub proof (not our Hub?); will reconnect"
            )
            self._ws.close()
            return
        try:
            self._state.on_register_ack(ack)
        except WorkerRegisterError as e:
            logger.warning("Register failed: %s", e)
            self._give_up(register_failure_reason(e.error))
            return
        instance_id = self._state.instance_id
        if instance_id is None:
            logger.warning("The Hub accepted register without an instance_id; will reconnect")
            self._ws.close()
            return
        self._reconnect_failures = 0
        logger.info("Worker registered as %s", instance_id)
        self._report_project()
        self.registered.emit(instance_id)

    def _handle_evicted(self, msg: Evicted) -> None:
        """別の QGIS が label を引き継いだ。つなぎ直さず、利用者に知らせる。

        つなぎ直すと、takeover どうしで label を奪い合う。この通知は切断より後に
        渡ってくることもあるので、切れる前の instance_id とも照合する。
        """
        if msg.instance_id not in (self._state.instance_id, self._state.previous_instance_id):
            logger.warning("Ignoring an eviction notice for another instance")
            return
        logger.warning("The Hub removed this QGIS: %s", msg.error)
        self._give_up(register_failure_reason(msg.error))

    def _give_up(self, reason: str) -> None:
        """復帰不可能な失敗（label 衝突など）：知らせて閉じ、つなぎ直さない。"""
        self._closing = True
        self._reconnect_timer.stop()
        self._forget_waiting()
        self.register_failed.emit(reason)
        self._ws.close()

    # ------------------------------------------------------------
    # 内部：request を動かす
    # ------------------------------------------------------------

    def _run_next(self) -> None:
        """並んでいる request のいちばん前を動かす。残りは、イベントループに戻ってから。"""
        if not self._waiting:
            return
        if self._hold_requests is not None and self._hold_requests():
            self._request_timer.start(HOLD_RETRY_MS)
            return
        req = self._waiting.pop(0)
        if self._waiting or self._running:
            # handler がイベントループを回すなら、その中で残りを動かす。受信の途中で
            # ここへ来た（_running）なら、Qt がまだ渡していない後ろの分も、pong が読ませる
            self._ask_for_next()
        self._running += 1
        try:
            self._handle_request(req)
        finally:
            self._running -= 1
        if self._waiting:
            # 動かす前に頼んだ分の pong は、いま届いている取り消しより前にあるかもしれない
            self._ask_for_next()

    def _ask_for_next(self) -> None:
        """Hub に ping を送る。pong を読んだら、次の request を動かす（:meth:`_on_pong`）。

        pong は届いた順に読まれるので、先に届いている取り消しを読んだあとになる。
        """
        self._request_timer.stop()  # 前の合図で動かさない
        self._ping_number += 1
        try:
            self._ws.ping(str(self._ping_number).encode("ascii"))
        except Exception:  # 接続がもう無い。並んでいる request は切断で捨てる
            logger.debug("Failed to ping the Hub", exc_info=True)

    def _on_pong(self, _elapsed_ms: int = 0, payload: bytes = b"") -> None:
        """次の request を動かす合図。古い ping への返事は使わない。

        この場では動かさない。Qt は pong を知らせている間、その frame をまだ片づけて
        いないので、handler の中でイベントループが回ると同じ pong をもう一度読む。
        """
        if self._waiting and bytes(payload) == str(self._ping_number).encode("ascii"):
            self._request_timer.start(0)

    def _forget_waiting(self) -> None:
        """並んでいる request を捨てる。

        接続ごとのもので、切れたら Hub は送り主に ``instance_lost`` を返している。
        つなぎ直したあとで動かすと、誰も待っていない操作が QGIS で走る。
        """
        if self._waiting:
            logger.info("Dropped %d request(s) of a closed connection", len(self._waiting))
        self._waiting.clear()
        self._request_timer.stop()

    def _handle_cancel(self, msg: Cancel) -> None:
        """まだ動かしていない request を捨てる。動かしている・終わったものには何もしない。"""
        for req in self._waiting:
            if req.id == msg.id:
                self._waiting.remove(req)
                break
        else:
            return
        logger.info("Dropped cancelled request %s (%s)", req.id, req.command)
        cancelled = Response(
            id=req.id,
            ok=False,
            error=Error(
                code=ErrorCode.REQUEST_CANCELLED,
                message=f"request {req.command!r} was cancelled before QGIS ran it",
                details={"command": req.command},
            ),
        )
        try:
            self._ws.sendTextMessage(encode_message(cancelled))
        except Exception:
            logger.exception("Failed to answer a cancelled request")

    def _handle_request(self, req: Request) -> None:
        """Request を dispatch → Response を JSON 化して送信する。

        Response 合成時のハンドラ例外は `WorkerState.on_request` 側で
        WORKER_EXECUTION_ERROR に変換される。ここで個別にケアするのは
        **エンコード段の失敗**（e.g. QVariant のような JSON 不可能型が
        result に混入）と送信段の失敗のみ。

        無応答で client を timeout させないため、エンコード失敗時は元の
        Response を捨てて最小構成のエラー Response を送り直す。
        """
        resp = self._state.on_request(req)
        try:
            text = encode_message(resp)
        except Exception as e:  # noqa: BLE001 - 何が来ても無応答だけは避ける
            logger.exception("Failed to encode response for %s", req.command)
            fallback = Response(
                id=req.id,
                ok=False,
                error=Error(
                    code=ErrorCode.WORKER_EXECUTION_ERROR,
                    message=f"response encode failed: {e}",
                    details={"type": type(e).__name__, "command": req.command},
                ),
            )
            try:
                text = encode_message(fallback)
            except Exception:
                logger.exception(
                    "Failed to encode fallback error response for %s",
                    req.command,
                )
                return
        size = _utf8_size(text)
        if size > MAX_RESPONSE_BYTES:
            logger.warning("The response to %s is too large: %d bytes", req.command, size)
            text = encode_message(_too_large_response(req, size))
        try:
            self._ws.sendTextMessage(text)
            self._ws.flush()  # 命令が QGIS の終了を積んでいても、返事は先に送り出す
        except Exception:
            logger.exception("Failed to send response for %s", req.command)

    def _on_socket_error(self, _error: QAbstractSocket.SocketError) -> None:
        # error シグナルでは自動的に disconnected も飛んでくるため、ここでは log のみ
        logger.warning("Worker socket error: %s", self._ws.errorString())

    # ------------------------------------------------------------
    # 補助
    # ------------------------------------------------------------

    def _new_msg_id(self) -> str:
        return uuid.uuid4().hex


def _utf8_size(text: str) -> int:
    """``text`` を送るときのバイト数。上限に届かない短さなら、変換せずに文字数で済ませる。"""
    if len(text) * 4 <= MAX_RESPONSE_BYTES:
        return len(text)
    return len(text.encode("utf-8", "surrogatepass"))


def _too_large_response(req: Request, size: int) -> Response:
    """大きすぎる応答の代わりに返すエラー。

    そのまま送ると、クライアントは接続ごと切り、待っているほかの呼び出しも失敗する。
    """
    return Response(
        id=req.id,
        ok=False,
        error=Error(
            code=ErrorCode.RESULT_TOO_LARGE,
            message=(
                f"The result of {req.command!r} is {size / 1024 / 1024:.1f} MiB, over the "
                f"limit of {MAX_RESPONSE_BYTES / 1024 / 1024:.0f} MiB. The command ran, but "
                "its result was not sent. Ask for less, or write it to a file and return "
                "the path."
            ),
            details={
                "command": req.command,
                "size_bytes": size,
                "limit_bytes": MAX_RESPONSE_BYTES,
            },
        ),
    )
