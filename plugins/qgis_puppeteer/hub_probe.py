"""Hub が生きているかを確かめる（Hub ファイル・挨拶）。

「生きた Hub がいる」とは、次の 2 つがそろうこと:

1. Hub ファイルがあって読める
2. ファイルの ``addresses`` のどれかで挨拶（``qgis_puppeteer.handshake``）が通る
   ＝相手が同じ token を知っている Hub だと、互いに確かめられた。ファイルに ``tls``
   があれば TLS でつなぎ、証明書の指紋も照合する（``qgis_puppeteer.hub_remote``）

ファイルの pid は確かめない。読む側から Hub の pid が見えるとは限らない（WSL の
mirrored モードで Windows の Hub ファイルを読むと、Windows の pid は WSL から
見えない）。古いファイルは挨拶で見分けられる（Hub が落ちていればつながらず、同じ
ポートに別の Hub が起きていれば token が合わない）。

どれかが欠ければ、そのファイルは古い（Hub が落ちた、別のプログラムがそのポートを
使っている、など）とみなして無視する。指紋の合わない相手が出たら、ほかのアドレスは
試さない（``AutomationClient`` と同じ。確かめた結果とつないだ結果をそろえる）。

例外は、プロトコルの版が合わずに断られたとき。つなげないが、そのファイルを使っている
Hub はいるので「生きている」とする。いないとすると、2 つ目の Hub が起きてファイルを
上書きし、先の Hub につないでいる QGIS を誰も見つけられなくなる。

挨拶は、小さな同期の WebSocket クライアントで行う（イベントループの無い所、
プラグインが Hub を起こすか決めるときなどにも使うため）。``automation_client``
として register し、Hub の hub_proof を確かめたらすぐ切る。
"""

from __future__ import annotations

import contextlib
import os
import socket
import time
import uuid
from pathlib import Path

from qgis_puppeteer._version import __version__
from qgis_puppeteer._websocket import (
    CLOSE_NORMAL,
    MAX_HEADER_BYTES,
    OP_BINARY,
    OP_CLOSE,
    OP_PING,
    OP_PONG,
    OP_TEXT,
    FrameParser,
    build_request,
    check_response,
    encode_close,
    encode_frame,
    generate_key,
)
from qgis_puppeteer.handshake import (
    ack_is_trusted,
    choose_protocol_version,
    client_proof,
    generate_nonce,
)
from qgis_puppeteer.hub_file import HubFileError, HubFileInfo, read_hub_file
from qgis_puppeteer.hub_remote import (
    client_ssl_context,
    fingerprint_mismatch_message,
    peer_matches,
    pinned_fingerprint,
)
from qgis_puppeteer.protocol import (
    SUPPORTED_PROTOCOL,
    ErrorCode,
    Hello,
    ProtocolDecodeError,
    RegisterAck,
    RegisterRequest,
    Role,
    decode_message,
    encode_message,
    error_code_value,
)

DEFAULT_PROBE_TIMEOUT_SECONDS: float = 2.0
# Hub は Origin を確かめる（ADR-0001 §9.2）。ほかのクライアントと同じものを送る
_ORIGIN = "http://localhost"
_MAX_MESSAGE_BYTES = 1024 * 1024


class HubProbeError(Exception):
    """挨拶が通らなかった（つながらない・Hub でない・token が違う・時間切れ）。"""


class HubVersionError(HubProbeError):
    """Hub はいるが、話すプロトコルの版が重ならないので断られた。"""


class HubFingerprintError(HubProbeError):
    """TLS の相手の証明書が Hub ファイルの指紋と合わない（挨拶の前に切った）。"""


# ============================================================
# 挨拶
# ============================================================


def split_address(address: str) -> tuple[str, int]:
    """``"127.0.0.1:51234"`` / ``"[::1]:51234"`` を (host, port) に分ける。

    Raises:
        ValueError: ポートが無い・数でない
    """
    host, sep, port = address.rpartition(":")
    if not sep or not host or not port.isdigit():
        raise ValueError(f"Not a host:port address: {address!r}")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return host, int(port)


def greet_hub(
    address: str,
    token: str,
    *,
    timeout: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    tls_fingerprint: str | None = None,
) -> RegisterAck:
    """``address`` の Hub と挨拶し、通れば Hub の register_ack を返す（すぐ切る）。

    Args:
        tls_fingerprint: 渡せば TLS でつなぎ、Hub の証明書の SHA-256 がこれと一致する
            ことを挨拶の前に確かめる

    Raises:
        HubFingerprintError: 証明書の指紋が合わない
        HubVersionError: プロトコルの版が合わず、Hub が断った
        HubProbeError: つながらない・hello が来ない・Hub が断った・hub_proof が合わない
    """
    deadline = time.monotonic() + timeout
    try:
        host, port = split_address(address)
    except ValueError as e:
        raise HubProbeError(str(e)) from e
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except OSError as e:
        raise HubProbeError(f"Could not connect to {address}: {e}") from e
    try:
        if tls_fingerprint is not None:
            sock = _wrap_tls(sock, address, tls_fingerprint)
        conn = _WebSocket(sock, deadline)
        conn.handshake(host, port)
        hello = _decode(conn.recv_text(), address)
        if not isinstance(hello, Hello):
            raise HubProbeError(f"{address} did not greet with hello: not a qgis-puppeteer Hub")
        nonce = generate_nonce()
        conn.send_text(
            encode_message(
                RegisterRequest(
                    id=uuid.uuid4().hex,
                    role=Role.AUTOMATION_CLIENT,
                    protocol_version=choose_protocol_version(hello.protocol),
                    protocol=SUPPORTED_PROTOCOL,
                    package_version=__version__,
                    nonce=nonce,
                    proof=client_proof(token, hello.nonce, nonce),
                )
            )
        )
        ack = _decode(conn.recv_text(), address)
        if not isinstance(ack, RegisterAck):
            raise HubProbeError(f"{address} did not answer register with register_ack")
        if not ack_is_trusted(ack, token=token, client_nonce=nonce, hub_nonce=hello.nonce):
            raise HubProbeError(f"{address} does not know the token in the Hub file")
        if not ack.ok:
            code = error_code_value(ack.error.code) if ack.error is not None else "unknown"
            message = ack.error.message if ack.error is not None else ""
            mismatch = code == ErrorCode.PROTOCOL_VERSION_MISMATCH.value
            error_type = HubVersionError if mismatch else HubProbeError
            raise error_type(f"{address} refused the register ({code}): {message}")
        conn.close()
        return ack
    except (OSError, ValueError) as e:
        raise HubProbeError(f"Greeting {address} failed: {e}") from e
    finally:
        with contextlib.suppress(OSError):
            sock.close()


def _wrap_tls(sock: socket.socket, address: str, fingerprint: str) -> socket.socket:
    """TLS でつなぎ、証明書の指紋を照合する。合わなければ切って HubFingerprintError。"""
    try:
        tls = client_ssl_context().wrap_socket(sock)
    except (OSError, ValueError) as e:
        sock.close()
        raise HubProbeError(f"TLS with {address} failed: {e}") from e
    if not peer_matches(tls.getpeercert(binary_form=True), fingerprint):
        tls.close()
        raise HubFingerprintError(fingerprint_mismatch_message(address))
    return tls


def _decode(text: str, address: str) -> object:
    try:
        return decode_message(text)
    except ProtocolDecodeError as e:
        raise HubProbeError(f"{address} sent a message this version cannot read: {e}") from e


def find_live_hub(
    path: str | os.PathLike[str],
    *,
    timeout: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    address: str | None = None,
) -> HubFileInfo | None:
    """``path`` の Hub ファイルが生きた Hub を指していれば、その中身を返す。

    ファイルが無い・壊れている・どのアドレスでも挨拶が通らないなら None（古いファイルは
    無視する）。ファイルの pid は確かめない（モジュールの説明）。TLS で証明書の指紋が
    合わない相手が出たら、ほかのアドレスは試さずに None（``AutomationClient`` はそこで
    ``HubAuthError`` になるので、ここで「生きている」と答えない）。

    版が合わずに断られた Hub も「生きている」とする。つなぐ側は、つないだときに
    ``protocol_version_mismatch`` を受けて、版をそろえるよう利用者に伝える。

    Args:
        address: ファイルの ``addresses`` の代わりに試すアドレス（VM の NAT の先など、
            Hub から見えない宛先を使うとき）
    """
    try:
        info = read_hub_file(path)
        fingerprint = pinned_fingerprint(info, path)
    except HubFileError:
        return None
    for candidate in (address,) if address is not None else info.addresses:
        try:
            greet_hub(candidate, info.token, timeout=timeout, tls_fingerprint=fingerprint)
        except HubFingerprintError:
            return None
        except HubVersionError:
            return info
        except HubProbeError:
            continue
        return info
    return None


def describe_hub_file(path: str | os.PathLike[str]) -> str:
    """ログやエラーに出す 1 行：Hub ファイルの場所と、読めれば Hub の版・アドレス。"""
    target = Path(path)
    try:
        info = read_hub_file(target)
    except HubFileError as e:
        return f"{target} ({e})"
    pid = "no pid (network)" if info.pid is None else f"pid {info.pid}"
    tls = ", TLS" if info.tls is not None else ""
    return (
        f"{target} (Hub qgis-puppeteer {info.package_version or '?'}, {pid}{tls}, "
        f"addresses {', '.join(info.addresses) or '-'})"
    )


# ============================================================
# 挨拶だけをする同期の WebSocket（フレームの読み書きは _websocket と共通）
# ============================================================


class _WebSocket:
    def __init__(self, sock: socket.socket, deadline: float) -> None:
        self._sock = sock
        self._deadline = deadline
        self._parser = FrameParser(max_message_bytes=_MAX_MESSAGE_BYTES)

    def _remaining(self) -> float:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("timed out")
        return remaining

    def _recv_some(self) -> bytes:
        self._sock.settimeout(self._remaining())
        chunk = self._sock.recv(65536)
        if not chunk:
            raise ConnectionError("connection closed")
        return chunk

    def _sendall(self, data: bytes) -> None:
        self._sock.settimeout(self._remaining())
        self._sock.sendall(data)

    def handshake(self, host: str, port: int) -> None:
        key = generate_key()
        self._sendall(build_request(host, port, key=key, origin=_ORIGIN))
        buf = b""
        while b"\r\n\r\n" not in buf:
            if len(buf) > MAX_HEADER_BYTES:
                raise ConnectionError("WebSocket handshake response too large")
            buf += self._recv_some()
        head, rest = buf.split(b"\r\n\r\n", 1)
        check_response(head, key)
        self._parser.feed(rest)

    def send_text(self, text: str) -> None:
        self._sendall(encode_frame(OP_TEXT, text.encode("utf-8")))

    def recv_text(self) -> str:
        """テキストのメッセージを 1 つ受ける。"""
        while True:
            frame = self._parser.next_frame()
            if frame is None:
                self._parser.feed(self._recv_some())
            elif isinstance(frame.data, str):
                return frame.data
            elif frame.opcode == OP_PING:
                self._sendall(encode_frame(OP_PONG, frame.data))
            elif frame.opcode == OP_CLOSE:
                raise ConnectionError("the Hub closed the connection")
            elif frame.opcode == OP_BINARY:
                raise ConnectionError("unexpected binary message")

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._sendall(encode_close(CLOSE_NORMAL))
