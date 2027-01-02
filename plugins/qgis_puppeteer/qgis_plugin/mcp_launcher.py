"""Claude から MCP gateway を起こすための、固定の起動ファイル（ADR-0008 D4・D5）。

プラグインは QGIS のプロファイルの中に入るので、QGIS の版やプロファイルを複数使うと
gateway も Python も複数できる。Claude の設定にはユーザーごとに 1 つの決まったパスを
書いてもらい、その中身（どの QGIS の Python で、どのプラグインの gateway を起こすか）を
プラグインが保つ。

書き換えるかは、いま指しているものを見て決める（``update_launcher``）。起動ファイルの
中に、指している先を JSON の注釈として書いておく。ファイルを 1 つにするので、QGIS が
同時に 2 つ起きても、中身が食い違うことがない。

PyQt には依らない。
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shlex
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from qgis_puppeteer._version import __version__
from qgis_puppeteer.hub_file import _replace_with_retry

from .plugin_helpers import _QGIS_PUPPETEER_ROOT, _resolve_hub_python

logger = logging.getLogger(__name__)

MCP_SERVER_NAME = "qgis-puppeteer"
_MARK = "qgis-puppeteer-launcher:"
# 別の Python のための設定。残すと、gateway が別の標準ライブラリやパッケージを読む。
# PYTHONINSPECT は、gateway が終わっても Python が残る
_PYTHON_ENV = (
    "PYTHONHOME",
    "PYTHONPATH",
    "PYTHONPLATLIBDIR",
    "PYTHONEXECUTABLE",
    "PYTHONINSPECT",
)


@dataclass(frozen=True)
class LauncherTarget:
    """起動ファイルの指す先。"""

    python: str
    script: str
    version: str

    def exists(self) -> bool:
        return Path(self.python).is_file() and Path(self.script).is_file()


def launcher_path(env: Mapping[str, str] = os.environ, platform: str = sys.platform) -> Path:
    """起動ファイルの場所。どの QGIS・どのプロファイルからも同じ。

    Hub ファイルと違ってログアウトで消えては困るので、POSIX でも残る場所に置く。
    """
    home = Path.home()
    if platform == "win32":
        base = Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local")
        return base / "qgis_puppeteer" / "mcp.cmd"
    if platform == "darwin":
        return home / "Library" / "Application Support" / "qgis_puppeteer" / "mcp"
    # 相対パスは無視する（XDG の決まり）
    data_home = env.get("XDG_DATA_HOME", "")
    base = Path(data_home) if os.path.isabs(data_home) else home / ".local" / "share"
    return base / "qgis_puppeteer" / "mcp"


def find_gateway_python() -> Path | None:
    """gateway を起こす Python。

    gateway は標準ライブラリしか使わないので、Qt の場所を整える QGIS の bat は通さず、
    QGIS に付いてくる python.exe を直接使う（bat より速く、引数も崩れない）。見つからない
    ときと Windows のほかでは、Hub と同じ探し方をする。
    """
    if sys.platform == "win32":
        for prefix in (sys.base_exec_prefix, sys.exec_prefix):
            python = Path(prefix) / "python.exe"
            if python.is_file():
                return python
    return _resolve_hub_python()


def own_target() -> LauncherTarget | None:
    """この QGIS とこのプラグインを指す起動先。Python が見つからなければ None。"""
    python = find_gateway_python()
    if python is None:
        return None
    script = _QGIS_PUPPETEER_ROOT / "_mcp_bootstrap.py"
    return LauncherTarget(python=str(python), script=str(script), version=__version__)


def render_launcher(target: LauncherTarget, platform: str = sys.platform) -> bytes:
    """起動ファイルの中身。"""
    # ASCII だけの JSON にする。% は、cmd が注釈の中でも変数として読むので避ける
    info = json.dumps(asdict(target)).replace("%", "\\u0025")
    if platform != "win32":
        # -I は使わない。macOS の QGIS の python3 は、PYTHONHOME を入れて本体を起こす包みで、
        # -I だとそれが無視され、標準ライブラリが見つからない。代わりに -I の守りを分けて持つ：
        # 利用者の PYTHON* は包みが動く前に消し、ユーザーの site-packages は -s で外し、
        # スクリプトのフォルダは _mcp_bootstrap.py が sys.path から外す
        command = f"exec {shlex.quote(target.python)} -s {shlex.quote(target.script)}"
        clean = f"unset {' '.join(_PYTHON_ENV)}"
        return f'#!/bin/sh\n# {_MARK} {info}\n{clean}\n{command} "$@"\n'.encode()
    python = target.python.replace("%", "%%")
    # 実行中にこのファイルが書き換わっても、cmd が続きの行を読みに来ないように、
    # exit まで 1 行に書く（call は、終了コードを実行が終わってから読むため）
    body = f'@"{python}" -I {_script_argument(target.script)} %* & call exit /b %%errorlevel%%\r\n'
    head = f"@rem {_MARK} {info}\r\n".encode("ascii")
    if body.isascii():
        return head + body.encode("ascii")
    # Python のパスは cmd が読むので、ASCII では書けない。端末の文字コードは人や親の
    # プロセスが変えていることがあるので、書いた文字コードに合わせてから読ませる
    encoding, code_page = _oem_code_page()
    with contextlib.suppress(UnicodeError):
        encoded = body.encode(encoding)
        if encoded.decode(encoding) == body:
            return head + f"@chcp {code_page} >nul\r\n".encode("ascii") + encoded
    return head + b"@chcp 65001 >nul\r\n" + body.encode("utf-8")


def _script_argument(script: str) -> str:
    """cmd に書く、Python に ``script`` を動かさせる引数。いつも ASCII。

    cmd は、このファイルを端末の文字コードで読む。ASCII でない文字をそのまま書くと、
    書いたときと違う文字コードの端末（UTF-8 にした端末など）では別の名前になるので、
    Python の文字列の書き方（``\\u5730``）にして渡す。
    """
    if script.isascii():
        return '"{}"'.format(script.replace("%", "%%"))
    text = script.encode("unicode_escape").decode("ascii")
    text = text.replace("'", r"\x27").replace("%", r"\x25")
    return f"-c \"import runpy; runpy.run_path('{text}', run_name='__main__')\""


def _oem_code_page() -> tuple[str, int]:
    """Windows の既定の端末の文字コード。Windows のほかでは UTF-8。"""
    if sys.platform != "win32":
        return "utf-8", 65001
    import ctypes

    return "oem", ctypes.windll.kernel32.GetOEMCP()


def read_target(path: Path) -> LauncherTarget | None:
    """起動ファイルの指す先。無い・読めない・こちらの書いたものでないなら None。"""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    for line in data.splitlines()[:3]:
        _, mark, info = line.partition(_MARK.encode("ascii"))
        if mark:
            try:
                return LauncherTarget(**{k: str(v) for k, v in json.loads(info).items()})
            except (ValueError, TypeError, AttributeError):
                return None
    return None


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version.split("+")[0])[:3])


def update_launcher(path: Path, mine: LauncherTarget, *, take_over: bool = True) -> bool:
    """必要なら、起動ファイルを ``mine`` に向けて書く。書いたら True。

    ほかのプラグインを指しているときは、次のどちらかでなければ触らない：

    - 指している Python か gateway がもう無い
    - 自分の版のほうが新しい（プロファイルごとに版が違うとき、古いほうへ戻さない）。
      ``take_over=False`` なら、新しくても触らない

    Raises:
        OSError: 書けない
    """
    data = render_launcher(mine)
    current = read_target(path)
    if current is not None:
        if current.script == mine.script:
            with contextlib.suppress(OSError):
                if path.read_bytes() == data:
                    return False
        elif current.exists() and not (
            take_over and _version_key(mine.version) > _version_key(current.version)
        ):
            return False
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o700)
        _replace_with_retry(Path(tmp), path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return True


def refresh_launcher(*, take_over: bool = True) -> Path | None:
    """起動ファイルを確かめ、使えるなら場所を返す。

    QGIS の起動時は ``take_over=False`` で、無い・壊れている・指す先が消えたときだけ
    自分に向ける。Hub につながったら ``take_over=True`` で、自分の版が新しければ向け直す。
    Hub に断られる版へ向けると、次に始めた Claude のセッションが、動いている QGIS にも
    つながらなくなる。

    失敗しても QGIS の操作には関わらないので、ログに残すだけにする。
    """
    path = launcher_path()
    mine = own_target()
    if mine is None:
        logger.warning("No Python found to run the MCP gateway; %s was not updated", path)
    else:
        try:
            if update_launcher(path, mine, take_over=take_over):
                logger.info("MCP launcher %s now runs %s", path, mine.script)
        except OSError:
            logger.warning("Could not write the MCP launcher %s", path, exc_info=True)
    return path if path.is_file() else None


def desktop_config(path: Path, platform: str = sys.platform) -> str:
    """Claude Desktop の ``claude_desktop_config.json`` に書く内容。

    Windows では cmd を通す。クライアントによっては .cmd を直接起こせない。
    """
    server: dict[str, object] = {"command": str(path), "args": []}
    if platform == "win32":
        server = {"command": "cmd", "args": ["/c", str(path)]}
    return json.dumps({"mcpServers": {MCP_SERVER_NAME: server}}, ensure_ascii=False, indent=2)


def python_setup_command(plugin_folder: Path, platform: str = sys.platform) -> str:
    """テストやスクリプトの Python 環境を、このプラグインにつなぐコマンド（ADR-0008 D7）。"""
    return (
        f"python -I {_quoted(plugin_folder / 'for_python' / 'qgis_puppeteer_setup.py', platform)}"
    )


def _quoted(path: Path, platform: str) -> str:
    # 二重引用符は cmd・PowerShell・Git Bash のどれでも通る
    return f'"{path}"' if platform == "win32" else shlex.quote(str(path))


def claude_code_command(path: Path, platform: str = sys.platform) -> str:
    """Claude Code に登録するコマンド。"""
    return f"claude mcp add --scope user {MCP_SERVER_NAME} -- {_quoted(path, platform)}"
