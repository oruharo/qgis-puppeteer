"""Hub を起こす・止める fixture。"""

from __future__ import annotations

import contextlib
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from qgis_puppeteer.hub_file import HubFileInfo
from qgis_puppeteer.hub_spawn import windows_tool_path

from pytest_qgis_puppeteer._environments import EnvironmentSpec, resolve_qgis_setting
from pytest_qgis_puppeteer._plugin.settings import hub_address, is_dev_mode, locate_setting
from pytest_qgis_puppeteer._plugin.state import (
    CONFIG_ATTR_HUB_STDERR_BUF,
    CONFIG_ATTR_HUB_STDOUT_BUF,
    DEFAULT_HUB_LISTEN_TIMEOUT_S,
    DEFAULT_QGIS_GRACEFUL_SHUTDOWN_TIMEOUT_S,
    ENV_QGIS_BIN,
    ENV_QGIS_PYTHON,
    HUB_LOG_TAIL_LINES,
    get_active_env,
)
from pytest_qgis_puppeteer._process_guard import ProcessGuard, guard
from pytest_qgis_puppeteer.automation_client import E2EAutomationClient

logger = logging.getLogger(__name__)


def _drain_pipe_to_list(stream: Any, buf: list[str]) -> None:
    """``subprocess.PIPE`` を line ごとに読んで list に append する drain thread 本体。

    spawn.py の同名関数と本質的に同じ。Hub log は session を通じて累積するため、
    ``HUB_LOG_TAIL_LINES`` を超えたら古い行を捨てる（memory 上限）。
    """
    if stream is None:
        return
    try:
        for raw in iter(stream.readline, b""):
            with contextlib.suppress(Exception):  # noqa: BLE001
                buf.append(raw.decode("utf-8", errors="replace").rstrip("\n"))
                if len(buf) > HUB_LOG_TAIL_LINES:
                    # 古い行から削る。pop(0) は O(n) だが頻度は低いので許容。
                    del buf[: len(buf) - HUB_LOG_TAIL_LINES]
    except Exception:  # noqa: BLE001 - drain thread は何があっても落とさない
        logger.debug("Hub log drain thread exited", exc_info=True)
    finally:
        with contextlib.suppress(Exception):  # noqa: BLE001
            stream.close()


def _wait_hub_ready(
    proc: subprocess.Popen[bytes], hub_file: Path, *, timeout_s: float
) -> HubFileInfo:
    """起こした Hub が Hub ファイルを書き、挨拶が通るまで待つ。

    Raises:
        RuntimeError: Hub が先に終わった（終了コードを添える）
        TimeoutError: ``timeout_s`` 秒たっても生きた Hub にならない
    """
    from qgis_puppeteer.hub_probe import find_live_hub

    deadline = time.monotonic() + timeout_s
    while True:
        info = find_live_hub(hub_file)
        if info is not None:
            return info
        code = proc.poll()
        if code is not None:
            raise RuntimeError(f"Hub exited with code {code} before it became reachable")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Hub did not become reachable within {timeout_s}s")
        time.sleep(0.1)


def _hub_bootstrap_path() -> Path:
    """`qgis_puppeteer._hub_bootstrap` のソースファイルを返す。

    QGIS 付属 Python launcher 経由で起動するとき、`-m qgis_puppeteer.hub` だと
    PYTHONPATH が QGIS bundle 側に切り替わって venv 上の qgis_puppeteer が見え
    なくなる。そこで bootstrap スクリプトを直接ファイル指定して起動し、そちら
    で sys.path を組み直して `hub.main()` を呼ぶ仕組み（ADR-0001）。
    """
    import qgis_puppeteer

    return Path(qgis_puppeteer.__file__).parent / "_hub_bootstrap.py"


def shutdown_registered_workers(client: E2EAutomationClient) -> None:
    """Hub に register されている全 Worker を順に閉じる。

    pid を外から止めるのではなく、まず QGIS 自身に閉じてもらう
    （`spawn.stop_registered_worker`。消えなければその pid だけを強制終了）。
    """
    from pytest_qgis_puppeteer.spawn import _force_kill_pid, stop_registered_worker

    try:
        instances = client.list_instances()
    except Exception:  # noqa: BLE001 - best-effort on teardown
        logger.warning("Could not list workers for teardown", exc_info=True)
        return
    left = list(instances)
    try:
        while left:
            inst = left[0]
            stop_registered_worker(
                client,
                instance_id=inst.instance_id,
                pid=inst.pid,
                graceful_timeout_s=DEFAULT_QGIS_GRACEFUL_SHUTDOWN_TIMEOUT_S,
            )
            left.pop(0)
    except BaseException:
        # 後片付けの間の Ctrl+C。残りの QGIS も、待たずに止めてから出す
        for inst in left[1:]:
            _force_kill_pid(inst.pid)
        raise


@pytest.fixture(scope="session")
def qgis_hub_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Hub が接続の token を書く Hub ファイル（``qgis_puppeteer.hub_file``）。

    pytest が起こす Hub は session の一時フォルダに書く（ほかの Hub と取り合わない）。
    dev モードは起動中の Hub のもの（``QPUPPETEER_HUB_FILE``、無ければ既定の場所）。
    """
    from qgis_puppeteer.hub_file import resolve_hub_file_path

    if is_dev_mode():
        return resolve_hub_file_path()
    return tmp_path_factory.mktemp("hub") / "hub.json"


def _resolve_hub_qgis_python(config: pytest.Config, active_env: EnvironmentSpec | None) -> str:
    """Hub を起こす QGIS 付属の Python launcher を決める。

    設定（CLI > 環境変数 > qgis_environments.toml > ini）が無ければ探す。``qgis_bin`` を
    設定していればその隣（``qgis-ltr-bin.exe`` なら ``python-qgis-ltr.bat``、
    ``qgis-bin.exe`` なら ``python-qgis.bat``）、次に ``OSGEO4W_ROOT/bin``。
    """
    qgis_python = resolve_qgis_setting(
        cli_value=config.getoption("qgis_python", default=None),
        env_value=os.environ.get(ENV_QGIS_PYTHON),
        env_spec_value=active_env.qgis_python if active_env is not None else None,
        ini_value=config.getini("qgis_python"),
    )
    if qgis_python:
        qgis_python = locate_setting(
            config, qgis_python, option="qgis_python", env_var=ENV_QGIS_PYTHON
        )
        if not Path(qgis_python).is_file():
            raise pytest.UsageError(f"qgis_python does not exist: {qgis_python}")
        return qgis_python

    from qgis_puppeteer.qgis_env import find_qgis_python_launcher

    qgis_bin = resolve_qgis_setting(
        cli_value=config.getoption("qgis_bin", default=None),
        env_value=os.environ.get(ENV_QGIS_BIN),
        env_spec_value=active_env.qgis_bin if active_env is not None else None,
        ini_value=config.getini("qgis_bin"),
    )
    if qgis_bin:
        qgis_bin = locate_setting(config, qgis_bin, option="qgis_bin", env_var=ENV_QGIS_BIN)
    discovered = find_qgis_python_launcher(qgis_bin=qgis_bin or None)
    if discovered is None:
        where = f"next to qgis_bin ({qgis_bin}) or " if qgis_bin else ""
        raise pytest.UsageError(
            "qgis_python is not configured, and no QGIS Python launcher "
            f"(python-qgis-ltr.bat / python-qgis.bat) was found {where}under "
            f"$OSGEO4W_ROOT/bin. Set --qgis-python, ${ENV_QGIS_PYTHON} or "
            "[tool.pytest.ini_options] qgis_python, or set qgis_bin to the QGIS "
            "executable so the launcher next to it is used."
        )
    logger.info("Auto-discovered qgis_python: %s", discovered)
    return str(discovered)


@pytest.fixture(scope="session")
def qgis_hub_process(
    pytestconfig: pytest.Config, qgis_hub_file: Path
) -> Iterator[subprocess.Popen[bytes] | None]:
    """Hub を QGIS 付属 Python launcher 経由で spawn し、つながるのを確かめてから yield。

    venv の python では PyQt が解決できないので、QGIS 付属の Python launcher
    （例: `python-qgis-ltr.bat`）で起こす。`qgis_python` ini /
    `QPUPPETEER_QGIS_PYTHON` env / `--qgis-python` CLI で指定するか、
    `qgis_bin` の隣から見つける（`_resolve_hub_qgis_python`）。

    Hub は空いているポートで待ち受け、`qgis_hub_file` にアドレスと token を書く。
    つなぐ側（qgis_client・QGIS の Worker）はそのファイルを読む。

    dev モードでは spawn せず、`qgis_hub_file` の Hub が生きていることだけ確かめる。
    """
    from qgis_puppeteer.hub_file import ENV_HUB_FILE
    from qgis_puppeteer.hub_probe import describe_hub_file, find_live_hub, split_address

    from pytest_qgis_puppeteer.spawn import refuse_cmd_syntax

    if is_dev_mode():
        address = hub_address(pytestconfig)
        if find_live_hub(qgis_hub_file, address=address) is None:
            at = f" at {address} (--qgis-hub-address)" if address is not None else ""
            raise RuntimeError(
                f"Dev mode: no live Hub{at} behind the Hub file "
                f"{describe_hub_file(qgis_hub_file)}. Start the Hub-bearing QGIS first, "
                f"or set {ENV_HUB_FILE} to its Hub file."
            )
        logger.info("Dev mode: using the live Hub of %s", describe_hub_file(qgis_hub_file))
        yield None
        return

    qgis_python = _resolve_hub_qgis_python(pytestconfig, get_active_env(pytestconfig))
    cmd = [
        qgis_python,
        str(_hub_bootstrap_path()),
        "--hub-file",
        os.path.abspath(qgis_hub_file),
    ]
    refuse_cmd_syntax(cmd)
    logger.info("Spawning Hub: %s", " ".join(cmd))
    # 利用者の設定した QGIS の Python で、Hub をシェルを通さずに起こす
    proc = subprocess.Popen(  # nosec B603
        cmd,
        # pytest を起動したフォルダを、Hub が生きている間ずっと握らない
        cwd=_hub_bootstrap_path().parent,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        # posix: qgis_python がシェルスクリプトでも、Hub ごとプロセスグループで止められるように
        start_new_session=sys.platform != "win32",
    )
    # pytest が片付けをしないまま終わっても（強制終了など）、Hub を残さない
    process_guard = guard(proc)

    # Hub の stderr/stdout を drain thread で吸い上げ session config に貯める。
    # 失敗時の diagnostic bundle に hub_stderr.log として書き出すため。
    # Hub がつながる状態にならなかった場合の早期失敗パスでも
    # 既に少し溜まっていればそれが診断に役立つ。
    hub_stdout_buf: list[str] = []
    hub_stderr_buf: list[str] = []
    setattr(pytestconfig, CONFIG_ATTR_HUB_STDOUT_BUF, hub_stdout_buf)
    setattr(pytestconfig, CONFIG_ATTR_HUB_STDERR_BUF, hub_stderr_buf)
    drain_threads: list[threading.Thread] = []
    try:
        for stream, buf, name in (
            (proc.stdout, hub_stdout_buf, "stdout"),
            (proc.stderr, hub_stderr_buf, "stderr"),
        ):
            t = threading.Thread(
                target=_drain_pipe_to_list,
                args=(stream, buf),
                daemon=True,
                name=f"hub-{name}-drain",
            )
            t.start()
            drain_threads.append(t)
        info = _wait_hub_ready(proc, qgis_hub_file, timeout_s=DEFAULT_HUB_LISTEN_TIMEOUT_S)
        hub_port = split_address(info.addresses[0])[1]
    except (TimeoutError, RuntimeError) as exc:
        _stop_hub_now_if_interrupted(proc, process_guard)
        # drain thread が回収済みの stderr を使う（communicate は drain と競合する）
        for t in drain_threads:
            t.join(timeout=1.0)
        err_text = "\n".join(hub_stderr_buf) or "<no stderr captured>"
        raise RuntimeError(
            f"Hub subprocess did not become reachable through {qgis_hub_file}: {exc}\n"
            f"stderr:\n{err_text}"
        ) from None
    except BaseException:
        # 待つ間の Ctrl+C など。Hub を残さない
        _stop_hub_now_if_interrupted(proc, process_guard)
        raise
    logger.info("Hub is up: %s", describe_hub_file(qgis_hub_file))
    try:
        yield proc
    finally:
        _stop_hub_now_if_interrupted(proc, process_guard, hub_port=hub_port, hub_pid=info.pid)
        for t in drain_threads:
            t.join(timeout=2.0)


def _stop_hub_now_if_interrupted(
    proc: subprocess.Popen[bytes],
    process_guard: ProcessGuard,
    *,
    hub_port: int | None = None,
    hub_pid: int | None = None,
) -> None:
    """Hub を止める。途中で Ctrl+C がもう一度来ても、止めてから出す。"""
    try:
        _stop_hub(proc, hub_port=hub_port, hub_pid=hub_pid)
    except BaseException:
        process_guard.kill()
        _stop_hub(proc, hub_port=None)
        raise
    process_guard.release()


def _stop_hub(
    proc: subprocess.Popen[bytes], *, hub_port: int | None, hub_pid: int | None = None
) -> None:
    """pytest が起こした Hub を止める（#14）。

    Hub は ``qgis_python``（Windows の既定は ``python-qgis-ltr.bat``）で起こすので、
    ``proc`` は ``cmd.exe`` で、Hub の python はその子になる。``proc.terminate()``
    では ``cmd.exe`` しか止まらず、Hub が残ってポートを握り続けていた。

    - Windows: ``taskkill /T /F`` でプロセスの木ごと止める（Hub は終わり際の
      後片付けを持たないので、強制終了で困らない）
    - posix: Hub は自分のプロセスグループで起こしてあるので、グループごと止める
    - 最後に Hub のポートが閉じたかを確かめる。閉じなければ、Windows では
      そのポートで待ち受けているプロセスが ``hub_pid``（Hub ファイルの pid）のとき
      だけ止める。Hub が先に落ちて、ほかのプログラムが同じポートを使っていることが
      あるので、違う pid には触らずに警告する
      （``hub_port`` が None＝Hub がつながる前に止めるときは確かめない）
    """
    if proc.poll() is None:
        if sys.platform == "win32":
            # シェルを通さず、引数は自分で起こしたプロセスの pid だけ
            subprocess.run(  # nosec B603
                [windows_tool_path("taskkill"), "/PID", str(proc.pid), "/T", "/F"],
                check=False,
                capture_output=True,
            )
        else:
            import signal as _signal

            try:
                os.killpg(proc.pid, _signal.SIGTERM)
            except OSError:
                logger.debug("killpg(SIGTERM) raised (pid=%d)", proc.pid, exc_info=True)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=2)
    if hub_port is None:
        return
    if _wait_port_closed(hub_port, timeout_s=5.0):
        logger.info("Hub stopped (returncode=%s, port %d closed)", proc.returncode, hub_port)
        return
    # 起動用のプロセスが先に終わっていて、Hub だけが残っている
    leftover = _listening_pid(hub_port) if sys.platform == "win32" else None
    if leftover is not None and leftover != hub_pid:
        logger.warning(
            "Port %d of the Hub is now used by another process (pid=%d; the Hub was pid=%s); "
            "leaving it alone",
            hub_port,
            leftover,
            hub_pid,
        )
        return
    if leftover is not None:
        logger.warning("Hub still listening on port %d (pid=%d); killing it", hub_port, leftover)
        # シェルを通さず、引数は自分の Hub の pid だけ
        subprocess.run(  # nosec B603
            [windows_tool_path("taskkill"), "/PID", str(leftover), "/T", "/F"],
            check=False,
            capture_output=True,
        )
        if _wait_port_closed(hub_port, timeout_s=5.0):
            return
    logger.warning(
        "Hub port %d is still open after stopping the Hub (returncode=%s)",
        hub_port,
        proc.returncode,
    )


def _wait_port_closed(port: int, *, timeout_s: float) -> bool:
    """127.0.0.1:port で誰も待ち受けなくなるまで待つ。閉じれば True。"""
    deadline = time.monotonic() + timeout_s
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.2)
            try:
                s.connect(("127.0.0.1", port))
            except OSError:
                return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


def _listening_pid(port: int) -> int | None:
    """Windows: 127.0.0.1:port で LISTENING のプロセスの pid（``netstat -ano``）。"""
    try:
        # シェルを通さず、引数は決まったものだけ
        out = subprocess.run(  # nosec B603
            [windows_tool_path("netstat"), "-ano", "-p", "TCP"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return _parse_listening_pid(out, port)


def _parse_listening_pid(netstat_output: str, port: int) -> int | None:
    """``netstat -ano -p TCP`` の出力から、port で待ち受けているプロセスの pid を探す。

    状態の語（``LISTENING``）は Windows の言語で訳されることがあるので見ない。
    待ち受けの行は相手側のアドレスが ``0.0.0.0:0`` になる。
    """
    for line in netstat_output.splitlines():
        parts = line.split()
        # TCP  127.0.0.1:60150  0.0.0.0:0  LISTENING  17700
        if (
            len(parts) >= 5
            and parts[0] == "TCP"
            and parts[1].endswith(f":{port}")
            and parts[2] in ("0.0.0.0:0", "[::]:0")
            and parts[-1].isdigit()
        ):
            return int(parts[-1])
    return None
