"""操作記録 ``actions.jsonl`` の 1 行の形（ADR-0002 §13 / #8）。

pytest の診断バンドル（`pytest_qgis_puppeteer._action_recorder`）と MCP gateway の
操作記録（`gateways.recording`）が同じ形で書く。同じ道具で読めるように、型と
直列化はここに 1 つだけ置く（pytest-qgis-puppeteer は qgis-puppeteer に依存する
ので、この向きなら両方から使える）。

## 1 行の形（schema_version 2）

- ``ts``: ISO-8601（マイクロ秒まで、ローカル時刻）
- ``duration_ms``: 呼び出しの所要時間
- ``command``: 呼んだもの。pytest では Worker のコマンド名、MCP ではツール名
  （大半は同じ ``qgis_*``）
- ``params``: 引数（直列化できない値は ``"<unrepresentable>"``）
- ``result``: 成功時の戻り値（MCP では長いものを切り詰める）
- ``error``: 失敗時の ``{"type", "message"}``、成功時は None
- ``instance``: 送り先の instance（既定なら None）
- ``step_path``: 論理ステップの入れ子（list of str）
- ``screenshot_path``: 操作後のスクリーンショット（pytest の B5b、無ければ None）
- ``source``: ``"mcp"`` など記録した側。pytest の記録には付かない（旧形式と同じ）

``source`` は任意の追加フィールドなので、schema_version 2 のまま。未知の
フィールドを無視する reader はそのまま読める。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from qgis_puppeteer.qgis_tools.source_secrets import is_secret_name

SCHEMA_VERSION = 2


@dataclass(frozen=True)
class ActionRecord:
    """操作記録の 1 行（``actions.jsonl``）。"""

    ts: str
    duration_ms: float
    command: str
    params: Any
    result: Any
    error: dict[str, str] | None
    instance: str | None
    step_path: tuple[str, ...]
    screenshot_path: str | None = None
    schema_version: int = SCHEMA_VERSION
    source: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "schema_version": self.schema_version,
            "ts": self.ts,
            "duration_ms": self.duration_ms,
            "command": self.command,
            "params": self.params,
            "result": self.result,
            "error": self.error,
            "instance": self.instance,
            "step_path": list(self.step_path),
            "screenshot_path": self.screenshot_path,
        }
        if self.source is not None:
            d["source"] = self.source
        return d

    def to_json_line(self) -> str:
        """JSONL の 1 行（改行付き）。日本語のステップ名などはそのまま書く。"""
        return json.dumps(self.to_dict(), ensure_ascii=False) + "\n"


def now_iso() -> str:
    """マイクロ秒精度の ISO-8601（タイムゾーン無し、ローカル時刻）。"""
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S.%f")


def safe_jsonify(value: Any) -> Any:
    """``json.dumps`` できる形に best-effort で変換する。

    ``default=str`` で Path / datetime / Enum 等は文字列になる。循環参照などで
    変換できなければ ``"<unrepresentable>"``。
    """
    if value is None:
        return None
    try:
        return json.loads(json.dumps(value, default=str, ensure_ascii=False))
    except (TypeError, ValueError, RecursionError):
        return "<unrepresentable>"


REDACTED = "***"


def redact_secret_value(params: Any, result: Any) -> Any:
    """パスワード欄に入れた値と打った文字を、記録に残す前に伏せる（#10）。

    相手がパスワード欄かは、値を入れる前には分からない。Worker は相手が
    パスワード欄なら結果に ``masked: true``（または widget の要約に
    ``masked: true``）を付けるので、それを見て `REDACTED` に置き換える。相手が何だったか
    結果から分からないときも伏せる（パスワード欄だったかもしれない）。

    - ``value``（``qgis_fill`` など）: 相手がパスワード欄か、相手の分からない失敗。
      真偽値はパスワードではないので残す
    - ``text`` と 1 文字の ``key``（``qgis_press_key``）: 同じ。地図以外へ積んだだけ
      （``wait=False``）のときも。``"Return"`` のようなキーの名前は文字ではないので残す。
      通らなかった、キーの名前でない ``key`` は、``text`` と間違えた文字とみなす
    - ``expected``（``qgis_wait_for``）: 満たさず、見えた値も分からないとき（パスワード欄の
      値は見えない）。数を待つ条件は残す
    - 名前が秘密のもの（``password`` など。入れ子の中も）: いつも

    ``code``・``expression``・``path``・``selector`` などは、手順を読み返すために残す。

    ``params`` は書き換えずに新しい dict を返す。失敗は、Worker の
    ``{"success": False, ...}`` か、``{"error": {"details": ...}}`` の形で渡す。
    """
    if not isinstance(params, dict):
        return params
    masked = _reports_masked(result)
    unknown = not masked and _failed_on_unknown_widget(result)
    secret: set[str] = set()
    if "value" in params and (masked or (unknown and not isinstance(params["value"], bool))):
        secret.add("value")
    typed = {name for name in ("text", "key") if _is_typed_text(name, params.get(name))}
    if typed and (masked or _may_reach_an_unseen_field(params, result, unknown)):
        secret |= typed
    if _is_text_given_as_a_key(params) and _failed(result):
        secret.add("key")
    if "expected" in params and _waited_for_an_unseen_value(params, result):
        secret.add("expected")
    return {
        name: REDACTED if name in secret else _hide_named_secrets(name, value)
        for name, value in params.items()
    }


# 伏せた値と同じ文字でも変えない項目：条件やエラーの種類と、どの部品かを言うもの
_KEPT_IN_RESULTS = frozenset(
    ("until", "code", "selector", "object_name", "class", "command", "action", "role", "type")
)


def redact_echoes(value: Any, params: Any, redacted: Any) -> Any:
    """``redacted`` で伏せた引数と同じ値を、``value``（結果・エラーの文）からも伏せる。

    失敗の文は、受け取った引数をそのまま含むことがある（``unknown key: 's3cret'``、
    ``details.expected``）。``value`` が JSON の文なら、中の値だけを置き換える。伏せた値が
    ほかの引数や項目の名前と同じ文字でも（``until="text"`` と ``expected="text"``）、そちらは
    変えない。``value`` は書き換えずに新しいものを返す。
    """
    hidden = _hidden_values(params, redacted)
    if not hidden:
        return value
    kept = _kept_forms(params, redacted)
    if isinstance(value, str):
        try:
            body = json.loads(value)
        except ValueError:
            body = None
        if isinstance(body, (dict, list)):
            cleaned = _without(body, hidden, kept)
            if cleaned == body:
                return value
            indent = 2 if "\n" in value else None  # もとの書き方に合わせる
            return json.dumps(cleaned, ensure_ascii=False, indent=indent)
    return _without(value, hidden, kept)


def _kept_forms(params: Any, redacted: Any) -> list[str]:
    """伏せなかった引数の、文の中での書かれ方（``{'object_name': 'name'}`` など）。"""
    if not isinstance(params, dict) or not isinstance(redacted, dict):
        return []
    kept = [v for name, v in params.items() if v and redacted.get(name) == v]
    texts = [v for v in kept if isinstance(v, (str, dict, list))]
    forms = {repr(v) for v in texts}
    forms |= {json.dumps(v, ensure_ascii=False, default=str) for v in texts}
    return sorted(forms, key=len, reverse=True)


def _hidden_values(before: Any, after: Any) -> list[Any]:
    """伏せた値（文字と数）。長いものから順に返す。"""
    if isinstance(before, dict) and isinstance(after, dict):
        found = [v for k in before if k in after for v in _hidden_values(before[k], after[k])]
    elif after == REDACTED and before != REDACTED:
        found = _scalars(before)
    elif isinstance(before, (list, tuple)) and isinstance(after, (list, tuple)):
        found = [v for i, item in enumerate(after) for v in _hidden_values(before[i], item)]
    else:
        found = []
    # 短い数は、行の番号など関係の無い数と区別できない
    found = [v for v in found if not _is_short_number(v)]
    return sorted(found, key=lambda v: len(str(v)), reverse=True)


def _scalars(value: Any) -> list[Any]:
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        return [v for item in value for v in _scalars(item)]
    return [] if value is None or value == "" or isinstance(value, bool) else [value]


def _is_short_number(value: Any) -> bool:
    return not isinstance(value, str) and len(str(value)) < _LONG_ENOUGH


def _without(value: Any, hidden: list[Any], kept: list[str]) -> Any:
    if isinstance(value, dict):
        return {k: v if _is_kept(k, v) else _without(v, hidden, kept) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_without(v, hidden, kept) for v in value]
    if isinstance(value, bool) or value is None:
        return value
    if any(type(value) is type(h) and value == h for h in hidden):
        return REDACTED
    if not isinstance(value, str):
        return value
    echoes = "|".join(_echo_pattern(form, item) for item in hidden for form in _written_forms(item))
    # 伏せなかった引数を先に読み、その中は変えない
    untouched = "|".join(re.escape(form) for form in kept) or r"(?!)"
    return re.sub(
        f"(?P<kept>{untouched})|{echoes}", lambda m: m["kept"] if m["kept"] else REDACTED, value
    )


def _is_kept(name: Any, value: Any) -> bool:
    if name == "error":  # コードなら残す。文なら中を見る
        return isinstance(value, str) and re.fullmatch(r"[a-z]+(?:_[a-z]+)+", value) is not None
    return name in _KEPT_IN_RESULTS


_LONG_ENOUGH = 4


def _echo_pattern(form: str, item: Any) -> str:
    escaped = re.escape(form)
    if isinstance(item, str) and len(form) < _LONG_ENOUGH:
        # 短い文字は、ほかの語の一部も消してしまうので、引用符に囲まれた所だけ
        return rf"(?<=['\"]){escaped}(?=['\"])"
    if not isinstance(item, str) or re.fullmatch(r"[A-Za-z_]+", form):
        # 数と、ふつうの語（``name``）は、ほかの語の一部（``object_name``）を消さない
        return rf"(?<![A-Za-z0-9_.]){escaped}(?![A-Za-z0-9_])"
    return escaped


def _written_forms(item: Any) -> list[str]:
    """文の中での書かれ方（そのまま・``repr``・JSON・JSON の中の ``repr``）。"""
    if not isinstance(item, str):
        return [str(item)]
    forms = [item, repr(item)[1:-1]]
    for ascii_only in (False, True):
        forms += [json.dumps(form, ensure_ascii=ascii_only)[1:-1] for form in forms[:2]]
    return sorted(set(forms), key=len, reverse=True)


def _hide_named_secrets(name: Any, value: Any) -> Any:
    """名前が秘密のものの値を伏せる。入れ子の中も見る。"""
    if isinstance(name, str) and is_secret_name(name) and _scalars(value):
        return REDACTED
    if isinstance(value, dict):
        return {k: _hide_named_secrets(k, v) for k, v in value.items()}
    if isinstance(value, list):
        return [_hide_named_secrets(None, v) for v in value]
    return value


def _is_typed_text(name: str, value: Any) -> bool:
    """欄に残る文字か。``key`` は 1 文字のときだけ。"""
    return isinstance(value, str) and (len(value) == 1 if name == "key" else bool(value))


# 人が書きそうなキーの名前（Qt の ``Qt.Key_<名前>``）。大文字と小文字の書き間違いも残す
_KEY_NAME = re.compile(
    r"F\d{1,2}|Esc(ape)?|(Back)?Tab|Backspace|Return|Enter|Ins(ert)?|Del(ete)?|Clear|Pause|Print"
    r"|SysReq|Home|End|Left|Up|Right|Down|Page_?(Up|Down)|Arrow(Left|Up|Right|Down)|Shift|Control"
    r"|Ctrl|Meta|Alt(Gr)?|(Caps|Num|Scroll)Lock|Super_[LR]|Menu|Help|Space(bar)?|Any|Plus|Minus"
    r"|Comma|Period|Slash|Backslash|Asterisk|Equal|Semicolon|Colon|Underscore|At|NumberSign"
    r"|Ampersand|Bracket(Left|Right)|Brace(Left|Right)|Paren(Left|Right)|Undo|Redo|Cut|Copy|Paste",
    re.IGNORECASE,
)


_PRESS_KEY_ARGUMENTS = frozenset(
    ("key", "text", "action", "modifiers", "target", "canvas", "wait", "instance")
)


def _is_text_given_as_a_key(params: dict[str, Any]) -> bool:
    key = params.get("key")
    if not isinstance(key, str) or not params.keys() <= _PRESS_KEY_ARGUMENTS:
        return False  # ほかのコマンドの ``key``（設定の名前など）
    return len(key) > 1 and _KEY_NAME.fullmatch(key) is None


def _failed(result: Any) -> bool:
    return isinstance(result, dict) and (
        bool(result.get("error")) or result.get("success") is False
    )


# 数を待つ条件。``expected`` は部品の中の値ではない
_COUNTING = ("count", "row_count")


def _waited_for_an_unseen_value(params: dict[str, Any], result: Any) -> bool:
    if params.get("until") in (None, *_COUNTING) or not _failed(result):
        return False
    error = result.get("error")
    details = error.get("details") if isinstance(error, dict) else None
    observed = details.get("observed") if isinstance(details, dict) else None
    return not isinstance(observed, dict) or observed.get("value") is None


def _may_reach_an_unseen_field(params: dict[str, Any], result: Any, unknown: bool) -> bool:
    """打った文字が、結果からは分からない欄に入りうるか。地図に打つ文字は欄に入らない。"""
    if params.get("target", "canvas") == "canvas":
        return False
    # 結果の要約は 1 つの欄だけ。Tab や改行でほかの欄へ移ると、そこがパスワード欄かは
    # 分からない。途中で止まった失敗（keys_sent）の要約は、止まったときの欄のもの
    text = params.get("text")
    moved = isinstance(text, str) and any(ch in text for ch in "\t\r\n")
    # 積んだだけ（wait=False）なら、結果の要約は頼んだ時点のもの。selector で指しても、
    # 押したあとに中の欄（合成した部品のパスワード欄など）へフォーカスが移る
    queued = not params.get("wait", True)
    return unknown or moved or queued or _stopped_midway(result)


def _stopped_midway(result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    error = result.get("error")
    return "keys_sent" in result or (
        isinstance(error, dict) and _stopped_midway(error.get("details"))
    )


# 結果に入る widget の要約の名前。``target`` は ``qgis_press_key`` の送り先
_WIDGET_SUMMARIES = ("widget", "target")


def _is_masked_widget(summary: Any) -> bool:
    return isinstance(summary, dict) and summary.get("masked") is True


def _reports_masked(result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    if result.get("masked") is True:
        return True
    if any(_is_masked_widget(result.get(name)) for name in _WIDGET_SUMMARIES):
        return True
    # MCP は失敗を tool error の本文 {"error": {"code", "message", "details"}} で返す
    # （#23）。パスワード欄の失敗では masked がその details の下にある
    error = result.get("error")
    return isinstance(error, dict) and _reports_masked(error.get("details"))


_WRONG_KIND = ("unsupported_widget_type", "wrong_method")


def _failed_on_unknown_widget(result: Any) -> bool:
    """失敗で、相手がパスワード欄でないと言えないか。

    widget の要約があれば ``masked`` の有無で分かる。ただし部品の種類が合わない失敗の要約は、
    中にパスワード欄を持つ合成した部品のものかもしれない。
    """
    if not isinstance(result, dict):
        return False
    error = result.get("error")
    if isinstance(error, dict):
        code, widget = error.get("code"), None
        if isinstance(error.get("details"), dict):
            code = error["details"].get("error", code)
            widget = error["details"].get("widget")
    elif result.get("success") is False:
        code, widget = error, result.get("widget")
    else:
        return False
    return not isinstance(widget, dict) or code in _WRONG_KIND


def format_error(exc: BaseException) -> dict[str, str]:
    """例外を ``{"type", "message"}`` にする。"""
    try:
        message = str(exc)
    except Exception:  # noqa: BLE001 - __str__ が壊れた例外でも記録は通す
        message = "<unrepresentable>"
    return {"type": type(exc).__name__, "message": message}
