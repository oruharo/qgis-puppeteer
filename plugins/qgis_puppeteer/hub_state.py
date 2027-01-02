"""Hub の純ロジック（Qt 非依存）。

ADR-0001 §4, §5, §9 に基づく状態管理・selector 解決・検証ヘルパを
Qt 配線から分離し、ユニットテスト可能な形で提供する。

Qt 側（`hub.py`）はこの `HubState` にイベントを委譲し、結果を
WebSocket への応答と接続ライフサイクル管理へ反映させる。

## スレッドモデル

`HubState` 自体はロックを持たない。呼び出し側（Qt 単一スレッド /
asyncio 単一タスク）が順序を保証する前提。ADR-0001 §4 参照。
"""

from __future__ import annotations

import itertools
import ntpath
import posixpath
import re
import secrets
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import PureWindowsPath
from urllib.parse import unquote, urlparse

from qgis_puppeteer.protocol import (
    Error,
    ErrorCode,
    InstanceInfo,
    RegisterRequest,
    RejectedRegistration,
    clip,
    error_code_value,
)
from qgis_puppeteer.qgis_tools.source_secrets import mask_secrets

# ============================================================
# 定数
# ============================================================

# Worker 切断後に instance_id を保持する期間（ADR-0001 §4）
GRACE_SECONDS: float = 60.0

# 全接続 0 → idle 自動終了までの猶予（ADR-0001 §4）
IDLE_SHUTDOWN_DELAY_SECONDS: float = 30.0

# ADR-0005 D5: ハートビート（ping/pong）の既定。10s 間隔・2 回欠落で
# 「unresponsive」認定。これは切断ではない — Worker の QWebSocket は QGIS の
# GUI スレッドに載っているので、重いプロジェクト読み込みや長い handler で
# イベントループが塞がると pong は返らないが、プロセスも TCP も生きている。
# unresponsive な entry は list_instances に state 付きで出続け、ルーティングも
# 受け付ける（request はソケットに溜まり、ループが空き次第処理される）。
# pong が戻れば active に復帰する。
HEARTBEAT_INTERVAL_SECONDS: float = 10.0
HEARTBEAT_TIMEOUT_SECONDS: float = 20.0

# unresponsive がこの時間続いたら、kill -9 等で TCP が half-open になった
# ものとみなして Hub 側からソケットを閉じ、通常の切断（grace）へ落とす。
# 本当に生きていた Worker はループが空いた時点で `disconnected` を受け取って
# 自動再接続するので、閉じることが復帰の引き金にもなる。
UNRESPONSIVE_CLOSE_SECONDS: float = 300.0

# ADR-0005 C1=(b): active 同 label 衝突時、incumbent の切断が届くのを待つ時間。
# QGIS と Hub は同じ機械にいるので、落ちた QGIS の接続は OS がすぐ閉じる。この間に
# 切れなければ生きているとみなす（pong が無いだけなら、重い処理で忙しい QGIS）。
LIVENESS_PROBE_SECONDS: float = 2.0

# ADR-0005 H3: タイマ不変条件。
#   LIVENESS_PROBE < HEARTBEAT_TIMEOUT < UNRESPONSIVE_CLOSE
#   HEARTBEAT_TIMEOUT < GRACE
# かつ「grace entry が 1 件でも存在する間は idle-shutdown を抑止する」
# （ADR-0001 §4 の『grace は idle-shutdown を妨げない』を ADR-0005 が上書き）。
# これにより kill→再起動の谷間で Hub が自殺して grace entry を失い、
# SUPERSEDE / sticky / registered_seq が飛ぶのを防ぐ。Hub は誰も戻らなければ
# grace 満了（最長 GRACE 秒）後に通常どおり idle-shutdown する。

# label の最大長（ADR-0001 §5）。32 → 128（#13、2026-10-20）。fresh_qgis の
# ``fresh-<テスト名>`` が普通の長さのテスト名で収まるように
LABEL_MAX_LENGTH: int = 128

# #13: 断った登録を launch_token ごとに覚えておく件数（古いものから捨てる）
REJECTED_REGISTRATIONS_MAX: int = 64

# #16: 起こした側がもう待っていない launch_token を覚えておく件数と時間
ABANDONED_LAUNCHES_MAX: int = 64
ABANDONED_LAUNCH_SECONDS: float = 1800.0

# takeover で外した instance_id を覚えておく件数（古いものから捨てる）
EVICTED_INSTANCES_MAX: int = 64

# Origin 検証の許可ホスト（ADR-0001 §9.2）
_ALLOWED_ORIGIN_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1"})


# ============================================================
# データ型
# ============================================================


@dataclass
class WorkerEntry:
    """Hub が保持する Worker 登録情報。

    `disconnected_at is None` のものが「active」。grace 期間中は
    値セット済みだが `sweep_expired()` までエントリ自体は残る。
    """

    conn_id: str
    instance_id: str
    label: str
    pid: int
    project: str | None
    disconnected_at: float | None = None
    # ADR-0005: label が明示指定か（auto 採番でないか）。sticky 安定キー判定用。
    label_explicit: bool = False
    # Worker が申告した label（省略なら None）。suffix で付けた label とは違う
    requested_label: str | None = None
    # ADR-0005 D6: 公式 launch helper 由来の相関トークン（無ければ None）。
    launch_token: str | None = None
    # ADR-0005 D6: best-effort attribution 用。登録（or supersede/resume）時に採番。
    registered_seq: int = 0
    registered_at: float | None = None
    # ADR-0005 D5: 最後に生存確認（register / pong）した時刻。liveness sweep 用。
    last_seen_at: float | None = None
    # ハートビートが途絶えた時刻。TCP は生きているが pong が返らない状態
    # （GUI スレッドが塞がっている、または half-open）。pong で None に戻る。
    unresponsive_since: float | None = None
    # #17: Worker が登録時に申告したライブラリの指紋（旧プラグインは None）
    source_fingerprint: str | None = None
    # Worker が登録時に申告したライブラリの版
    package_version: str | None = None
    # Worker が動き始めた時刻（Unix 時刻・秒。旧プラグインは None）
    started_at: float | None = None


@dataclass(frozen=True)
class RegisterOutcome:
    """Worker 登録結果。Qt 側が register_ack を組み立てる材料。"""

    ok: bool
    instance_id: str | None = None
    assigned_label: str | None = None
    resumed: bool = False
    # ADR-0005 D2: grace 中 entry を継承して新規登録した（U1）。
    superseded: bool = False
    # ADR-0005 D4: takeover で active entry を強制 evict した場合、その
    # (conn_id, instance_id)。Qt 配線層が旧 worker へ通知して接続を閉じる。
    evicted: tuple[tuple[str, str], ...] = ()
    # ADR-0005 C1=(b): active 同 label 衝突を即決せず incumbent の生死を
    # 確かめるために保留中。Qt 配線層は register_ack を送らず、
    # liveness_probe_conn_ids へ ping を撃ち LIVENESS_PROBE_SECONDS 後に
    # finalize_pending_registration() を呼ぶ。
    pending: bool = False
    liveness_probe_conn_ids: tuple[str, ...] = ()
    # 同じ QGIS の、切れたことに気づけなかった前の接続。Qt 配線層が閉じる
    stale_conn_ids: tuple[str, ...] = ()
    error: Error | None = None

    @property
    def evicted_instance_ids(self) -> tuple[str, ...]:
        return tuple(instance_id for _conn_id, instance_id in self.evicted)


@dataclass(frozen=True)
class ResolveOutcome:
    """selector 解決結果。"""

    ok: bool
    instance_id: str | None = None
    error: Error | None = None


@dataclass(frozen=True)
class LabelValidation:
    """label 入力検証の結果。"""

    ok: bool
    reason: str = ""


# ============================================================
# 検証ヘルパ
# ============================================================


def validate_origin(origin: str | None) -> bool:
    """WebSocket Origin ヘッダの hostname 完全一致検証。

    ADR-0001 §9.2：`startswith` 禁止。`urlparse().hostname` で
    正確に hostname を取り出し、許可集合と完全一致比較する。
    """
    if not origin:
        return True
    hostname = urlparse(origin).hostname
    if hostname is None:
        return False
    return hostname in _ALLOWED_ORIGIN_HOSTS


def validate_label(label: str) -> LabelValidation:
    """label 文字列の妥当性検証（ADR-0001 §5）。"""
    if not label:
        return LabelValidation(ok=False, reason="empty")
    if len(label) > LABEL_MAX_LENGTH:
        return LabelValidation(ok=False, reason="too_long")
    if label.isdigit():
        # 数字のみは pid との衝突回避のため禁止
        return LabelValidation(ok=False, reason="numeric_only")
    if label.startswith("@"):
        # selector プレフィックスとの混同を避けるため
        return LabelValidation(ok=False, reason="at_prefix_reserved")
    return LabelValidation(ok=True)


# ``postgresql:`` や ``geopackage:``。1 文字は Windows のドライブなので除く
_URI_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]+:")
_WINDOWS_DRIVE = re.compile(r"[A-Za-z]:")
_PROJECT_EXTENSIONS = (".qgz", ".qgs")
# 自動の label に使う project の名前の長さ。pid と番号を足しても label の上限に収まる
_AUTO_LABEL_NAME_LENGTH: int = LABEL_MAX_LENGTH - 20


def _is_project_uri(project: str) -> bool:
    """ファイルではない project（データベースの中のもの）か。"""
    return "://" in project or _URI_SCHEME.match(project) is not None


def _project_uri_name(uri: str) -> str | None:
    """データベースの中の project の名前。

    QGIS は ``postgresql://...?...&project=名前`` や ``geopackage:パス?projectName=名前``
    の形で持つ。ほかの部分には接続先やパスワードが入るので、名前だけを取り出す。
    """
    for item in uri.rpartition("?")[2].split("&"):
        key, _, value = item.partition("=")
        if key in ("project", "projectName") and value:
            return unquote(value)
    return None


def _file_url_to_path(text: str) -> str:
    """``file:`` の URL ならパスにする。ほかはそのまま。"""
    if text[:5].lower() != "file:":
        return text
    path = unquote(text[5:])
    if _WINDOWS_DRIVE.match(path.lstrip("/")):
        return path.lstrip("/")
    if path.startswith("//"):
        host, slash, rest = path[2:].partition("/")
        local = host.lower() in ("", "localhost")
        path = slash + rest if local else path
    return path


def _is_windows_path(path: str) -> bool:
    return bool(_WINDOWS_DRIVE.match(path)) or path.startswith(("\\", "//"))


def _normalized_path(path: str) -> str:
    """同じファイルなら同じ文字になるようにしたパス。

    Windows のパスは、大文字小文字と区切りの違いをならす。POSIX では別のファイルを指す。
    """
    if _is_windows_path(path):
        return ntpath.normpath(path).lower()
    return posixpath.normpath(path)


def _project_file_name(path: str) -> str:
    return re.split(r"[\\/]" if _is_windows_path(path) else "/", path)[-1]


def _without_project_extension(name: str) -> str:
    stem, extension = name[:-4], name[-4:].lower()
    return stem if stem and extension in _PROJECT_EXTENSIONS else name


def project_matches(selector: str, project: str) -> bool:
    """``selector`` が ``project`` を指すか（ADR-0005 D6）。

    - 区切り（``/`` ``\\``）か ``file:`` があればパス。フォルダまで全部が同じものだけ
    - 無ければファイルの名前。``.qgz`` / ``.qgs`` は省ける（ほかの ``.`` は名前の一部）
    - データベースの中の project は、その名前か、場所の全体
    """
    if _is_project_uri(project) and project[:5].lower() != "file:":
        # Worker はパスワードを伏せて申告することがある。伏せずに書かれても当てる
        return selector == _project_uri_name(project) or (
            mask_secrets(selector) == mask_secrets(project)
        )
    path = _file_url_to_path(project)
    wanted = _file_url_to_path(selector)
    if wanted != selector or "/" in wanted or "\\" in wanted:
        return _normalized_path(wanted) == _normalized_path(path)
    name = _project_file_name(path)
    if _is_windows_path(path):
        name, wanted = name.lower(), wanted.lower()
    return wanted in (name, _without_project_extension(name))


def generate_auto_label(project: str | None, pid: int) -> str:
    """label 省略時の自動採番（ADR-0001 §3）。

    `{project の名前}-{pid 下4桁}` 形式。project 不明時は `worker-{pid}`。
    データベースの project は、接続先やパスワードを出さずに、その名前だけを使う。

    必ず ``validate_label`` を通る形にする。人が付けた名前ではないので、断っても
    直しようが無い。
    """
    if not project:
        name = ""
    elif _is_project_uri(project) and project[:5].lower() != "file:":
        name = _project_uri_name(project) or "project"
    else:
        # どちらの OS の書き方か分からないので、どちらの区切りでも分ける
        name = re.split(r"[\\/]", _file_url_to_path(project))[-1]
        name = PureWindowsPath(name).stem
    name = "".join(c for c in name if c.isprintable()).strip().lstrip("@").strip()
    name = name[:_AUTO_LABEL_NAME_LENGTH].rstrip()
    if name:
        return f"{name}-{str(pid)[-4:].zfill(4)}"
    return f"worker-{pid}"


def _parse_started_at(raw: object) -> float | None:
    """register の ``started_at`` を Unix 時刻にする。無い・読めない・時差が無いなら None。"""
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
        return None if parsed.tzinfo is None else parsed.timestamp()
    except (ValueError, OverflowError):
        return None


def _is_same_worker(req: RegisterRequest, entry: WorkerEntry) -> bool:
    """``req`` を送ってきたのが、``entry`` を登録したのと同じ Worker か。"""
    if req.label and req.label not in (entry.label, entry.requested_label):
        return False
    if req.previous_instance_id and req.previous_instance_id == entry.instance_id:
        return True
    started_at = _parse_started_at(req.started_at)
    return (
        started_at is not None
        and started_at == entry.started_at
        and bool(req.pid)
        and req.pid == entry.pid
    )


def _must_yield(req: RegisterRequest, holder: WorkerEntry) -> bool:
    """つなぎ直した QGIS が、同じ label を持つ ``holder`` に譲るか。

    後から起動した方が持つ。どちらが後か分からない（旧プラグイン）ときは、つながって
    いる方を守る。
    """
    if not req.previous_instance_id:
        return False
    started_at = _parse_started_at(req.started_at)
    if started_at is None or holder.started_at is None:
        return holder.disconnected_at is None
    return started_at <= holder.started_at


# ADR-0005 M: launch_token の検証パラメータ（巨大/不正トークンで list_instances
# を肥大させない・selector lookup を汚さないため register 時に弾く）。
_LAUNCH_TOKEN_MAX_LENGTH: int = 64
_LAUNCH_TOKEN_PREFIX: str = "lt-"


def select_by_selector(selector: str, items: list) -> list:
    """ADR-0005 D6: selector を解決順に評価し、最初にヒットした tier の
    マッチ集合を返す（0 件 / 1 件 / 曖昧>1 件 の判定は呼び出し側）。

    Hub (`WorkerEntry` actives) / MCP gateway・client (`InstanceInfo`) の
    **唯一の解決ロジック**。3 箇所が本関数を共有し semantics drift を防ぐ
    （レビュー H-1）。``items`` の各要素は ``launch_token`` / ``label`` /
    ``instance_id`` / ``project`` 属性を持つ前提。

    解決順: ``launch_token`` → ``@label`` → ``label`` → ``instance_id`` →
    ``project``（``project_matches``）。``pid`` 一致は ADR-0005 D1 で廃止。
    """
    if not selector:
        return []

    tok = [i for i in items if getattr(i, "launch_token", None) and i.launch_token == selector]
    if tok:
        return tok

    if selector.startswith("@"):
        raw = selector[1:]
        return [i for i in items if i.label == raw]

    lbl = [i for i in items if i.label == selector]
    if lbl:
        return lbl

    iid = [i for i in items if i.instance_id == selector]
    if iid:
        return iid

    return [
        i for i in items if getattr(i, "project", None) and project_matches(selector, i.project)
    ]


def generate_instance_id() -> str:
    """instance_id を pid 非依存の不透明 nonce として採番（ADR-0005 D1）。

    `worker-{label}-{pid}` 形式を廃止。pid を identity から外し、登録ごとに
    衝突しない 80bit 乱数を 16 進 (hex) で返す（例: ``w-7k3p9q2m4x8a0b1c2d``）。
    pid 再利用や label 変更で identity がブレないことを保証する。
    """
    return "w-" + secrets.token_hex(10)


def validate_launch_token(token: str | None) -> LabelValidation:
    """ADR-0005 M: launch_token の妥当性検証。

    None / 空は「helper 非経由起動」として OK（検証対象外）。値がある場合は
    ``lt-`` prefix と最大長を要求する（公式 helper の発番形式）。
    """
    if not token:
        return LabelValidation(ok=True)
    if not token.startswith(_LAUNCH_TOKEN_PREFIX):
        return LabelValidation(ok=False, reason="bad_prefix")
    if len(token) > _LAUNCH_TOKEN_MAX_LENGTH:
        return LabelValidation(ok=False, reason="too_long")
    return LabelValidation(ok=True)


def eviction_error(label: str) -> Error:
    """takeover で label を渡した Worker に、外した理由を伝える Error（ADR-0005 D4）。

    ``reason`` は QGIS のメッセージバーに出る（``register_failure_reason``）。
    """
    return Error(
        code=ErrorCode.EVICTED_BY_TAKEOVER,
        message=f"Another QGIS took over the label '{label}'",
        details={
            "reason": (
                f"another QGIS took over the label '{label}'; to use this QGIS again, "
                "restart it with another QPUPPETEER_WORKER_LABEL"
            )
        },
    )


# ============================================================
# HubState 本体
# ============================================================


class HubState:
    """Hub の純ロジック状態。

    Qt / asyncio 配線から分離し、純関数的に操作できる設計にしている。
    Worker 登録・切断・再接続（grace）・selector 解決・idle 自動終了判定を担う。

    Args:
        clock: 現在時刻（秒）を返す呼び出し可能オブジェクト。テストで
               FakeClock を注入するため Callable 化してある。
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        # conn_id → WorkerEntry（active も grace 中も同じ dict に入る）
        self._workers_by_conn: dict[str, WorkerEntry] = {}
        # instance_id → conn_id（selector 解決の逆引き用）
        self._conn_by_instance: dict[str, str] = {}
        # Client 接続 ID の集合
        self._clients: set[str] = set()
        # ADR-0005 D6: 規約なし attribution 用の単調増加登録連番。
        self._seq_counter: int = 0
        # ADR-0005 C1=(b): liveness probe 待ちの保留登録（conn_id → その register）。
        self._pending: dict[str, RegisterRequest] = {}
        # #13: 断った登録（launch_token → (記録, 断った時刻)）。起動した側が
        # 待たずに失敗し、起こした QGIS を片付けられるように
        self._rejected: OrderedDict[str, tuple[RejectedRegistration, float]] = OrderedDict()
        # #16: 起こした側がもう待っていない launch_token（token → 知らされた時刻）
        self._abandoned: OrderedDict[str, float] = OrderedDict()
        # takeover で外した instance_id → 引き継がれた label。外された Worker が
        # つなぎ直してきても登録しない（takeover どうしで奪い合わないように）
        self._evicted: OrderedDict[str, str] = OrderedDict()

    # ----- 登録 -----

    def register_worker(self, conn_id: str, req: RegisterRequest) -> RegisterOutcome:
        """Worker 登録。新規 / 再接続（resume）/ label 衝突を判定。"""
        return self._register(conn_id, req, probed=False)

    def _register(self, conn_id: str, req: RegisterRequest, *, probed: bool) -> RegisterOutcome:
        """登録の判定。``probed`` は C1=(b) の確かめの窓を過ぎた後の、2 度目の判定。

        label の持ち主（ADR-0005 D4）：

        - 持ち主は、その label で登録していて、つながっているか grace 中の QGIS
        - 初めて登録する QGIS は、切れている持ち主に代わる。つながっている持ち主には、
          ``conflict_policy`` が takeover のときだけ代わる
        - つなぎ直した QGIS（``previous_instance_id`` あり）が代われるのは、自分より先に
          起動した持ち主だけ。label を引き継がれていた古い QGIS は、目を覚ましても
          奪い返せない。Hub が入れ替わってつなぎ直す順が変わっても、後から起動した
          QGIS が持つ
        """
        # 1. label を確定（自動採番）
        label = req.label or generate_auto_label(req.project, req.pid or 0)

        # 2. label 妥当性チェック
        lv = validate_label(label)
        if not lv.ok:
            return self._reject(
                req,
                Error(
                    code=ErrorCode.LABEL_CONFLICT,
                    message=f"Invalid label '{clip(label)}': {lv.reason}",
                    details={"reason": lv.reason},
                ),
            )

        # 2b. launch_token 妥当性（ADR-0005 M）。不正なら登録拒否。
        tv = validate_launch_token(req.launch_token)
        if not tv.ok:
            return RegisterOutcome(
                ok=False,
                error=Error(
                    code=ErrorCode.LABEL_CONFLICT,
                    message=f"Invalid launch_token: {tv.reason}",
                    details={"reason": tv.reason},
                ),
            )

        # 2c. 起こした側がもう待っていない token（#16）。この QGIS は誰にも使われない
        if req.launch_token and self.is_launch_abandoned(req.launch_token):
            return self._reject(
                req,
                Error(
                    code=ErrorCode.LAUNCH_ABANDONED,
                    message=(
                        "The side that started this QGIS (launch_token="
                        f"{req.launch_token}) stopped waiting for it"
                    ),
                ),
            )

        # 2d. takeover で外した Worker のつなぎ直し（ADR-0005 D4）
        taken_label = self._evicted.get(req.previous_instance_id or "")
        if taken_label is not None:
            return self._reject(req, eviction_error(taken_label))

        # 2e. 同じ QGIS の前の接続が、まだつながって見える。切断が届くのを待ち、届かなく
        #     ても（half-open）登録は同じ QGIS のものなので、新しい接続に移す
        own = next(
            (
                e
                for e in self._workers_by_conn.values()
                if e.disconnected_at is None and _is_same_worker(req, e)
            ),
            None,
        )
        if own is not None:
            if not probed:
                self._pending[conn_id] = req
                return RegisterOutcome(
                    ok=False, pending=True, liveness_probe_conn_ids=(own.conn_id,)
                )
            stale_conn = own.conn_id
            return replace(self._resume(conn_id, req, own), stale_conn_ids=(stale_conn,))

        # 3. RESUME 判定（ADR-0005 D2/D6）：
        #    launch_token か previous_instance_id の一致する grace 中 entry が
        #    あれば同一 instance_id を引き継ぐ。pid は一致条件から除外（pid
        #    再利用での誤 resume を防ぐ）。
        resumed = self._try_resume(conn_id, req)
        if resumed is not None:
            return resumed

        # 4. 自動の label は、頼んで付けた名前ではない。重なったら番号を足すだけで、
        #    断りも奪いもしない
        if not req.label:
            return self._register_fresh(conn_id, req, self._free_auto_label(label, req))

        # 5. label の現在の占有状況を確認（ADR-0005 D2 / C1=(b)）。
        same_label = [e for e in self._workers_by_conn.values() if e.label == label]
        active_same_label = [e for e in same_label if e.disconnected_at is None]
        must_yield = any(_must_yield(req, e) for e in same_label)
        policy = (req.conflict_policy or "").lower()

        evicted: list[tuple[str, str]] = []
        if must_yield and (policy == "takeover" or (policy != "suffix" and not active_same_label)):
            return self._reject(req, eviction_error(label))
        if active_same_label or must_yield:
            if policy == "takeover":
                # 明示 opt-in：生死を問わず即 evict（ADR-0005 D4）。
                for victim in active_same_label:
                    self._workers_by_conn.pop(victim.conn_id, None)
                    self._conn_by_instance.pop(victim.instance_id, None)
                    evicted.append((victim.conn_id, victim.instance_id))
                    self._evicted[victim.instance_id] = label
                while len(self._evicted) > EVICTED_INSTANCES_MAX:
                    self._evicted.popitem(last=False)
            elif policy == "suffix":
                # 明示 opt-in：衝突しない代替 label へ自動 rename。
                label = self._suggest_alternate_label(label)
            elif not probed:
                # 既定（ADR-0005 C1=(b)）：即 reject せず incumbent の生死を
                # 確かめる。Qt 配線層が liveness_probe_conn_ids へ ping を撃ち、
                # LIVENESS_PROBE_SECONDS 後に finalize_pending_registration() を
                # 呼ぶ。つながったままなら reject、切れていれば SUPERSEDE で継承
                # （U1/U7 を env 無しで救う）。
                self._pending[conn_id] = req
                return RegisterOutcome(
                    ok=False,
                    pending=True,
                    liveness_probe_conn_ids=tuple(e.conn_id for e in active_same_label),
                )
            else:
                # 真に同時 active な同 label（U3 の事故）→ fail-safe で reject。
                suggested = self._suggest_alternate_label(label)
                return self._reject(
                    req,
                    Error(
                        code=ErrorCode.LABEL_CONFLICT,
                        message=f"Label '{label}' is already in use by a live instance",
                        details={"suggested_label": suggested, "policy": "reject"},
                    ),
                )

        return self._register_fresh(conn_id, req, label, evicted=tuple(evicted))

    def _register_fresh(
        self,
        conn_id: str,
        req: RegisterRequest,
        label: str,
        *,
        evicted: tuple[tuple[str, str], ...] = (),
    ) -> RegisterOutcome:
        """grace 残骸を掃除して新しい不透明 instance_id で登録する共通経路。

        通常の FRESH / SUPERSEDE / takeover / suffix / liveness 確認後の
        いずれからも呼ばれる。grace 残骸（同 label・disconnected）があれば
        evict して ``superseded=True`` を返す（U1）。
        """
        # label_explicit: worker が明示指定した label がそのまま採用された時のみ
        # True（auto 採番 / suffix rename は再起動で変わるので False）。
        label_explicit = bool(req.label) and label == req.label
        # 一度断った token でも、後で登録できたら記録は要らない（#13）
        if req.launch_token:
            self._rejected.pop(req.launch_token, None)
        grace_for_label = [
            e
            for e in self._workers_by_conn.values()
            if e.label == label and e.disconnected_at is not None
        ]
        superseded = False
        if grace_for_label:
            for stale in grace_for_label:
                self._workers_by_conn.pop(stale.conn_id, None)
                self._conn_by_instance.pop(stale.instance_id, None)
            superseded = True

        instance_id = generate_instance_id()
        self._seq_counter += 1
        now = self._clock()
        entry = WorkerEntry(
            conn_id=conn_id,
            instance_id=instance_id,
            label=label,
            pid=req.pid or 0,
            project=req.project,
            launch_token=req.launch_token,
            registered_seq=self._seq_counter,
            registered_at=now,
            last_seen_at=now,
            label_explicit=label_explicit,
            requested_label=req.label,
            source_fingerprint=req.source_fingerprint,
            package_version=req.package_version,
            started_at=_parse_started_at(req.started_at),
        )
        self._workers_by_conn[conn_id] = entry
        self._conn_by_instance[instance_id] = conn_id

        return RegisterOutcome(
            ok=True,
            instance_id=instance_id,
            assigned_label=label,
            resumed=False,
            superseded=superseded or bool(evicted),
            evicted=evicted,
        )

    def finalize_pending_registration(self, conn_id: str) -> RegisterOutcome | None:
        """ADR-0005 C1=(b)：liveness probe 後の保留登録を確定する。

        Qt 配線層が incumbent へ ping を撃ち、LIVENESS_PROBE_SECONDS 経過後に
        呼ぶ。その時点で同じ label の active な entry があれば**真の衝突**として
        reject、無ければ（incumbent の接続が切れた）SUPERSEDE 登録する。

        見るのは pong ではなく、つながっているかどうか。pong は QGIS の GUI
        スレッドが返すので、重い処理で忙しいだけの QGIS からも返らない。落ちた
        QGIS の接続は OS が閉じるので、ここまでに切断として届いている。
        待っている間に登録した・つなぎ直した entry も見るよう、判定は最初から
        やり直す。

        Returns:
            確定 outcome。保留が見つからない（newcomer 切断等）場合は None。
        """
        req = self._pending.pop(conn_id, None)
        if req is None:
            return None
        return self._register(conn_id, req, probed=True)

    def _reject(self, req: RegisterRequest, error: Error) -> RegisterOutcome:
        """登録を断る。launch_token 付きなら、断ったことを覚えておく（#13）。

        token の形式自体が不正な登録は、覚えても照合に使えないので覚えない。
        """
        token = req.launch_token
        if token and validate_launch_token(token).ok:
            self._rejected.pop(token, None)
            self._rejected[token] = (
                RejectedRegistration(
                    launch_token=token,
                    pid=req.pid,
                    label=req.label,
                    code=error_code_value(error.code),
                    message=error.message,
                ),
                self._clock(),
            )
            while len(self._rejected) > REJECTED_REGISTRATIONS_MAX:
                self._rejected.popitem(last=False)
        return RegisterOutcome(ok=False, error=error)

    def abandon_launch(self, token: str) -> None:
        """この launch_token の QGIS を、起こした側がもう待っていない（#16）。

        以後この token の登録は断る。最近の ``ABANDONED_LAUNCHES_MAX`` 件を
        ``ABANDONED_LAUNCH_SECONDS`` の間だけ覚える。形式の不正な token は無視する。
        """
        if not token or not validate_launch_token(token).ok:
            return
        self._abandoned.pop(token, None)
        self._abandoned[token] = self._clock()
        while len(self._abandoned) > ABANDONED_LAUNCHES_MAX:
            self._abandoned.popitem(last=False)

    def is_launch_abandoned(self, token: str) -> bool:
        at = self._abandoned.get(token)
        if at is None:
            return False
        if self._clock() - at > ABANDONED_LAUNCH_SECONDS:
            del self._abandoned[token]
            return False
        return True

    def list_rejected(self) -> list[RejectedRegistration]:
        """断った登録を古い順に返す（#13）。``rejected_ago`` は今からの経過秒。"""
        now = self._clock()
        return [
            RejectedRegistration(
                launch_token=rec.launch_token,
                pid=rec.pid,
                label=rec.label,
                code=rec.code,
                message=rec.message,
                rejected_ago=round(now - at, 1),
            )
            for rec, at in self._rejected.values()
        ]

    def cancel_pending_registration(self, conn_id: str) -> None:
        """保留中の登録を破棄する（newcomer が probe 中に切断した場合等）。"""
        self._pending.pop(conn_id, None)

    def _try_resume(self, conn_id: str, req: RegisterRequest) -> RegisterOutcome | None:
        """grace 中の entry と一致すれば resume。なければ None（ADR-0005 D2/D6）。

        一致条件（pid は使わない）:
            1. ``launch_token`` 一致（同一 launch helper 起動プロセスの再接続。
               token は 1 プロセス内で不変かつ一意なので理想的な resume キー）。
            2. ``previous_instance_id`` 一致（token 無し worker。瞬断→同一
               プロセスの再接続）。推測できない乱数で、登録した本人だけが持つ。
               label は、明示されていて登録時と違うときだけ別物とみなす
               （自動の label は開いたプロジェクトで変わり、suffix で付いた
               label は申告した label と違うので、そろうことを求めない）。
               前の登録の返事を受け取れずに切れた Worker は id を知らないので、
               pid と動き始めた時刻の一致でも見分ける。
        """
        launch_token = req.launch_token
        prev_entry: WorkerEntry | None = None

        # 1. launch_token 一致（grace 中のみ）
        if launch_token:
            for e in self._workers_by_conn.values():
                if (
                    e.disconnected_at is not None
                    and e.launch_token is not None
                    and e.launch_token == launch_token
                ):
                    prev_entry = e
                    break

        # 2. 同じ Worker の登録（grace 中のみ）
        if prev_entry is None:
            for e in self._workers_by_conn.values():
                if e.disconnected_at is not None and _is_same_worker(req, e):
                    prev_entry = e
                    break

        if prev_entry is None:
            return None
        return self._resume(conn_id, req, prev_entry)

    def _resume(
        self, conn_id: str, req: RegisterRequest, prev_entry: WorkerEntry
    ) -> RegisterOutcome:
        """``prev_entry`` を、つなぎ直した接続 ``conn_id`` に移す。"""
        # conn_id を更新し active に復帰。ADR-0005 H-2: 2 つの index
        # (_workers_by_conn / _conn_by_instance) を不整合窓なしで張り替える。
        # 旧 conn を pop → entry を変異 → 新 conn で両 index を同時に張り直す。
        old_conn = prev_entry.conn_id
        self._workers_by_conn.pop(old_conn, None)
        prev_entry.conn_id = conn_id
        prev_entry.disconnected_at = None
        prev_entry.last_seen_at = self._clock()
        # 残すと、つなぎ直した直後の sweep が「長く応答が無い」とみなしてまた閉じる
        prev_entry.unresponsive_since = None
        # 切れている間に開いたプロジェクト
        prev_entry.project = req.project
        self._workers_by_conn[conn_id] = prev_entry
        self._conn_by_instance[prev_entry.instance_id] = conn_id

        return RegisterOutcome(
            ok=True,
            instance_id=prev_entry.instance_id,
            assigned_label=prev_entry.label,
            resumed=True,
        )

    def _suggest_alternate_label(self, label: str) -> str:
        """衝突時の代替 label を提案。`{label} (2)`, `(3)`, ... の順で空きを探す。

        長い label は、番号を足しても上限を超えないように後ろを切る。
        """
        used = {e.label for e in self._workers_by_conn.values()}
        for n in itertools.count(2):
            number = f" ({n})"
            candidate = label[: LABEL_MAX_LENGTH - len(number)].rstrip() + number
            if candidate not in used:
                return candidate
        raise AssertionError("unreachable")  # pragma: no cover

    def _free_auto_label(self, label: str, req: RegisterRequest) -> str:
        """自動の label。ほかの QGIS が使っていれば番号を足す。

        同じ pid の切れた登録は、落ちて起こし直した同じ QGIS のものとみなして譲り受ける。
        """
        taken = any(
            e.label == label and (e.disconnected_at is None or e.pid != (req.pid or 0))
            for e in self._workers_by_conn.values()
        )
        return self._suggest_alternate_label(label) if taken else label

    def register_client(self, conn_id: str) -> None:
        self._clients.add(conn_id)

    # ----- 切断 -----

    def disconnect_worker(self, conn_id: str) -> None:
        """Worker 切断：grace 期間開始（即削除しない）。"""
        # probe 中の newcomer が切断したら保留登録を破棄（C1=(b)）。
        self._pending.pop(conn_id, None)
        entry = self._workers_by_conn.get(conn_id)
        if entry is None:
            return
        if entry.disconnected_at is None:
            entry.disconnected_at = self._clock()

    def bye_worker(self, conn_id: str) -> None:
        """Worker からの明示的 bye：grace を経ずに即削除。"""
        self._pending.pop(conn_id, None)
        entry = self._workers_by_conn.pop(conn_id, None)
        if entry is not None:
            self._conn_by_instance.pop(entry.instance_id, None)

    def disconnect_client(self, conn_id: str) -> None:
        self._clients.discard(conn_id)

    def mark_seen(self, conn_id: str) -> bool:
        """ADR-0005 D5: 生存確認（pong 受信等）で last_seen_at を更新する。

        Qt 配線層が QWebSocket の pong / 任意の受信フレームで呼ぶ想定。
        未知 conn_id は無視（既に切断・evict 済みなら何もしない）。
        unresponsive だった entry はここで active に復帰する。

        Returns:
            unresponsive から復帰したなら True（Qt 層がログに使う）。
        """
        entry = self._workers_by_conn.get(conn_id)
        if entry is None or entry.disconnected_at is not None:
            return False
        entry.last_seen_at = self._clock()
        recovered = entry.unresponsive_since is not None
        entry.unresponsive_since = None
        return recovered

    def sweep_unresponsive(self, timeout_s: float = HEARTBEAT_TIMEOUT_SECONDS) -> list[str]:
        """ADR-0005 D5: ハートビート途絶の active entry に unresponsive の印を付ける。

        切断扱いにはしない。entry は active のまま list_instances に
        ``state="unresponsive"`` で出続け、selector 解決もルーティングも
        受け付ける。GUI スレッドが塞がっているだけなら、ループが空いて pong か
        返事が届いた時点で `mark_seen` が印を外す。

        kill -9 等の half-open は `sweep_unresponsive_expired` が
        UNRESPONSIVE_CLOSE_SECONDS 後に拾う。同 label 再起動はそれを待たずに
        済む — 落ちた QGIS の接続は OS が閉じるので、C1=(b) の liveness probe の
        間に切断として届き、SUPERSEDE で継承される。

        Returns:
            今回新たに unresponsive にした instance_id 一覧。
        """
        now = self._clock()
        flagged: list[str] = []
        for entry in self._workers_by_conn.values():
            if entry.disconnected_at is not None or entry.unresponsive_since is not None:
                continue
            # ADR-0005 H-3: last_seen_at 未設定は「一度も生存確認できていない」
            # = 即 stale 扱い（永久免除の穴を塞ぐ）。
            last_seen = entry.last_seen_at if entry.last_seen_at is not None else 0.0
            if now - last_seen >= timeout_s:
                entry.unresponsive_since = now
                flagged.append(entry.instance_id)
        return flagged

    def sweep_unresponsive_expired(
        self, close_after_s: float = UNRESPONSIVE_CLOSE_SECONDS
    ) -> list[str]:
        """unresponsive が長引いた entry を切断扱い（grace）にする。

        Qt 配線層は戻り値の conn_id のソケットを **閉じる** こと。half-open
        なら後始末になり、実は生きていた Worker にはループが空いた時点で
        `disconnected` が届いて自動再接続が走る（閉じなければ、Hub からは
        消えたのに Worker は繋がっているつもりのままになる）。

        Returns:
            grace に落とした entry の conn_id 一覧。
        """
        now = self._clock()
        to_close: list[str] = []
        for conn_id, entry in self._workers_by_conn.items():
            if entry.disconnected_at is not None or entry.unresponsive_since is None:
                continue
            if now - entry.unresponsive_since >= close_after_s:
                entry.disconnected_at = now
                to_close.append(conn_id)
        return to_close

    def sweep_expired(self) -> list[str]:
        """grace を超過した entry を削除し、削除した instance_id 一覧を返す。"""
        now = self._clock()
        removed: list[str] = []
        for conn_id in list(self._workers_by_conn.keys()):
            entry = self._workers_by_conn[conn_id]
            if entry.disconnected_at is None:
                continue
            if now - entry.disconnected_at >= GRACE_SECONDS:
                del self._workers_by_conn[conn_id]
                self._conn_by_instance.pop(entry.instance_id, None)
                removed.append(entry.instance_id)
        return removed

    # ----- クエリ -----

    def active_worker_count(self) -> int:
        """disconnected_at is None のものだけを数える（ADR-0001 §4）。"""
        return sum(1 for e in self._workers_by_conn.values() if e.disconnected_at is None)

    def client_count(self) -> int:
        return len(self._clients)

    def has_grace_held_workers(self) -> bool:
        return any(e.disconnected_at is not None for e in self._workers_by_conn.values())

    def should_idle_shutdown(self) -> bool:
        """idle 自動終了条件：active Worker 0 かつ Client 0。

        ADR-0005 H3: ただし grace entry が 1 件でも残っている間は抑止する
        （ADR-0001 §4 の旧ルールを上書き）。kill→再起動の谷間で Hub が自殺
        して grace entry を失い SUPERSEDE / sticky / registered_seq が飛ぶのを
        防ぐ。誰も戻らなければ grace 満了（最長 GRACE 秒）後に通常終了する。
        """
        if self.has_grace_held_workers():
            return False
        return self.active_worker_count() == 0 and self.client_count() == 0

    def list_instances(self, *, include_disconnected: bool = False) -> list[InstanceInfo]:
        """切断されていない Worker を InstanceInfo 化して返す。

        unresponsive（TCP は繋がっているが pong が返らない）も含める。
        ``state`` で区別し、``last_seen_ago`` で最後の応答からの経過秒を出す。
        grace 中（切断済み）の entry は ``include_disconnected=True`` のときだけ
        ``state="disconnected"`` と ``grace_expires_in`` 付きで出す。
        """
        now = self._clock()
        out: list[InstanceInfo] = []
        for entry in self._workers_by_conn.values():
            if entry.disconnected_at is not None and not include_disconnected:
                continue
            out.append(self._to_info(entry, now))
        return out

    def _to_info(self, entry: WorkerEntry, now: float) -> InstanceInfo:
        if entry.disconnected_at is not None:
            state = "disconnected"
            grace_expires_in: float | None = round(
                max(0.0, GRACE_SECONDS - (now - entry.disconnected_at)), 1
            )
        else:
            state = "unresponsive" if entry.unresponsive_since is not None else "active"
            grace_expires_in = None
        return InstanceInfo(
            instance_id=entry.instance_id,
            label=entry.label,
            pid=entry.pid,
            project=entry.project,
            launch_token=entry.launch_token,
            source_fingerprint=entry.source_fingerprint,
            package_version=entry.package_version,
            registered_seq=entry.registered_seq,
            registered_at=entry.registered_at,
            label_explicit=entry.label_explicit,
            state=state,
            last_seen_ago=(
                None if entry.last_seen_at is None else round(now - entry.last_seen_at, 1)
            ),
            grace_expires_in=grace_expires_in,
        )

    def update_worker_project(self, conn_id: str, project: str | None) -> bool:
        """Worker からの update_info で project を差し替える。

        register は plugin ロード時の 1 回きりなので、その後に開いた
        プロジェクトはこれでしか追えない（selector の project tier と
        list_instances の表示の両方に効く）。切断済み entry は無視。
        """
        entry = self._workers_by_conn.get(conn_id)
        if entry is None or entry.disconnected_at is not None:
            return False
        entry.project = project
        return True

    def find_worker_conn(self, instance_id: str) -> str | None:
        """instance_id からルーティング先 conn_id を引く（active のみ）。"""
        conn_id = self._conn_by_instance.get(instance_id)
        if conn_id is None:
            return None
        entry = self._workers_by_conn.get(conn_id)
        if entry is None or entry.disconnected_at is not None:
            return None
        return conn_id

    # ----- selector 解決 -----

    def resolve_instance(self, selector: str | None) -> ResolveOutcome:
        """selector 文字列から instance_id を解決（ADR-0005 D6 最終形）。

        解決順：`launch_token` → `@label` → label → instance_id →
        project（`project_matches`）。`pid` 一致は廃止（pid を identity から外したため）。
        selector=None は active が 1 台のみなら自動選択、複数なら ambiguous。
        """
        actives = [e for e in self._workers_by_conn.values() if e.disconnected_at is None]
        graces = [e for e in self._workers_by_conn.values() if e.disconnected_at is not None]

        # selector 未指定
        if selector is None:
            if len(actives) == 0:
                if graces:
                    return self._disconnected_outcome(graces)
                return self._not_found_outcome("No active instances")
            if len(actives) == 1:
                return ResolveOutcome(ok=True, instance_id=actives[0].instance_id)
            return self._ambiguous_outcome(actives)

        # ADR-0005 H-1: 解決順は共有純関数 select_by_selector に一本化。
        matched = select_by_selector(selector, actives)
        if matched:
            return self._single_or_error(matched, selector)

        # active には無いが grace 中に居る → 「知らない selector」ではなく
        # 「居たが切断中」。待てば戻るのか selector が違うのかを呼び出し側が
        # 即決できるよう、別コードで残り猶予を添える。
        in_grace = select_by_selector(selector, graces)
        if in_grace:
            return self._disconnected_outcome(in_grace)

        return self._not_found_outcome(f"No instance matches {selector!r}")

    def _single_or_error(self, matched: list[WorkerEntry], selector: str) -> ResolveOutcome:
        if len(matched) == 1:
            return ResolveOutcome(ok=True, instance_id=matched[0].instance_id)
        if len(matched) == 0:
            return self._not_found_outcome(f"No instance matches {selector!r}")
        return self._ambiguous_outcome(matched)

    def _not_found_outcome(self, message: str) -> ResolveOutcome:
        return ResolveOutcome(
            ok=False,
            error=Error(code=ErrorCode.INSTANCE_NOT_FOUND, message=message),
        )

    def _disconnected_outcome(self, entries: list[WorkerEntry]) -> ResolveOutcome:
        now = self._clock()
        infos = [self._to_info(e, now) for e in entries]
        first = infos[0]
        return ResolveOutcome(
            ok=False,
            error=Error(
                code=ErrorCode.INSTANCE_DISCONNECTED,
                message=(
                    f"Instance '{first.label}' disconnected "
                    f"{first.last_seen_ago if first.last_seen_ago is not None else '?'}s "
                    f"after its last heartbeat; the Hub keeps its registration for "
                    f"{first.grace_expires_in}s more in case it reconnects"
                ),
                details={
                    "instances": [
                        {
                            "instance_id": i.instance_id,
                            "label": i.label,
                            "pid": i.pid,
                            "project": i.project,
                            "last_seen_ago": i.last_seen_ago,
                            "grace_expires_in": i.grace_expires_in,
                        }
                        for i in infos
                    ]
                },
            ),
        )

    def _ambiguous_outcome(self, matched: list[WorkerEntry]) -> ResolveOutcome:
        return ResolveOutcome(
            ok=False,
            error=Error(
                code=ErrorCode.INSTANCE_AMBIGUOUS,
                message="Multiple instances match",
                details={
                    "candidates": [
                        {
                            "instance_id": e.instance_id,
                            "label": e.label,
                            "pid": e.pid,
                            "project": e.project,
                        }
                        for e in matched
                    ]
                },
            ),
        )
