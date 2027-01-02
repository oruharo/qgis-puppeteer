"""selector の書き方と、部品が当たるかの判定（Qt 非依存）。

画面を探すのは ``qgis_tools.ui.find_widget`` だけ（ADR-0009 D1）。ここは、その判定と、
書き間違いを探す前に見つけるところ。

## 公開 API

- ``record_matches_selector(record, selector)`` — 1 件の record を判定
- ``label_forms(text)`` — ボタン・メニュー項目の文言を、指定と比べる形にする
- ``selector_problem(selector)`` / ``predicate_problem(predicate)`` — 知らないキー・
  型の違う値・``scope`` の書き間違い・不正な正規表現を、探す前に見つける。
  ``record_matches_selector`` は知らないキーを無視するので、探す入口は必ず先に呼ぶ

## record の形

dict で以下のキーを持つ（無いものは None / 欠落で OK）:

- ``class``: Python クラス名 (str)
- ``object_name``: Qt objectName (str)
- ``text``: button/label/action のテキスト (str | None)
- ``title``: window title (str | None)
- ``label``: QLabel.buddy() で対応付けられた label テキスト (str | None)
- ``placeholder``: LineEdit の placeholderText() (str | None)
- ``role``: Qt のアクセシビリティの役割の名前 (str | None)。Worker 側の
  ``qgis_tools/widget_role.py`` が決める
- ``menu_item``: 開いているメニューの項目なら True。``text`` を
  :func:`label_forms` で比べる（``"Copy"`` で ``"&Copy"`` に当たる、#22）
- ``is_window``: ``QWidget.isWindow()``（selector の ``window``、#38）
- ``class_lineage``: Qt のメタオブジェクトのクラス名を、自分から基底へ並べたもの
  （selector の ``class_inherits``。``QObject.inherits()`` と同じ判定、#38）

"""

from __future__ import annotations

import re
from typing import Any

# 日本語などの Qt が付ける「いいえ(&N)」のようなニーモニックの括弧
_MNEMONIC_SUFFIX_RE = re.compile(r"\s*\(&.\)$")

# Qt のオブジェクトそのものを見て決める selector のキー（#38）
LIVE_ONLY_KEYS = ("window", "class_inherits")

# scope="modal_stack[N]"（ADR-0002 §8.4 入れ子 modal）。N は負も可
MODAL_STACK_RE = re.compile(r"^modal_stack\[(-?\d+)\]$")

_SCOPES = ("modal", "active_window", "popup", "any")

# selector に書けるキーと値の型。キーを足すときは、ここと照合する側の両方に足す
_SELECTOR_KEYS: dict[str, type] = {
    "object_name": str,
    "object_name_re": str,
    "text": str,
    "text_contains": str,
    "text_re": str,
    "class": str,
    "class_inherits": str,
    "title": str,
    "title_contains": str,
    "label": str,
    "placeholder": str,
    "role": str,
    "attr": dict,
    "window": bool,
    "scope": str,
    "root_object_name": str,
    "index": int,
}

# dialog handler の predicate に書けるキー。答える窓そのものに当てるので、窓の record に
# 無い値（文字・ラベルなど）と、探す範囲のキーは書けない
_PREDICATE_KEYS: dict[str, type] = {
    **{
        key: _SELECTOR_KEYS[key]
        for key in (
            "class",
            "class_inherits",
            "object_name",
            "object_name_re",
            "title",
            "title_contains",
            "window",
        )
    },
    "popup": bool,
}

_REGEX_KEYS = ("text_re", "object_name_re")

_TYPE_NAMES: dict[type, str] = {
    str: "a string",
    dict: "a dict",
    bool: "true or false",
    int: "a whole number",
}


class InvalidSelectorError(ValueError):
    """selector の書き間違い（知らないキー・値の型・``scope``・正規表現）。

    待っても直らない。黙って無視すると、条件が消えて別の部品に当たったり、
    「消えた」「0 件」の確認がすぐ通ったりする。
    """


def _keys_problem(given: Any, known: dict[str, type], what: str) -> str | None:
    """``given`` のキーと値の型、正規表現を確かめる。通れば None。"""
    if not isinstance(given, dict):
        return f"{what} must be a dict, not {type(given).__name__}"
    unknown = [key for key in given if key not in known]
    if unknown:
        return f"unknown {what} keys {unknown}; use {sorted(known)}"
    for key, value in given.items():
        expected = known[key]
        # True は int でもあるので、番号に真偽値が来たら断る
        if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
            return f"{what} key {key!r} must be {_TYPE_NAMES[expected]}, not {value!r}"
    for key in _REGEX_KEYS:
        if key in given:
            try:
                re.compile(given[key])
            except re.error as exc:
                return f"{what} key {key!r} is not a valid regular expression: {exc}"
    return None


def selector_problem(selector: Any) -> str | None:
    """selector（``_scope_chain`` の各段も含む）の書き間違いを文で返す。無ければ None。

    待っても直らないものだけを見る。「今は無い」（モーダルが無い、など）は探す側が
    見る。``_scope_chain`` は pytest の ``Locator.locator()`` が足す内部のキー。
    """
    if not isinstance(selector, dict):
        return _keys_problem(selector, _SELECTOR_KEYS, "selector")
    problem = _keys_problem(
        {k: v for k, v in selector.items() if k != "_scope_chain"}, _SELECTOR_KEYS, "selector"
    )
    if problem is not None:
        return problem
    scope = selector.get("scope", "modal")
    if scope not in _SCOPES and not MODAL_STACK_RE.match(scope):
        return f"unknown scope {scope!r}; use {list(_SCOPES)} or 'modal_stack[N]'"
    chain = selector.get("_scope_chain") or []
    if not isinstance(chain, list):
        return "selector key '_scope_chain' must be a list of selectors"
    return next((p for p in map(selector_problem, chain) if p is not None), None)


def check_selector(selector: Any) -> None:
    """:func:`selector_problem` があれば :class:`InvalidSelectorError`。"""
    problem = selector_problem(selector)
    if problem is not None:
        raise InvalidSelectorError(f"{problem}: {selector!r}")


def predicate_problem(predicate: Any) -> str | None:
    """dialog handler の predicate の書き間違いを文で返す。無ければ None。

    空の ``{}`` は「どの窓にも当たる」として認める。
    """
    return _keys_problem(predicate, _PREDICATE_KEYS, "predicate")


def label_forms(text: str) -> tuple[str, ...]:
    """ボタン・メニュー項目の文言を、指定と比べる形にする。

    そのまま・``&`` のニーモニック抜き・末尾の ``(&N)`` 抜きの 3 つ（``"No"`` で
    ``"&No"``、``"いいえ"`` で ``"いいえ(&N)"`` に当たる）。``&&`` は文字としての
    ``&``（``"Cut && Paste"`` は ``"Cut & Paste"`` と表示される）。
    """

    def strip(value: str) -> str:
        return value.replace("&&", "\0").replace("&", "").replace("\0", "&")

    return (text, strip(text), strip(_MNEMONIC_SUFFIX_RE.sub("", text)))


def record_matches_selector(record: dict[str, Any], selector: dict[str, Any]) -> bool:
    """1 件の record が selector の AND 条件を満たすかを判定。

    selector に与えられたキーのみ評価する（キー無し = フィルタしない）。
    値の比較は完全一致。

    Args:
        record: 判定対象の record dict（class / object_name / text / title /
            label / placeholder のいずれかを含み得る）。
        selector: 判定条件 dict。`class` / `object_name` / `text` / `title` /
            `label` / `placeholder` のいずれかを含む。それ以外のキー
            （`index` / `scope` / `root_object_name` 等）はここでは無視する。
            知らないキーも無視するので、先に `selector_problem` で確かめておく。

    Returns:
        全条件を満たすなら True。
    """
    cls = selector.get("class")
    if cls is not None and record.get("class") != cls:
        return False
    obj = selector.get("object_name")
    if obj is not None and record.get("object_name") != obj:
        return False
    text = selector.get("text")
    if text is not None:
        rec_text = record.get("text")
        if record.get("menu_item") and isinstance(rec_text, str):
            if text not in label_forms(rec_text):
                return False
        elif rec_text != text:
            return False
    title = selector.get("title")
    if title is not None and record.get("title") != title:
        return False
    label = selector.get("label")
    if label is not None and record.get("label") != label:
        return False
    placeholder = selector.get("placeholder")
    if placeholder is not None and record.get("placeholder") != placeholder:
        return False
    role = selector.get("role")
    if role is not None and record.get("role") != role:
        return False
    # ADR-0002 §8.2 拡張: 部分一致 / 正規表現 / 任意属性
    text_contains = selector.get("text_contains")
    if text_contains is not None:
        rec_text = record.get("text")
        if not isinstance(rec_text, str) or text_contains not in rec_text:
            return False
    title_contains = selector.get("title_contains")
    if title_contains is not None:
        rec_title = record.get("title")
        if not isinstance(rec_title, str) or title_contains not in rec_title:
            return False
    text_re = selector.get("text_re")
    if text_re is not None:
        rec_text = record.get("text")
        if not isinstance(rec_text, str):
            return False
        try:
            if re.search(text_re, rec_text) is None:
                return False
        except re.error:
            # 不正な正規表現はマッチしない扱い（探す入口が `selector_problem` で
            # 先に断るので、ふつうはここに来ない）。
            return False
    object_name_re = selector.get("object_name_re")
    if object_name_re is not None:
        rec_name = record.get("object_name")
        if not isinstance(rec_name, str):
            return False
        try:
            if re.search(object_name_re, rec_name) is None:
                return False
        except re.error:
            # text_re と同じく、不正な正規表現はマッチしない扱い
            return False
    window = selector.get("window")
    if window is not None and record.get("is_window") is not bool(window):
        return False
    class_inherits = selector.get("class_inherits")
    if class_inherits is not None and class_inherits not in (record.get("class_lineage") or ()):
        return False
    attr = selector.get("attr")
    if attr is not None:
        if not isinstance(attr, dict):
            return False
        for k, v in attr.items():
            if record.get(k) != v:
                return False
    return True
