"""失敗の報告（トレースバック）に、パスワード欄に入れた値を出さない。

``fill("...")`` が時間切れや切断で終わると、pytest は途中の関数の引数（``--tb=long``）や
ローカル変数（``--showlocals``）を表示するので、入れた値がそのまま端末・JUnit XML・
``traceback.txt`` に出る。操作記録（``actions.jsonl``）は値を伏せているので、同じ規則
（`qgis_puppeteer.masking_params.redact_secret_value`：パスワード欄だったか、相手が分からない
失敗なら伏せる）で値を選び、できあがった報告の文字から消す（`Secrets`）。

値は例外のトレースバックのフレームから拾う。操作記録に残さない呼び出し（
``pytest_qgis_ready`` の中のログインなど）や、setup・teardown の失敗でも同じように効く。

QGIS を起こせなかった失敗では、渡した環境変数のうち名前が鍵やパスワードのものも消す。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from qgis_puppeteer.commands import TYPED_ARGUMENTS
from qgis_puppeteer.masking import MASK
from qgis_puppeteer.masking_params import redact_secret_value, reports_masked

# 値を拾うフレームのモジュール（この名前か、その下）
_OUR_PACKAGES = ("qgis_puppeteer", "pytest_qgis_puppeteer")

# 送る params を作る前の関数と、その命令。引数の名前は params と同じ（value / text / key）
_INPUT_FUNCTIONS = {
    "fill": "qgis_fill",
    "select": "qgis_select",
    "set_value": "qgis_set_value",
    "press": "qgis_press_key",
    "press_sequentially": "qgis_press_key",
    "press_key": "qgis_press_key",
}

# 利用者が打った文字が入る引数の名前（命令の表の印）
_INPUT_NAMES = frozenset().union(*TYPED_ARGUMENTS.values())

# spawn の周りで、QGIS に渡す環境変数を持つローカル変数
_ENV_LOCALS = ("env", "user_env", "spawn_env", "env_vars", "extra_env", "base")
_SECRET_ENV_NAME = re.compile(
    r"PASSW|PASSPHRASE|_PWD$|SECRET|TOKEN|CREDENTIAL|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY",
    re.IGNORECASE,
)

# これより短い値は、引用符で囲まれて出ているときだけ消す（ふつうの文字に当たりやすい）
_MIN_BARE_LENGTH = 6


@dataclass
class Secrets:
    """報告に出してはいけない値。

    ``known`` はパスワード欄に入れたと分かった値で、どの文からも消す。``unsure`` は、相手が
    パスワード欄だったか分からないまま失敗した値（部品が見つからない、時間切れなど）。
    ふつうの言葉かもしれず、どこからも消すと失敗の手がかり（パス、部品の名前）が読めなく
    なるので、引数と変数の表示と、送った引数の形（``'value': '...'``）の所だけで消す。
    """

    known: set[str] = field(default_factory=set)
    unsure: set[str] = field(default_factory=set)

    def __bool__(self) -> bool:
        return bool(self.known or self.unsure)

    def add(self, other: Secrets) -> None:
        self.known |= other.known
        self.unsure |= other.unsure

    def mask(self, text: str) -> str:
        """ふつうの文（例外の文、ログ、QGIS から読んだもの）から消す。"""
        return _mask_sent_values(mask_text(text, self.known), self.unsure - self.known)

    def mask_json(self, value: Any) -> Any:
        """JSON にする値の中の、全部の文字から消す（書いたあとの文字から消すと壊れうる）。"""
        if not self:
            return value
        if isinstance(value, Mapping):
            return {name: self._mask_member(name, item) for name, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.mask_json(item) for item in value]
        return self._mask_member("", value)

    def _mask_member(self, name: Any, value: Any) -> Any:
        if not isinstance(value, str):
            return self.mask_json(value) if isinstance(value, (Mapping, list, tuple)) else value
        written = json.dumps(value, ensure_ascii=False)
        if name not in _INPUT_NAMES:
            return json.loads(self.mask(written))
        # 引数の名前を付けて見る（``unsure`` は、それで見分ける）
        return json.loads(self.mask(f'"{name}": {written}').partition(": ")[2])

    def mask_values(self, text: str) -> str:
        """引数と変数の表示から消す。"""
        return _mask_whole_values(mask_text(text, self.known), self.unsure - self.known)


def secrets_in(exc: BaseException | None) -> Secrets:
    """例外（とその原因）のトレースバックから、報告に出してはいけない値を集める。"""
    found = Secrets()
    for error in exception_chain(exc):
        outcome = _outcome(error)
        tb = error.__traceback__
        while tb is not None:
            frame = tb.tb_frame
            tb = tb.tb_next
            if _is_ours(str(frame.f_globals.get("__name__", ""))):
                found.add(_secrets_of_call(frame.f_code.co_name, frame.f_locals, outcome))
                found.known |= _secrets_of_env(frame.f_locals)
    return found


def exception_chain(exc: BaseException | None) -> Iterator[BaseException]:
    seen: set[int] = set()
    todo = [exc]
    while todo:
        error = todo.pop()
        if error is None or id(error) in seen:
            continue
        seen.add(id(error))
        yield error
        todo += [error.__cause__, error.__context__]
        todo += list(getattr(error, "exceptions", ()))  # ExceptionGroup


def _is_ours(module: str) -> bool:
    return any(module == name or module.startswith(name + ".") for name in _OUR_PACKAGES)


def _outcome(exc: BaseException) -> Any:
    """`redact_secret_value` に渡す失敗の形。相手の部品が分かる例外なら、その要約を入れる。"""
    result = getattr(exc, "result", None)  # QgisCommandError
    if isinstance(result, dict):
        return result
    last_check = getattr(exc, "last_check", None)  # WidgetNotActionableError
    if isinstance(last_check, dict):
        return {"success": False, "details": {"widget": last_check.get("widget")}}
    return {"error": {"details": getattr(exc, "details", None)}}


def hidden_values(command: str | None, params: Any, outcome: Any) -> Secrets:
    """送った引数のうち、`redact_secret_value` が記録から伏せる値。"""
    found = Secrets()
    if not isinstance(params, Mapping):
        return found
    redacted = redact_secret_value(command, params, outcome)
    masked = reports_masked(outcome)
    for name, value in params.items():
        after = redacted.get(name)
        if name in _INPUT_NAMES and after == MASK and not masked:
            found.unsure.update(_texts(value))
        else:
            found.known.update(_hidden_inside(value, after))
    return found


def _hidden_inside(before: Any, after: Any) -> Iterator[str]:
    """伏せる前と後を比べ、伏せた値を返す（名前が秘密のものは、入れ子の中だけを伏せる）。"""
    if isinstance(before, Mapping) and isinstance(after, Mapping):
        for name, value in before.items():
            yield from _hidden_inside(value, after.get(name))
    elif isinstance(before, (list, tuple)) and isinstance(after, (list, tuple)):
        for i, value in enumerate(after):
            yield from _hidden_inside(before[i], value)
    elif after == MASK and before != MASK:
        yield from _texts(before)


def _secrets_of_call(function: str, names: Mapping[str, Any], outcome: Any) -> Secrets:
    command = names.get("command", _INPUT_FUNCTIONS.get(function))
    candidates = [names[n] for n in ("params", "actual_params") if isinstance(names.get(n), dict)]
    if function in _INPUT_FUNCTIONS:
        given = {n: names[n] for n in (*_INPUT_NAMES, "wait") if n in names}
        candidates.append({**given, "target": names.get("target", "widget")})
    found = Secrets()
    for params in candidates:
        found.add(hidden_values(command if isinstance(command, str) else None, params, outcome))
    return found


def _texts(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        if value:
            yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from _texts(item)
    elif value is not None and not isinstance(value, bool):
        text = str(value)
        if len(text) >= _MIN_BARE_LENGTH:  # 引用符が付かないので、短い数は消せない
            yield text


def _secrets_of_env(names: Mapping[str, Any]) -> set[str]:
    found: set[str] = set()
    for name in _ENV_LOCALS:
        env = names.get(name)
        if not isinstance(env, Mapping):
            continue
        for key, value in env.items():
            if (
                isinstance(key, str)
                and isinstance(value, str)
                and len(value) >= _MIN_BARE_LENGTH
                and not key.upper().startswith("QPUPPETEER_")  # 自分の設定。秘密ではない
                and _SECRET_ENV_NAME.search(key)
            ):
                found.add(value)
    return found


# ============================================================
# 文字から消す
# ============================================================


def mask_text(text: str, secrets: Iterable[str]) -> str:
    """``text`` の中の ``secrets`` を ``***`` にする。

    repr や JSON の中（引用符や円記号が変わる）、長い repr が ``...`` で切られて値の
    一部だけが残った所も消す。
    """
    for form in _forms_of(secrets):
        pattern = _pattern(form)
        # \\* は、JSON を repr した文字などで引用符の前に付く円記号
        text = re.sub(rf"(\\*['\"]){pattern}(?=\\*['\"])", rf"\g<1>{MASK}", text)
        if len(form) >= _MIN_BARE_LENGTH:
            text = re.sub(rf"(?<!\w){pattern}(?!\w)", MASK, text)
        if "..." in text:
            text = _mask_cut_ends(text, form)
    return text


def _forms_of(secrets: Iterable[str]) -> list[str]:
    """長いものから順に（ほかの値の中に入る値を、先に消さないように）。"""
    return sorted({f for secret in secrets for f in _written_forms(secret)}, key=len, reverse=True)


def _written_forms(secret: str) -> set[str]:
    """値が報告の中で取りうる書き方（そのまま、repr、JSON、その入れ子、バイト列）。"""
    forms = {secret}
    for _ in range(2):
        for form in list(forms):
            forms |= {
                repr(form)[1:-1],
                json.dumps(form)[1:-1],
                json.dumps(form, ensure_ascii=False)[1:-1],
            }
    return forms | {repr(form.encode("utf-8", "replace"))[2:-1] for form in forms}


def _pattern(form: str) -> str:
    """``form`` を探す正規表現。空白の所で行を分けて書かれた文字列（pprint）にも当てる。"""
    words = re.split(r"(\s+)", form)
    return "".join(
        re.escape(word) + (r"(?:['\"]\s*\n\s*['\"])?" if word.isspace() else "") for word in words
    )


def _mask_whole_values(text: str, secrets: Iterable[str]) -> str:
    """値の全体が ``secrets`` と同じものだけを消す（引用符の中の全体、切られた残り、数）。"""
    for form in _forms_of(secrets):
        pattern = _pattern(form)
        text = re.sub(rf"(\\*['\"]){pattern}(?=\\*['\"])", rf"\g<1>{MASK}", text)
        if _NUMBER.fullmatch(form):
            text = re.sub(rf"(?<![\w.]){pattern}(?![\w.])", MASK, text)
        if "..." in text:
            text = _mask_cut_ends(text, form)
    return text


def _mask_sent_values(text: str, secrets: Iterable[str]) -> str:
    """``'value': '...'`` のように、送った引数の形で書かれた所の ``secrets`` を消す。"""
    names = "|".join(sorted(_INPUT_NAMES))
    for form in _forms_of(secrets):
        text = re.sub(
            rf"(\\*['\"](?:{names})\\*['\"]\s*:\s*\\*['\"]){_pattern(form)}(?=\\*['\"])",
            rf"\g<1>{MASK}",
            text,
        )
    return text


_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def _mask_cut_ends(text: str, form: str) -> str:
    """``'RealPa...ssw0rd'`` のように、途中を ``...`` にされた値の残りを消す。"""
    parts = text.split("...")
    for i, part in enumerate(parts):
        if i + 1 < len(parts):
            end = part[-len(form) :]
            for quote in re.finditer(r"['\"]", end):
                left = end[quote.end() :]
                if left and form.startswith(left):
                    part = part[: -len(left)] + MASK
                    break
        if i > 0:
            start = part[: len(form)]
            for quote in reversed(list(re.finditer(r"['\"\\]", start))):
                left = start[: quote.start()]
                if left and form.endswith(left):
                    part = MASK + part[len(left) :]
                    break
        parts[i] = part
    return "...".join(parts)


def mask_report(report: Any, secrets: Secrets) -> None:
    """pytest の報告（``longrepr`` と捕まえた出力の節）から ``secrets`` を消す。"""
    if not secrets:
        return
    report.longrepr = mask_repr(getattr(report, "longrepr", None), secrets)
    sections = getattr(report, "sections", None)
    if sections:
        report.sections = [(title, secrets.mask(str(body))) for title, body in sections]


def mask_repr(value: Any, secrets: Secrets) -> Any:
    """pytest の例外の表示（``ExceptionChainRepr`` など）の中の文字をたどって消す。

    文字・組・list は新しいものを返し、pytest のオブジェクトは中を書き換えて返す。
    """
    return _mask_value(value, secrets.mask, secrets.mask_values, set())


# 引数（``--tb=long``）と変数（``--showlocals``）の表示
_VALUE_REPRS = ("ReprFuncArgs", "ReprLocals")


def _mask_value(
    value: Any, mask: Callable[[str], str], mask_values: Callable[[str], str], seen: set[int]
) -> Any:
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, tuple) and type(value) is tuple:
        return tuple(_mask_value(item, mask, mask_values, seen) for item in value)
    if isinstance(value, list):
        return [_mask_value(item, mask, mask_values, seen) for item in value]
    if type(value).__module__.split(".")[0] != "_pytest" or id(value) in seen:
        return value
    seen.add(id(value))
    if type(value).__name__ in _VALUE_REPRS:
        mask = mask_values
    for name, item in list(getattr(value, "__dict__", {}).items()):
        if name == "path":
            continue  # ファイルの場所は変えない
        masked = _mask_value(item, mask, mask_values, seen)
        if masked is not item:
            object.__setattr__(value, name, masked)
    return value
