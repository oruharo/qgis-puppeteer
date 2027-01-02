"""レイヤのソース・URL・メッセージの文から、秘密の値を伏せる。

QGIS の ``QgsMapLayer.publicSource()`` だけでは足りない。``password=`` が文字列の最後に
あると残り、空白を含むパスワードは後ろ半分が残り、URL の API キーは見ない（QGIS 3.34）。
メッセージログと例外の文には、そもそも通らない。

## 見分け方

1. 名前で見分ける（``password=`` / ``...&key=`` / ``|credential:...=``）。値がどこまでかは、
   その書き方の区切りで決める（接続の文字列は空白、URL は ``&``、ODBC は ``;`` など）。
   どこまでか決められなければ、長いほうを伏せる
2. 名前の無い秘密は、置き場所（``//名前:値@``、``OCI:名前/値@``）か、値の形（JWT など）で
   見分ける。URL のパスの中のキーは見分けられない
3. URL の中の URL は ``%`` で符号化され、重なることもある。1 段ずつ戻した文でも同じ規則を
   当て、見つけた所を元の文の位置に直して伏せる

``authcfg`` は QGIS の認証データベースの中の番号で、秘密そのものではないので残す。
接続の文字列の ``key='id'`` は主キーの列の名前なので残す。

QGIS に依存しない。長い文でも止まらないように、どの規則も文の長さに比例する時間で終わる
（見つけた所から先へ進むだけで、戻って読み直さない）。
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from functools import lru_cache

MASK = "***"

_Span = tuple[int, int]

# ============================================================
# 名前
# ============================================================

# どこにあっても秘密とみなす名前。後ろに小文字が続けば別の言葉（``secretary``）
_PASSWORD_NAME = re.compile(
    r"(?i:pass(?:word|wd|phrase|code)(?:s|hash|text|value)?|passwort|pwd|secrets?(?:value)?"
    r"|(?:api|access|account|private|secret|subscription|shared|auth|app|client|map|license"
    r"|encryption|signing|master|service)[_.-]?key)(?![a-z])"
    r"|パスワード\Z"
)
_OTHER_SECRET_NAME = re.compile(
    r"(?i:token(?:value|string|secret)?|signature|credentials?|authorization|cookies?|bearer|jwt"
    r"|(?:j|php|asp[._]?net_?)sess(?:ion)?[_.-]?id"
    r"|connection[_.-]?string|http[_.-]?headers?)(?![a-z])"
)
_SHORT_PASSWORD_NAMES = {"pass", "pw"}
# 秘密の名前を含んでいても、値は秘密でないもの（ファイルの場所、種類、数など）
_ABOUT_A_SECRET = re.compile(
    r"(?i:(?:file(?:name)?|path|type|url|uri|endpoint|count|length|limit|size|expir(?:es|y)"
    r"|expires[_.-]?in|timeout|field|column)$|^(?:save|has|is|show|hide)[_.-]?pass"
    # 起こした QGIS を見分ける番号（ADR-0005）。つなぐための token ではない
    r"|launch[_.-]?token$)"
)
# URL の問い合わせ（``?`` と ``&`` の後ろ）と GDAL の option だけで秘密とみなす名前
_QUERY_SECRET_NAME = re.compile(
    r"[\w.-]*key|sig|auth|tk|k|code|app[_-]?(?:id|code)|ticket|session(?:[_-]?id)?|sid"
    r"|lic(?:ense|ence)?|login|pin|hmac|policy|hdnts|hdnea|[\w.-]*userpass",
    re.IGNORECASE,
)
# ``|credential:`` は、この名前のほかは全部伏せる（GDAL の VSIGetFileSystemOptions の一覧から）
_PLAIN_CREDENTIAL = re.compile(
    r"AWS_(?:DEFAULT_)?(?:REGION|PROFILE)|AWS_S3_ENDPOINT|AWS_(?:VIRTUAL_HOSTING|HTTPS"
    r"|REQUEST_PAYER)|\w+_NO_SIGN_REQUEST|AZURE_STORAGE_ACCOUNT|OSS_(?:ENDPOINT|REGION)"
    r"|GS_USER_PROJECT|OS_(?:REGION_NAME|AUTH_TYPE|IDENTITY_API_VERSION)|\w+_CHUNK_SIZE",
    re.IGNORECASE,
)
# ``http-header:`` は、この名前のほかは全部伏せる
_PLAIN_HEADERS = {"referer", "user-agent", "accept", "accept-language", "content-type"}


@lru_cache(maxsize=2048)
def _is_password_name(name: str) -> bool:
    if name.lower() in _SHORT_PASSWORD_NAMES:
        return True
    return _PASSWORD_NAME.search(name) is not None and _ABOUT_A_SECRET.search(name) is None


@lru_cache(maxsize=2048)
def is_secret_name(name: str) -> bool:
    """この名前の値は、置き場所によらず秘密とみなすか（``db_password`` など）。"""
    if _is_password_name(name):
        return True
    return _OTHER_SECRET_NAME.search(name) is not None and _ABOUT_A_SECRET.search(name) is None


# ============================================================
# 値がどこまでか
# ============================================================

# 値の中の引用符：後ろに区切りが続かなければ、値の終わりではない
_INNER_QUOTE = r"""['"](?![\s,;:&|)\]}>"']|$)"""
# 空白も値に入る書き方では、空白が続いても終わりとみなさない
_INNER_QUOTE_OR_SPACE = r"""['"](?![,;:&|)\]}>"']|\n|$)"""
_NEXT_NAME = r"[\w:.%-]+[ \t]*="

_QUOTED = re.compile(
    r"""[bBrRuUfF]{0,2}(?:'(?:[^'\\\n]|\\[^\n]|''|'(?![\s,;:&|)\]}>"']|$))*'"""
    r"""|"(?:[^"\\\n]|\\[^\n]|""|"(?![\s,;:&|)\]}>"']|$))*")"""
)
# JSON の文字列の中の JSON（``\"password\": \"...\"``）
_ESCAPED_QUOTED = re.compile(r"""\\(["'])(?:[^\\\n]|\\(?!\1)[^\n])*\\\1""")
_BRACED = re.compile(r"\{(?:[^}\n]|\}\}){0,300}\}")  # ODBC。中の } は }} と書く
# QGIS は http-header の値を ' で囲むだけで、中の ' をエスケープしない
_HEADER_QUOTED = re.compile(r"""'[^\n]*?'(?=\s+[\w:.-]+=|\s*(?:$|\n)|[,;&|)\]}"])""")
_EMPTY_QUOTED = re.compile(r"""(''|"")(?![^\s,;:&|)\]}>])""")
_REST_OF_LINE = re.compile(r"[^\n]*")

_BARE_QUERY = re.compile(rf"""(?:[^\s'"&|<>]|{_INNER_QUOTE}|\|(?!\w+[=:]))*""")
_BARE_HEADER = re.compile(rf"""(?:(?!\s[\w:.-]+=['"])[^\n&'"]|{_INNER_QUOTE}|&(?!{_NEXT_NAME}))*""")
_BARE_OPTION = re.compile(
    rf"""(?:(?!\sauthcfg=)[^|\n'"]|{_INNER_QUOTE_OR_SPACE}|\|(?![\w-]+[=:]))*"""  # 空白も値のうち
)
_BARE_SEMICOLONS = re.compile(
    rf"""(?:[^;\n'"]|{_INNER_QUOTE_OR_SPACE}|;(?![ \t]*[\w -]+=|\s|$))*"""  # ODBC。空白も値のうち
)
_BARE_COMMAS = re.compile(
    rf"""(?:[^,\n'"]|{_INNER_QUOTE_OR_SPACE}|,(?![ \t]*[\w.-]+[ \t]*=|\s|$))*"""
)
_BARE = re.compile(
    rf"""(?:\\[^\n]|[^\s\\'"&;,|]|{_INNER_QUOTE}|&(?!{_NEXT_NAME})"""
    rf"|[;,](?![ \t]*{_NEXT_NAME}|\s|$)"
    r"|\|(?![\w-]+[=:]))+"
    # 空白を引用符なしで含むと、後ろの 1〜2 語は値の続きかもしれない（次の ``名前=`` の手前まで）
    r"""(?:(?:[ \t]+(?![\w.-]+[ \t]*=)[^\s=,;'"()]+){1,2}(?=[ \t]+[\w.-]+=))?"""
)
# ``/path;jsessionid=...?x=1``：URL のパスの中
_BARE_PATH_PARAMETER = re.compile(r"""[^\s;?/#&'"]+""")
# ``GDAL_HTTP_HEADERS=X-Key: ...``：ヘッダの行。空白も値のうち
_HEADER_LIST = re.compile(r"[\w-]{1,100}:[ \t]")
# ``;`` で区切る書き方か：次の ``;`` までに、空白で区切った ``名前=`` が無い
_SEMICOLON_LIST = re.compile(r"(?:(?!\s[\w.-]+[ \t]*=)[^;\n]){0,1000};[ \t]*(?:[\w -]+=|$|\n)")
_QUOTE_START = re.compile(r"""[bBrRuUfF]{0,2}['"]""")


def _quoted_end(text: str, start: int, *, header: bool) -> int | None:
    """引用符（か ``{``）で始まる値の終わり。引用符で始まらなければ None。"""
    if text.startswith('\\"', start) or text.startswith("\\'", start):
        quoted = _ESCAPED_QUOTED.match(text, start)
    elif text.startswith("{", start):
        quoted = _BRACED.match(text, start)
        if quoted is None:
            return None
    elif _QUOTE_START.match(text, start):
        quoted = (_HEADER_QUOTED if header else _QUOTED).match(text, start)
    else:
        return None
    # 閉じる引用符が無い（切り詰めた文など）なら、行の終わりまで
    return (quoted or _REST_OF_LINE.match(text, start)).end()  # type: ignore[union-attr]


def _without_closing(text: str, start: int, end: int) -> int:
    """``(url: https://...?key=abc)`` の、文のほうの閉じ括弧と句読点は残す。"""
    kept = len(text[start:end].rstrip(")]}.,;:"))
    return start + kept if kept else end


# ============================================================
# 規則：名前 = 値
# ============================================================

_ASSIGNMENT = re.compile(
    r"(?<![\w.-])(?P<name>[\w.-]+)(?P<quote>\\?[\"'])?[ \t]{0,8}"
    r"(?P<sep>=>|={1,3}|:(?!//)|：)[ \t\u3000]{0,8}"
)
_PROSE = re.compile(r"[A-Za-z]{1,40}[ \t]+[A-Za-z]{1,40}(?![\w.-]{0,40}[ \t]{0,8}[:=])")
# ``unexpected token: x`` のような短い語は残す
_LONG_WORD = re.compile(r"""(?=[^\s'",;]{0,200}\d)[^\s'",;]{16,}|['"][^\s'"]{8,}['"]""")
_WORD = re.compile(r"""[^\s'",;]+""")
_JSON_WORD = re.compile(r"[^\s,}\])]+")
_HEADER_LINE = re.compile(r"""[^\n'"]*""")
_HEADER_LINE_IN_QUERY = re.compile(r"""[^\n'"&]*""")
# 値ではなく、状態を言う語（``Password: required``、``password=None``）
_NOTHING = re.compile(r"(?:none|null|nil|true|false)(?![^\s,;:&|.)\]}>])", re.IGNORECASE)
_STATE = re.compile(
    r"(?:required|optional|missing|empty|invalid|incorrect|wrong|expired|unknown|unset|set|not|ok|yes"
    r"|no|n/a|none|null|nil|true|false|changed|unchanged|hidden|failed|denied|rejected|accepted"
    r"|error|see|must|is|was|found)(?![^\s,;:.!?)\]}>])",
    re.IGNORECASE,
)
# ``secrets: 3 found``、``Password: 8 characters or more``
_COUNT = re.compile(r"\d{1,3}[ \t]+[A-Za-z]{2,40}(?![\w.-]{0,40}[ \t]{0,8}[:=])")
# ``Tests pass: 12``、``Pass: 3/5``
_RESULT_COUNT = re.compile(r"\d{1,6}(?:/\d{1,6})?(?![^\s,;.)\]])")
_MIXED_WORD = re.compile(r"(?=[^\s_]{0,100}\d)(?=[^\s_]{0,100}[A-Za-z])[^\s_]+(?!\S)")
# ``pwd`` は、いまのフォルダのことでもある
_FOLDER = re.compile(r"""[A-Za-z]:[\\/]|~?/[\w.-]+/|/(?:home|root|tmp|usr|opt)(?![\w.-])""")
# メモリのレイヤの ``field=名前:型``
_FIELD_TYPE = re.compile(
    r"(?:string|text|int\w*|long\w*|double|real|float|decimal|date\w*|time|bool\w*|binary|blob|map"
    r"|json|list|uuid|geometry)(?![^\s(\[&|])",
    re.IGNORECASE,
)
_ASCII = re.compile(r"[!-~]")
_HEADER_LINE_NAME = re.compile(r"(?:proxy-)?authorization|(?:set-)?cookie|x-[\w.-]+", re.IGNORECASE)


def _assignments(text: str) -> Iterator[_Span]:
    position = 0
    while True:
        found = _ASSIGNMENT.search(text, position)
        if found is None:
            return
        position = found.end()
        span = _colon_value(text, found) if found["sep"] in ":：" else _equals_value(text, found)
        if span is not None:
            yield span
            position = max(position, span[1])


def _is_ordinary(name: str, text: str, value: int) -> bool:
    """``名前: 値`` の形の、ふつうの文か（テストの結果、状態、いまのフォルダ）。"""
    lower = name.lower()
    if lower == "pwd" and _FOLDER.match(text, value):
        return True
    if lower == "pass" and _RESULT_COUNT.match(text, value):
        return True
    if name in ("PASS", "Pass") and not _MIXED_WORD.match(text, value):
        return True  # ``PASS: test_a``
    return any(rule.match(text, value) for rule in (_STATE, _COUNT, _PROSE))


def _equals_value(text: str, found: re.Match[str]) -> _Span | None:
    name, start, value = found["name"], found.start(), found.end()
    if value >= len(text) or text[value] in "\r\n`" or _EMPTY_QUOTED.match(text, value):
        return None
    before = text[max(0, start - 12) : start].lower()
    header = before.endswith("http-header:") or name.lower().startswith("header.")
    credential = before.endswith("|credential:")
    option = credential or before.endswith("|option:")
    in_query = before.endswith(("?", "&", "&amp;")) or (
        before.endswith(";")
        and re.search(r"\?[^\s?]{0,300}\Z", text[max(0, start - 300) : start]) is not None
    )
    if found["quote"]:
        # SQL の ``"token" = 5`` は列の名前。パスワードの列を文字と比べるときだけ伏せる
        secret = _is_password_name(name) and text[value] in "'\""
    elif header:
        secret = name.lower().removeprefix("header.") not in _PLAIN_HEADERS
    elif credential:
        secret = _PLAIN_CREDENTIAL.fullmatch(name) is None
    else:
        secret = is_secret_name(name) or (
            (in_query or option) and _QUERY_SECRET_NAME.fullmatch(name) is not None
        )
    plain = not (in_query or header or option)
    folder = name.lower() == "pwd" and before[-1:] != ";" and _FOLDER.match(text, value)
    if plain and (folder or _NOTHING.match(text, value)):
        return None
    if not secret:
        # 値が乱数らしいだけでは伏せない。長いレイヤやプロジェクトの名前と区別できず、
        # どれのことか分からなくなる
        return None
    if _is_masked(text, value):
        return value, value + len(MASK)

    quoted = _quoted_end(text, value, header=header)
    if quoted is not None:
        return value, quoted
    if header:
        pattern = _BARE_HEADER
    elif option:
        pattern = _BARE_OPTION
    elif in_query:
        end = _BARE_QUERY.match(text, value).end()  # type: ignore[union-attr]
        return value, _without_closing(text, value, end)
    elif name.lower().endswith("headers") and _HEADER_LIST.match(text, value):
        pattern = _BARE_OPTION
    elif name.lower().endswith(("sessionid", "sessid")):
        pattern = _BARE_PATH_PARAMETER
    elif before.endswith(";") or _SEMICOLON_LIST.match(text, value):
        pattern = _BARE_SEMICOLONS
    elif before.endswith(","):
        pattern = _BARE_COMMAS
    else:
        pattern = _BARE
    ends = [found.end() for found in [pattern.match(text, value)] if found]
    if pattern is _BARE_SEMICOLONS and (bare := _BARE.match(text, value)):
        ends.append(bare.end())  # どちらの書き方か決められなければ、長いほう
    return (value, max(ends)) if ends else None


def _colon_value(text: str, found: re.Match[str]) -> _Span | None:
    """``"password": "..."``（JSON・Python の dict）と ``Authorization: ...`` の値。"""
    name, start, value = found["name"], found.start(), found.end()
    if value >= len(text) or text[value] in "\r\n`" or _EMPTY_QUOTED.match(text, value):
        return None
    if _is_masked(text, value):
        return None
    if found["quote"]:
        if not is_secret_name(name):
            return None
        if text[value] in "{[(":
            return _group(text, value)
        end = _quoted_end(text, value, header=False)
        if end is not None:
            return value, end
        word = _JSON_WORD.match(text, value)
        return None if word is None or _NOTHING.match(text, value) else word.span()
    if not is_secret_name(name):
        return None
    before = text[max(0, start - 1) : start]
    if before == "|" or (before == "=" and _FIELD_TYPE.match(text, value)):
        return None  # ``|credential:`` は GDAL の option
    if _HEADER_LINE_NAME.fullmatch(name):
        pattern = _HEADER_LINE_IN_QUERY if before == "=" else _HEADER_LINE
        line = pattern.match(text, value)
        return None if line is None or _STATE.fullmatch(line[0].strip()) else line.span()
    if not _is_password_name(name):
        long_word = _LONG_WORD.match(text, value)
        return long_word.span() if long_word else None
    quoted = _quoted_end(text, value, header=False)
    if quoted is not None:
        return value, quoted
    if _is_ordinary(name, text, value):
        return None
    word = _WORD.match(text, value)
    # ``パスワード：未設定``。英数字も記号も無ければ、値ではなく説明
    return word.span() if word and _ASCII.search(word[0]) else None


_GROUP_PART = re.compile(r"""'(?:[^'\\\n]|\\[^\n])*'|"(?:[^"\\\n]|\\[^\n])*"|[^\n]""")
_MAX_GROUP = 300


def _group(text: str, start: int) -> _Span | None:
    """``"password": ["..."]`` の、括弧の中の全部。閉じていなければ行の終わりまで。"""
    depth = 0
    position = start
    for _ in range(_MAX_GROUP):
        part = _GROUP_PART.match(text, position)
        if part is None:
            break
        position = part.end()
        depth += (part[0] in "[{(") - (part[0] in ")}]")
        if depth == 0:
            # 空の ``[]`` は残す
            return (start, position) if position > start + 2 else None
    return _REST_OF_LINE.match(text, start).span()  # type: ignore[union-attr]


def _is_masked(text: str, start: int) -> bool:
    after = start + len(MASK)
    return text.startswith(MASK, start) and not re.match(r"[\w*]", text[after : after + 1])


# ============================================================
# 規則：名前の無い秘密
# ============================================================

_USER = re.compile(r"""[^\s:/?#&=@'"<>|,;\[\]{}()]*""")
# ポート。数字の後ろが英数字でなければ、値の一部ではなく文の続き（``:8080へ接続``）
_PORT = re.compile(
    r"""\d{1,5}(?![A-Za-z0-9_])|(?=[/?#&\s'"|,;.)\]}<>]|$)|[{<$][\w$]*[}>]?|port\b""", re.IGNORECASE
)
_PORT_IN_TEXT = re.compile(r"\d{2,5}(?:[^\x00-\x7f]|:(?:\s|$))")
# 名前がメールアドレス（``//taro@example.jp:値@host``）
_MAIL_USER = re.compile(rf"(?:@{_USER.pattern}){{1,3}}:")
_TO_AT = re.compile(r"[^\n@]{0,200}@")
_TOKEN = re.compile(r"\S{0,300}")
_AUTHORITY = re.compile(rf"(?:[^\s/?#&]|&(?!{_NEXT_NAME}))*")
_WEB_SCHEME = re.compile(r"(?<![A-Za-z])(?:https?|ftps?)\Z", re.IGNORECASE)


def _userinfo(text: str) -> Iterator[_Span]:
    """URL のホストの前（``//名前:値@``）。名前だけなら、Web の URL では token とみなす。

    利用者の打った値は符号化されずに入ることがある（QgsGdalGuiUtils::createProtocolURI）ので、
    ``/`` や空白を含む場合も見る。
    """
    done = 0
    for found in re.finditer("://", text):
        user = _USER.match(text, found.end())
        if user is None or found.start() < done:
            continue
        is_web = _WEB_SCHEME.search(text[max(0, found.start() - 6) : found.start()]) is not None
        at = user.end()
        if text.startswith("@", at):
            mail = _MAIL_USER.match(text, at)
            end = _userinfo_end(text, mail.end(), is_web=is_web) if mail else None
            if mail and end is not None and end > mail.end() and text.startswith("@", end):
                yield mail.end(), end
                done = end
            elif is_web and at > user.start():
                yield user.start(), at
            continue
        if not text.startswith(":", at):
            continue
        end = _userinfo_end(text, at + 1, is_web=is_web)
        if end is not None and end > at + 1:
            yield at + 1, end
            done = end


def _userinfo_end(text: str, start: int, *, is_web: bool) -> int | None:
    authority = _AUTHORITY.match(text, start).end()  # type: ignore[union-attr]
    if _PORT_IN_TEXT.match(text, start):
        return None
    at = text.rfind("@", start, authority)
    if at >= 0:
        return at
    if _PORT.match(text, start):
        return None
    word = _TOKEN.match(text, start).end()  # type: ignore[union-attr]
    at = text.rfind("@", start, word)
    if at >= 0:
        return at
    line = _TO_AT.match(text, start)
    if line is not None:
        return line.end() - 1
    # ``@`` より前で切れた文
    return authority if is_web or authority == len(text) else None


def _user_slash_password(text: str) -> Iterator[_Span]:
    """``OCI:名前/値@...``・``ODBC:名前/値@...``（GDAL の Oracle と ODBC）。"""
    for found in re.finditer(
        r"""\b(OCI|ODBC|GEORASTER|GEOR|ORACLE):[^\s/@,:'"]*/(?!/)""", text, re.IGNORECASE
    ):
        start = found.end()
        word = _TOKEN.match(text, start).end()  # type: ignore[union-attr]
        at = text.rfind("@", start, word)
        if at < 0:
            line = _TO_AT.match(text, start)
            at = line.end() - 1 if line else -1
        if at < 0 and found[1].upper() == "OCI":
            at = word
        if at > start:
            yield start, at


# 伏せる所を ``v`` に取る
_SHAPES = tuple(
    re.compile(pattern, flags)
    for pattern, flags in (
        # SDE:host,PORT:5151,データベース,利用者,値[,レイヤ]
        (r"\bSDE:(?:[^,\n]{0,200},){4}(?P<v>[^\n]+)", 0),
        (r"\bGEOR(?:ASTER)?:[^,/\s]+,(?P<v>[^,\n]+)", re.IGNORECASE),
        (r"/vsicrypt/[^\s|]{0,300}?\bkey(?:_b64)?=(?P<v>[^,\s|]+)", re.IGNORECASE),
        (
            r"""\bPRAGMA[ \t]+(?:hex)?(?:re)?key[ \t]*=[ \t]*(?P<v>'[^'\n]*'|"[^"\n]*"|\S+)""",
            re.IGNORECASE,
        ),
        (r"""\b(?:password|identified[ \t]+by)[ \t]+(?P<v>'[^'\n]+'|"[^"\n]+")""", re.IGNORECASE),
        (r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?P<v>.*?)(?:-----END|\Z)", re.DOTALL),
        # 数字か記号を含むものだけ（``Basic authentication failed`` は文）
        (
            r"\b(?:Bearer|Basic|Digest)[ \t]+(?P<v>(?=[\w.~+/-]*(?:\d|=+(?!\w)))[\w.~+/-]{8,}=*)",
            re.IGNORECASE,
        ),
        (r"(?<![\w-])(?P<v>(?:[ps]k\.)?eyJ[\w-]{8,}\.[\w-]{8,}(?:\.[\w-]*)?)", 0),  # JWT、Mapbox
        (r"(?<![\w-])(?P<v>AIza[\w-]{35})(?![\w-])", 0),  # Google
        (r"(?<![A-Za-z0-9])(?P<v>(?:AKIA|ASIA)[A-Z0-9]{16})(?![A-Za-z0-9])", 0),  # AWS
    )
)
# 名前が秘密のときだけ伏せる
_NAMED_SHAPES = (
    re.compile(r"<(?P<name>[\w.:-]+)(?:\s[^<>]*)?>(?P<v>[^<]+)</"),  # GDAL の XML の <UserPwd>
    re.compile(
        r"""(?<![\w-])--(?:config[ \t]+)?(?P<name>[\w.-]+)[ \t]+"""
        r"""(?P<v>"[^"\n]*"|'[^'\n]*'|[^\s-]\S*)"""
    ),
)


# QGIS の設定の XML（``<Option name="password" value="..."/>``）
_TAG = re.compile(r"<(?P<name>\w[\w.:-]{0,100})(?P<rest>\s[^<>]{0,2000})")
_ATTRIBUTE = re.compile(r"""\b(?P<name>name|key|value)\s?=\s?(?P<v>"[^"]*"|'[^']*')""")
# ``('X-Api-Key', '...')``：ヘッダの組、``setPassword("...")``
_PAIR = re.compile(
    r"""[(\[]\s?[bu]?(['"])(?P<name>[\w.-]{1,100})\1\s?,\s?(?P<v>[bu]?'[^'\n]{1,2000}'|[bu]?"[^"\n]{1,2000}")"""
    r"""\s?[)\]]"""
)
_SETTER = re.compile(
    r"""\bset(?P<name>\w{1,100})\(\s?(?P<v>[bru]?'[^'\n]{1,2000}'|[bru]?"[^"\n]{1,2000}")"""
)
_PLAIN_WORD = re.compile(r"""[bu]?['"][a-z]+(?:_[a-z]+)*['"]""")


def _markup(text: str) -> Iterator[_Span]:
    """名前と値が離れている書き方：XML の属性、ヘッダの組、``setPassword("...")``。"""
    for tag in _TAG.finditer(text):
        found = {a["name"]: a for a in _ATTRIBUTE.finditer(tag["rest"])}
        named = found.get("name") or found.get("key")
        name = named["v"][1:-1] if named else tag["name"]
        if "value" in found and is_secret_name(name) and len(found["value"]["v"]) > 2:
            start, end = found["value"].span("v")
            yield tag.start("rest") + start, tag.start("rest") + end
    for pair in _PAIR.finditer(text):
        # ``('password', 'user_name')`` は、列の名前を並べたものかもしれない
        if is_secret_name(pair["name"]) and not _PLAIN_WORD.fullmatch(pair["v"]):
            yield pair.span("v")
    for call in _SETTER.finditer(text):
        if is_secret_name(call["name"]):
            yield call.span("v")


def _shapes(text: str) -> Iterator[_Span]:
    for pattern in _SHAPES:
        for found in pattern.finditer(text):
            yield found.span("v")
    for pattern in _NAMED_SHAPES:
        for found in pattern.finditer(text):
            if is_secret_name(found["name"]):
                yield found.span("v")


# ============================================================
# 符号化を戻しながら当てる
# ============================================================

_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")
_MAX_DECODES = 5


def _decode(text: str, offsets: Sequence[int]) -> tuple[str, list[int]]:
    """``%XX`` を 1 段戻した文と、その 1 文字ずつの、元の文での位置（最後は元の長さ）。"""
    pieces: list[str] = []
    moved: list[int] = []
    position = 0
    for found in _ESCAPE.finditer(text):
        byte = int(found[1], 16)
        pieces += (text[position : found.start()], chr(byte) if byte < 0x80 else "\ufffd")
        moved.extend(offsets[position : found.start() + 1])
        position = found.end()
    pieces.append(text[position:])
    moved.extend(offsets[position:])
    return "".join(pieces), moved


def _secret_spans(text: str) -> list[_Span]:
    """伏せる所（始め, 終わり）。重なりと隣り合わせはまとめ、前から順に並べる。"""
    found: list[_Span] = []
    current = text
    offsets: Sequence[int] = range(len(text) + 1)
    for _ in range(_MAX_DECODES + 1):
        for rule in (_assignments, _userinfo, _user_slash_password, _shapes, _markup):
            found += [(offsets[start], offsets[end]) for start, end in rule(current)]
        if _ESCAPE.search(current) is None:
            break
        current, offsets = _decode(current, offsets)
    merged: list[_Span] = []
    for start, end in sorted(found):
        if start >= end:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _replace(text: str, spans: list[_Span]) -> str:
    pieces: list[str] = []
    position = 0
    for start, end in spans:
        pieces += (text[position:start], MASK)
        position = end
    pieces.append(text[position:])
    return "".join(pieces)


def mask_secrets(source: str) -> str:
    """``source`` の、パスワード・トークン・API キーの値を ``***`` にする。

    レイヤのソースだけでなく、URL や接続の文字列が混ざる文（ログ・例外）にも使える。
    """
    return _replace(source, _secret_spans(source))


_FRAME_LINE = re.compile(r'\s*File ".*", line \d+')


def mask_traceback(text: str) -> str:
    """traceback の文の秘密を伏せる。引いたソースの行は、引用符の中だけを伏せる。

    ソースの行の ``token = next(tokens)`` は式で、秘密の値ではない。伏せると、どこで落ちたか
    が読めなくなる。
    """
    lines = text.split("\n")
    out: list[str] = []
    rest: list[str] = []  # 続けて読む、ソースでない行（複数行の値もまとめて見る）
    for i, line in enumerate(lines):
        if i and _FRAME_LINE.match(lines[i - 1]) and line.startswith("    "):
            out.append(mask_secrets("\n".join(rest)))
            rest = []
            out.append(_replace(line, [s for s in _secret_spans(line) if _in_quotes(line, *s)]))
        else:
            rest.append(line)
    if rest:
        out.append(mask_secrets("\n".join(rest)))
    return "\n".join(out)


def _in_quotes(line: str, start: int, end: int) -> bool:
    quotes = sum(line.count(q, 0, start) for q in "'\"")
    return quotes % 2 == 1 or line[start : start + 3].lstrip("bBrRuUfF")[:1] in ("'", '"')
