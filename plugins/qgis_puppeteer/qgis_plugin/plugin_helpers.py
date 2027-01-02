"""plugin.py の PyQt5 非依存ヘルパ群。

QGIS / PyQt5 を import せずに単体テストできるよう、`plugin.py` から分離した。
Python interpreter の解決、Hub subprocess 用 command/env の構築などを
ここに集約する。

## 分離の理由

`plugin.py` は `from qgis_puppeteer.worker import Worker` を top-level で
import するため、`PyQt5` を必要とする。テスト
（`tests/plugin/`）で毎回 PyQt5 を準備
するのは手間なので、ロジックだけこのモジュールに切り出している。
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
from collections.abc import Callable, Collection, Iterable, Mapping
from pathlib import Path
from typing import Any

from qgis_puppeteer.hub_file import ENV_HUB_FILE
from qgis_puppeteer.hub_spawn import hub_spawn_log_path
from qgis_puppeteer.launcher import ENV_CLOSE_IF_UNREGISTERED
from qgis_puppeteer.qgis_env import find_qgis_python_launcher

logger = logging.getLogger(__name__)

# ==============================================================
# パス定数（plugin.py と共有）
# ==============================================================

# このファイル = `<plugins>/qgis_puppeteer/qgis_plugin/plugin_helpers.py`。
# プラグインは `qgis_puppeteer` パッケージそのものなので、パッケージの場所を
# 探しに行く必要はない。すぐ上のディレクトリがその実体。
_PLUGIN_DIR = Path(__file__).resolve().parent
_QGIS_PUPPETEER_ROOT = _PLUGIN_DIR.parent


# ==============================================================
# 環境変数キー・既定値
# ==============================================================

# Hub subprocess を起動する launcher（bat / exe どちらでも可）の上書き指定。
# 主にデバッグ・テスト用。実プラグイン運用では OSGEO4W_ROOT 経由で自動解決する。
ENV_HUB_PYTHON = "QPUPPETEER_HUB_PYTHON"
ENV_HUB_LOG_FILE = "QPUPPETEER_HUB_LOG_FILE"
# Hub 起動時に bootstrap が読む追加 sys.path（OS 区切りで連結）。
# `PYTHONPATH` は QGIS 同梱 `python-qgis-ltr.bat` 配下の `etc/ini/python3.bat`
# が `SET PYTHONPATH=` で消去するため、それを回避するための独自 env。
# `_hub_bootstrap.py` がこの env を読んで自身の sys.path に prepend する。
ENV_HUB_EXTRA_SYSPATH = "QPUPPETEER_HUB_EXTRA_SYSPATH"
# 1 なら、テストの QGIS で OS のダイアログの代わりに Qt のダイアログを使う
ENV_QT_DIALOGS = "QPUPPETEER_QT_DIALOGS"

# QGIS 同梱の Python launcher (`python-qgis-ltr.bat` / `python-qgis.bat`) 探索ロジックは
# `qgis_puppeteer.qgis_env.find_qgis_python_launcher()` に集約済み。
# `_resolve_hub_python` はそれを呼び、プラグイン固有のフォールバックを足す。

# Python interpreter 推測時に「これは python 系バイナリ」と判定する stem 一覧。
# `Path(sys.executable).stem.lower()` がここに含まれれば python と判断する。
_PYTHON_STEMS = frozenset({"python", "python3", "pythonw", "python3w", "pythonw3"})

# Python 実行ファイル兄弟検索時の候補名（`python-qgis-ltr.bat` が使えない
# 環境でのフォールバック用）。`pythonw.exe` は GUI subsystem 版でコンソールが
# 出ないため Windows では優先する。
_PYTHON_CANDIDATE_NAMES = (
    "pythonw.exe",
    "python3.exe",
    "python.exe",
    "pythonw",
    "python3",
    "python",
)


# ==============================================================
# Python interpreter 解決
# ==============================================================


def _is_python_executable(path: Path) -> bool:
    """basename の stem が python 系バイナリかどうか判定する。

    `python`, `python3`, `pythonw`, `python3.11` などを True に、
    `qgis-bin`, `qgis-ltr-bin` などを False にしたい。
    """
    stem = path.stem.lower()
    if stem in _PYTHON_STEMS:
        return True
    # `python3.11` などバージョン付き
    return stem.startswith("python3.") or stem.startswith("python2.")


def _find_python_in_dir(directory: Path) -> Path | None:
    """指定ディレクトリで python 実行ファイル候補を順に探す。"""
    if not directory.is_dir():
        return None
    for name in _PYTHON_CANDIDATE_NAMES:
        candidate = directory / name
        if candidate.is_file():
            return candidate
    return None


def _resolve_hub_python() -> Path | None:
    """Hub subprocess を起動する launcher（QGIS 同梱の bat か Python exe）を解決する。

    QGIS プラグイン内では `sys.executable = qgis-ltr-bin.exe` になるため、
    そのまま `subprocess.Popen` すると新しい QGIS プロセスが立ち上がってしまう
    （かつ引数 `9876` が "プロジェクトファイルパス" として解釈される）。
    明示的に launcher のパスを見つけて使う必要がある。

    QGIS 環境下では QGIS 同梱の bat（LTR 版は `python-qgis-ltr.bat`、通常版は
    `python-qgis.bat`）を優先する：これを使うと QGIS が
    `QT_PLUGIN_PATH` / `GDAL_DATA` / `PROJ_LIB` / `PYTHONPATH` 等を正しくセット
    した上で Python を起動してくれるので、Hub subprocess 側でも PyQt5 / GDAL /
    PROJ がそのまま使える。

    優先順：
        1. QGIS 同梱の bat — `qgis_puppeteer.qgis_env.find_qgis_python_launcher()`
           に委譲。`QPUPPETEER_HUB_PYTHON` env 上書き → `OSGEO4W_ROOT/bin/` →
           `sys.executable` 兄弟、の順で探す（OSS 共通ロジック）
        2. `sys.executable` の basename が python 系なら → そのまま
           （QGIS 外で単体実行した場合、pytest 実行中なども該当。プラグイン固有
           のフォールバックなので OSS 側には置かない）
        3. `sys.executable` の親ディレクトリの `python.exe` / `python3.exe` 等
           — OSGeo4W の qgis-ltr-bin.exe と同じディレクトリに Python があるレイアウト
        4. その下の `bin` — macOS の QGIS.app（`Contents/MacOS/QGIS` に対して
           `Contents/MacOS/bin/python3`）

    見つからない場合は `None` を返す（auto-spawn は無効化する）。
    """
    # 1. QGIS 公式の Python launcher（OSS 共通の探索ロジックに委譲）。
    #    QPUPPETEER_HUB_PYTHON env による上書きはこの呼び出しの中で処理される。
    launcher = find_qgis_python_launcher(override_env=ENV_HUB_PYTHON)
    if launcher is not None:
        return launcher

    # 2. sys.executable が python 系ならそれ（プラグイン固有フォールバック）
    exe = Path(sys.executable)
    if _is_python_executable(exe) and exe.is_file():
        return exe

    # 3. sys.executable の兄弟（プラグイン固有フォールバック）
    sibling = _find_python_in_dir(exe.parent)
    if sibling is not None:
        return sibling

    # 4. macOS の QGIS.app
    return _find_python_in_dir(exe.parent / "bin")


# ==============================================================
# Hub subprocess 用 command / env
# ==============================================================


# `_hub_bootstrap.py` の絶対パス。プラグインと同じ `qgis_puppeteer` の中にある
# ので、Hub はプラグインと同じコピーで動く。
_HUB_BOOTSTRAP = _QGIS_PUPPETEER_ROOT / "_hub_bootstrap.py"


def _build_hub_spawn_command(python: Path, hub_file: Path) -> list[str]:
    """Hub subprocess 起動コマンドを構築する（``--hub-file`` に書かせる。ポートは OS が選ぶ）。

    `python -m qgis_puppeteer.hub` ではなく bootstrap スクリプトをフルパスで
    渡す：`python-qgis-ltr.bat` 配下の `etc/ini/python3.bat` が
    `SET PYTHONPATH=` で親プロセスの PYTHONPATH を消去するため、
    `-m` 方式では `ModuleNotFoundError: No module named 'qgis_puppeteer'` で
    即死する。bootstrap が自分自身の位置から sys.path を組み立て直し、
    さらに `QPUPPETEER_HUB_EXTRA_SYSPATH` env から追加パスを引き継ぐ。

    Hub は QGIS とは別のフォルダで動くので、どのパスも絶対にする。
    """
    return [
        os.path.abspath(python),
        str(_HUB_BOOTSTRAP),
        "--hub-file",
        os.path.abspath(hub_file),
    ]


def _build_hub_spawn_env() -> dict[str, str]:
    """Hub subprocess に渡す環境変数を構築する。

    親プロセスの `sys.path` を独自 env `QPUPPETEER_HUB_EXTRA_SYSPATH` に
    OS 区切りで連結して詰める。bootstrap (`_hub_bootstrap.py`) がこの env を
    読んで自身の `sys.path` に prepend する。

    `PYTHONPATH` ではなく独自 env を使う理由:
        QGIS 同梱の `python-qgis-ltr.bat` 経由で起動すると、
        `etc/ini/python3.bat` が `SET PYTHONPATH=` で親の PYTHONPATH を
        完全消去するため、PYTHONPATH ベースで sys.path を渡す経路は
        Hub 子プロセスに届かない。

    `os.environ['PYTHONPATH']` ではなく `sys.path` を真実とする理由:
        QGIS の Python 初期化は `os.environ['PYTHONPATH']` を尊重しない
        ことがあり、`sys.path` のほうが「いま実際に import が解決される場所」
        を表している。`PYQGIS_STARTUP` 等で動的に追加されたパスもここに
        反映済み。ホストアプリ固有の path 名を qgis_puppeteer 側で知らずに
        転写できる。

    相対のパスは渡さない。QGIS の今のフォルダ（開いたプロジェクトのフォルダのことが
    ある）を指していて、Hub がそこにあるモジュールを読んでしまう。

    親の環境変数はそのまま継承する。
    """
    env = os.environ.copy()
    extra_paths = [p for p in sys.path if os.path.isabs(p)]
    env[ENV_HUB_EXTRA_SYSPATH] = os.pathsep.join(extra_paths)
    return env


def _is_external_hub(env: Mapping[str, str]) -> bool:
    """Hub を起こさずに、誰かが起こした Hub につなぐか（外部所有者モード）。

    ``QPUPPETEER_HUB_FILE`` があれば、その Hub ファイルの Hub は持ち主
    （pytest、人が常駐させた Hub など）が起こす。プラグインは起こさない。
    無ければ既定の Hub ファイルを使い、生きた Hub がいなければ起こす。
    """
    return bool(env.get(ENV_HUB_FILE))


# ==============================================================
# Hub subprocess の stdout/stderr ログ先
# ==============================================================


def _resolve_hub_log_file(hub_file: Path) -> Path:
    """Hub subprocess の stdout/stderr を受けるファイルパスを決定する。

    Hub 側には Python logger で Hub ファイルの隣の ``hub.log`` に書く経路
    （`hub._setup_logging()`）があるが、これは Python が正常に起動して
    `logging.getLogger(...)` が動いた後にしか使えない。

    一方 subprocess の stdout/stderr は、
    - import エラー (PyQt5 が無い等)
    - Qt fatal ("QWebSocketServer: failed to listen" 等)
    - 未捕捉例外の traceback
    - 起動前の Python レベルのエラー
    を拾う唯一の手段なので、**デフォルトで必ずファイルに残す** 方針にする。
    `DEVNULL` にしてしまうと、起動失敗の原因が追えなくなる。

    優先順：
        1. `QPUPPETEER_HUB_LOG_FILE` 環境変数（ユーザ明示指定）
        2. Hub ファイルの隣の ``hub.spawn.log``（既定。``hub_spawn_log_path``）
    """
    override = os.environ.get(ENV_HUB_LOG_FILE)
    if override:
        return Path(override)
    return hub_spawn_log_path(hub_file)


# ==============================================================
# Extension discovery
# ==============================================================

# puppeteer_api モジュールが公開すべき関数名。
EXTENSION_ENTRY_POINT = "build_handlers"
# discover 時に読み込むモジュールの suffix。
EXTENSION_MODULE_NAME = "puppeteer_api"

# Handler の型（Worker.register_handler の期待シグネチャに合わせる）。
# 実際の Handler 型は qgis_puppeteer.worker_state.Handler と同じだが、
# ここでは PyQt5 非依存を保つため Any で扱う。
DiscoveredHandler = Callable[[dict[str, Any]], Any]
RegisterFn = Callable[[str, DiscoveredHandler], None]


def discover_extensions(
    plugin_names: Iterable[str],
    iface: Any,
    register: RegisterFn,
    *,
    skip: str = "qgis_puppeteer",
    known: Collection[tuple[str, str]] = (),
) -> list[tuple[str, str]]:
    """各 QGIS プラグインの `puppeteer_api` モジュールを discover して登録する。

    相手から登録させずにこちらから探すので、相手は qgis_puppeteer を import せず、
    プラグインを読み込む順番にも左右されない。Qt 非依存で、plugin.py から
    呼ばれる際は `qgis.utils.plugins` dict を渡す。

    Args:
        plugin_names: 有効なプラグイン名の iterable（`qgis.utils.plugins` のキー）。
        iface: QGIS interface（各 extension の `build_handlers` に渡される）。
        register: `worker.register_handler` 相当の callable。
            `(command: str, handler: Callable) -> None` を期待する。
            例外を投げた場合は該当ハンドラのみ skip して discover を続行する。
        skip: 処理から除外するプラグイン名（通常は自分自身）。
        known: 前に登録した `(plugin_name, command_name)`。もう一度は登録しない。

    Returns:
        成功登録の `(plugin_name, command_name)` リスト。
    """
    registered: list[tuple[str, str]] = []
    for name in plugin_names:
        if name == skip:
            continue
        module_path = f"{name}.{EXTENSION_MODULE_NAME}"
        try:
            mod = importlib.import_module(module_path)
        except Exception as e:
            if isinstance(e, ModuleNotFoundError) and e.name in (name, module_path):
                continue  # puppeteer_api.py が無いプラグイン。その中の import の失敗は知らせる
            logger.exception("Failed to import %s", module_path)
            continue

        build = getattr(mod, EXTENSION_ENTRY_POINT, None)
        if not callable(build):
            logger.warning(
                "%s has no callable %r; skipping",
                module_path,
                EXTENSION_ENTRY_POINT,
            )
            continue

        try:
            handlers = build(iface)
        except Exception:
            logger.exception("%s.%s raised", module_path, EXTENSION_ENTRY_POINT)
            continue

        if not isinstance(handlers, dict):
            logger.warning(
                "%s.%s returned non-dict (%s); skipping",
                module_path,
                EXTENSION_ENTRY_POINT,
                type(handlers).__name__,
            )
            continue

        for command, handler in handlers.items():
            if (name, command) in known:
                continue
            if not callable(handler):
                logger.warning(
                    "%s provided non-callable handler for %r; skipping",
                    module_path,
                    command,
                )
                continue
            try:
                register(command, handler)
            except Exception:
                # register 側の検証エラー（ReservedNamespaceError 等）は
                # 当該ハンドラのみ skip して他の登録を継続する
                logger.exception(
                    "Failed to register handler %r from %s",
                    command,
                    name,
                )
                continue
            registered.append((name, command))
    return registered


# ==============================================================
# 登録を断られた QGIS
# ==============================================================

# 自分で閉じ始めてから、閉じきれずに自分を強制終了するまでの時間。閉じる手順
# （app_tools.close_qgis）は約 10 秒で諦めるので、その少し後
CLOSE_UNWANTED_QGIS_EXIT_MS = 12_000


def wants_qt_dialogs(env: Mapping[str, str]) -> bool:
    """OS のファイルダイアログの代わりに Qt のダイアログを使うか。

    Windows で ``QFileDialog.getOpenFileName`` などを既定のまま呼ぶと、OS の
    ダイアログが出る。Qt のウィジェットではないので、UI の一覧にも自動応答にも
    見えず、E2E から答えられない。``Qt.AA_DontUseNativeDialogs`` を立てると Qt の
    ダイアログになり、ほかのダイアログと同じように扱える。

    見た目と挙動が変わるので、pytest-qgis-puppeteer が起こした QGIS
    （``QPUPPETEER_LAUNCH_TOKEN`` が付く）で、``QPUPPETEER_QT_DIALOGS`` が
    ``1`` / ``true`` / ``yes`` / ``on`` のときだけ。人が普通に起こした QGIS は
    変えない。
    """
    if not env.get("QPUPPETEER_LAUNCH_TOKEN"):
        return False
    return env.get(ENV_QT_DIALOGS, "").strip().lower() in ("1", "true", "yes", "on")


def should_close_after_register_failure(instance_id: str | None, env: Mapping[str, str]) -> bool:
    """登録を断られたこの QGIS を、自分で閉じるべきか。

    pytest-qgis-puppeteer が起こした QGIS（``QPUPPETEER_CLOSE_IF_UNREGISTERED=1`` が付く）は、
    登録されなければ誰にも使われない。起こした側はもう待っていない
    （``launch_abandoned``）か、断られたことを知って pid で止めに来る。どちらでも
    残しておく理由が無いので、理由を問わず閉じる。

    ただし、一度でも登録できた QGIS は閉じない。つなぎ直しを断られた
    （Hub が起動し直した後など）だけで、テストの途中の QGIS を閉じないため。
    人が起こした QGIS は閉じない。launch_token では見分けられない（人が launcher で
    起こした QGIS にも付く）ので、専用の印だけを見る。
    """
    return instance_id is None and env.get(ENV_CLOSE_IF_UNREGISTERED) == "1"
