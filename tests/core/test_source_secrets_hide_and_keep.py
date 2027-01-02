"""``mask_secrets`` が伏せるものと、似ているが残すもの。

伏せすぎると、どのレイヤやプロジェクトのことか、なぜ失敗したかが読めなくなる。
"""

from __future__ import annotations

import time

import pytest
from qgis_puppeteer.qgis_tools.source_secrets import mask_secrets

HIDDEN = [
    # 名前がメールアドレス
    ("https://taro@example.co.jp:S3cret@host/a.tif", "https://taro@example.co.jp:***@host/a.tif"),
    ("postgresql://u@h:S3cret@db:5432?project=a", "postgresql://u@h:***@db:5432?project=a"),
    ("https://a@b@example.jp:S3cret@host/a", "https://a@b@example.jp:***@host/a"),
    # 数字で始まるパスワードは、ポートではない
    ("https://user:123!abc@host/a", None),
    ("https://user:8080abc@host/a", None),
    # 日本語の文
    ("パスワード：S3cret", "パスワード：***"),
    ("password：S3cret", "password：***"),
    ("パスワード: S3cret", "パスワード: ***"),
    # 名前と値が離れている
    ('<Option name="password" value="S3cret"/>', '<Option name="password" value=***/>'),
    ('<Option type="QString" value="S3cret" name="password"/>', None),
    ('<password value="S3cret"/>', "<password value=***/>"),
    ('{"password": ["S3cret"]}', '{"password": ***}'),
    ('{"password": ["S3cret", "x]y"], "host": "db"}', '{"password": ***, "host": "db"}'),
    ("{'password': ('S3cret',)}", "{'password': ***}"),
    ('{"password": ["S3cret', '{"password": ***'),
    ("('X-Api-Key', 'S3cret')", "('X-Api-Key', ***)"),
    ("GDAL_HTTP_HEADERS=X-Key: S3cret", "GDAL_HTTP_HEADERS=***"),
    ("https://e.jp/a;jsessionid=S3cret?x=1", "https://e.jp/a;jsessionid=***?x=1"),
    ("https://e.jp/a;jsessionid=S3cret.node1", "https://e.jp/a;jsessionid=***"),
    # ふつうの文と似ている
    ("Password: S3cret", "Password: ***"),
    ("pass: S3cret9", None),
    ("pwd: S3cret", "pwd: ***"),
    ("pwd=S3cret", "pwd=***"),
    ("Secret: S3cret", "Secret: ***"),
]


@pytest.mark.parametrize(("text", "expected"), HIDDEN, ids=[text for text, _ in HIDDEN])
def test_hidden(text: str, expected: str | None) -> None:
    masked = mask_secrets(text)
    for part in ("S3cret", "123!abc", "8080abc"):
        assert part not in masked
    if expected is not None:
        assert masked == expected


NAME = "MunicipalBoundaries2026PlanA"


@pytest.mark.parametrize(
    "text",
    [
        # 長い名前
        f"postgresql://db:5432?dbname=gis&schema=public&project={NAME}",
        *(
            f"https://e.jp/wms?{name}={NAME}&x=1"
            for name in ("layers", "layer", "typename", "styles", "tilematrixset", "xField")
        ),
        "https://e.jp/wms?layers=0123456789abcdef0123456789abcdef",
        # ポートの後ろに文が続く
        "http://localhost:8080へ接続できません",
        "http://localhost:8080へ接続できません（admin@example.com へ連絡）",
        "http://localhost:8080: Connection refused (contact admin@example.com)",
        "http://localhost:8080、次に http://localhost:8081。",
        "http://localhost:8080 refused",
        "http://localhost:8080/a?x=1",
        # テストの結果、状態、いまのフォルダ
        "Tests pass: 12, fail: 0",
        "Pass: 3/5",
        "PASS: test_a",
        "Password: required",
        "Password: 8 characters or more",
        "Secret: none",
        "secrets: 3 found",
        "pwd: /home/alice/work",
        "pwd: C:/work/a",
        "password=None",
        "パスワード：未設定",
        "パスワードの長さ：8",
        # 空の入れ物、秘密でない名前
        '{"password": []}',
        '<Option name="host" value="db"/>',
        '<Option name="password" value=""/>',
        "('name', 'S3cret')",
        "('password', 'user_name')",
    ],
)
def test_ordinary_text_is_kept(text: str) -> None:
    assert mask_secrets(text) == text


@pytest.mark.parametrize(
    "unit", [")", "?key=)))", "<a name=", '"password": [', "://a@b:c", "PASS: a1", "('a',"]
)
def test_time_grows_with_the_length(unit: str) -> None:
    text = ("?key=" + unit * 40_000)[:40_000] + "x"
    started = time.perf_counter()
    mask_secrets(text)
    assert time.perf_counter() - started < 1.5
