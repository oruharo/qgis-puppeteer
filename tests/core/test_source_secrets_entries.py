"""レイヤの ``source``・プロジェクトの場所・QGIS の文の、秘密が入りうる形を総当たりする。

QGIS 3.34.6・3.44.9・4.4.1 のソースで、文字列を組み立てる所を写した（どこから写したかは、
それぞれの関数に書く）。秘密には、区切りに使われる文字を全部入れて当てる。
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from urllib.parse import quote

import pytest
from qgis_puppeteer.qgis_tools.source_secrets import is_secret_name, mask_secrets, mask_traceback

# 秘密の 3 つの切れ端。1 つでも残れば漏れ
PARTS = ("Kx7Qz", "Wv9Rt", "Zp4Hj")


def pct(text: str) -> str:
    """``QUrl::toPercentEncoding``。"""
    return quote(text, safe="")


def spaced(**params: str) -> str:
    """``QgsDataSourceUri::uri``：``名前='値'``。``\\`` と ``'`` だけをエスケープする。"""
    return " ".join(
        "{}='{}'".format(name, value.replace("\\", "\\\\").replace("'", "\\'"))
        for name, value in params.items()
    )


def encoded(**params: str) -> str:
    """``QgsDataSourceUri::encodedUri``：``名前=符号化した値&...``。"""
    return "&".join(f"{name}={pct(value)}" for name, value in params.items())


def project_uri(scheme: str, secret: str) -> str:
    """``QgsPostgresProjectStorage::encodeUri`` と Oracle の同じ関数（``QUrl::toEncoded``）。"""
    password = quote(secret, safe="!$&'()*+,;=")  # QUrl は、ここで区切りにならない文字を残す
    return f"{scheme}://alice:{password}@db:5432?sslmode=disable&dbname=gis&schema=s&project=city"


HANA_SPECIAL = set("[]{}(),;?*=!@")


def hana(secret: str) -> str:
    """``QgsHanaConnectionStringBuilder::toString``。"""
    value = "{" + secret.replace("}", "}}") + "}" if set(secret) & HANA_SPECIAL else secret
    return f"DRIVER=HDBODBCW;SERVERNODE=db:39015;UID=me;PWD={value};CURRENTSCHEMA=s"


# 秘密を受けて、その形の文字列を返す
QGIS_FORMS: dict[str, Callable[[str], str]] = {
    # QgsDataSourceUri::uri（postgres・mssql・oracle・hana・spatialite・postgresraster）
    "database": lambda s: (
        "dbname='gis' host=db port=5432 "
        + spaced(user="me", password=s)
        + ' sslmode=disable key=\'id\' srid=6677 type=Point table="p"."roads" (geom) sql="a" > 1'
    ),
    "database_last": lambda s: "dbname='gis' host=db " + spaced(user="me", password=s),
    "hana_proxy": lambda s: "dbname='gis' " + spaced(proxyPassword=s, proxyPort="80"),
    "hana_odbc": hana,
    "mssql_qodbc": lambda s: (
        f"driver={{SQL Server}};server=db;database=gis;uid=me;PWD={{{s.replace('}', '}}')}}}"
    ),
    # QgsXyzConnection・QgsVectorTileProviderConnection・QgsTiledSceneProviderConnection・
    # QgsStacConnection・QgsOwsConnection（wms・wcs・wmts）の encodedUri
    "xyz_password": lambda s: encoded(
        type="xyz", url="https://e.com/{z}/{x}/{y}.png", zmax="19", username="me", password=s
    ),
    "password_first": lambda s: encoded(password=s, url="https://e.com/wms", layers="a"),
    "xyz_key": lambda s: encoded(
        type="xyz", url=f"https://e.com/1.png?key={pct(s)}&v=1", zmax="19"
    ),
    "xyz_key_last": lambda s: encoded(type="xyz", url=f"https://e.com/1.png?v=1&apikey={pct(s)}"),
    "style_url": lambda s: encoded(type="xyz", styleUrl=f"https://e.com/s.json?key={pct(s)}"),
    "encoded_header": lambda s: f"url=https%3A%2F%2Fe.com&http-header:X-Key={pct(s)}&layers=a",
    # wfs・oapif・arcgis（afs・ams）・sensorthings は uri()
    "wfs_password": lambda s: spaced(
        pagingEnabled="true",
        typename="ns:roads",
        url="https://e.com/wfs",
        username="me",
        password=s,
    ),
    "arcgis_token": lambda s: spaced(
        crs="EPSG:3857", url=f"https://e.com/FeatureServer/0?token={pct(s)}"
    ),
    # QgsHttpHeaders::toSpacedString は、値の中の ' をエスケープしない
    "spaced_header": lambda s: f"url='https://e.com' http-header:Authorization='Bearer {s}'",
    "spaced_header_then": lambda s: f"http-header:X-Key='{s}' referer='r' table=\"t\"",
    # QgsGdalProviderBase::encodeGdalUri と QgsOgrProviderMetadata::encodeUri
    "credential": lambda s: (
        "/vsis3/bucket/a.tif|option:NUM_THREADS=2|credential:AWS_REGION=eu"
        f"|credential:AWS_SECRET_ACCESS_KEY={s}|subset=a = 1 authcfg='abc1234'"
    ),
    "credential_unknown_name": lambda s: f"/vsiaz/c/a.gpkg|layername=a|credential:SOMETHING={s}",
    "option_userpwd": lambda s: f"OAPIF:https://e.com|option:USERPWD=me:{s}|option:PAGE_SIZE=10",
    "option_key": lambda s: f"AmigoCloud:x|option:AMIGOCLOUD_API_KEY={s}",
    # QgsGdalCloudProviderConnection::encodedUri
    "cloud_connection": lambda s: encoded(
        container="c", credentialOptions=f"AWS_REGION=eu|AWS_SECRET_ACCESS_KEY={s}", handler="vsis3"
    ),
    # GDAL の /vsicurl?
    "vsicurl_header": lambda s: (
        f"/vsicurl?header.Authorization=Bearer%20{pct(s)}&url=https%3A%2F%2Fe"
    ),
    "vsicurl_cookie": lambda s: f"/vsicurl?cookie={pct(s)}&list_dir=no&url=https%3A%2F%2Fe",
    "vsicurl_sas": lambda s: f"/vsicurl/https://e.com/a.tif?sv=2021&sig={pct(s)}|layername=a",
    # QgsGdalGuiUtils::createDatabaseURI。値をエスケープしない
    "gdal_pg": lambda s: f"PG:dbname='gis' host='db' port='5432' user='me' password='{s}' ",
    "gdal_mysql": lambda s: f"MySQL:gis,host=db,port=3306,user=me,password={s}",
    "gdal_mssql": lambda s: f"MSSQL:;server=db,1433;uid=me;pwd={s};database=gis",
    "gdal_ingres": lambda s: f"@driver=ingres,dbname=gis,userid=me,password={s}",
    "gdal_sde": lambda s: f"SDE:db,PORT:5151,gis,me,{s}",
    "gdal_oci": lambda s: f"OCI:me/{s}@db:1521/gis",
    "gdal_odbc": lambda s: f"ODBC:me/{s}@gis",
    # QgsGdalGuiUtils::createProtocolURI。値を符号化しない
    "gdal_protocol": lambda s: f"/vsicurl/https://me:{s}@e.com/a.tif",
    # プロジェクトの場所
    "project_postgres": lambda s: project_uri("postgresql", s),
    "project_oracle": lambda s: project_uri("oracle", s),
    # QgsVirtualLayerDefinition::toUrl は、元のレイヤのソースを符号化して入れる
    "virtual_layer": lambda s: (
        "?layer=postgres:" + pct("dbname='gis' " + spaced(password=s)) + ":roads:UTF-8&query=SELECT"
    ),
    "virtual_layer_xyz": lambda s: (
        "?layer=wms:" + pct(encoded(url=f"https://e?key={pct(s)}")) + ":a:"
    ),
    # GDAL の WMS ドライバの XML
    "gdal_wms_xml": lambda s: f"<GDAL_WMS><UserPwd>me:{s.replace('<', '')}</UserPwd></GDAL_WMS>",
}

# 値をエスケープも符号化もしない所では、その書き方の区切りを含む値は、QGIS でも開けない
_BREAKS_ITSELF: dict[str, str] = {
    "gdal_pg": "' ",
    "gdal_mysql": ",=",
    "gdal_mssql": ";=",
    "gdal_ingres": ",=",
    "gdal_sde": "'",
    "credential": "|=",
    "credential_unknown_name": "|=",
    "option_userpwd": "|=",
    "option_key": "|=",
    "gdal_wms_xml": "<",
    "spaced_header": "' ",
    "spaced_header_then": "' ",
}
JOINS = ["", *" '\"\\&;,|/@:#?=+%{}()[]<>!$*", "' ", "&b=", ";b=", ",b=", " b=", "%26", "%27", "日"]


def _readable(name: str, join: str) -> bool:
    return len(join) == 1 or not set(join) & set(_BREAKS_ITSELF.get(name, ""))


@pytest.mark.parametrize(
    ("name", "join"),
    [(name, join) for name in QGIS_FORMS for join in JOINS if _readable(name, join)],
)
def test_no_part_of_the_secret_is_left(name: str, join: str) -> None:
    source = QGIS_FORMS[name](join.join(PARTS))
    masked = mask_secrets(source)
    assert [part for part in PARTS if part in masked] == [], masked
    assert mask_secrets(masked) == masked


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (
            "database",
            "dbname='gis' host=db port=5432 user='me' password=*** sslmode=disable key='id' "
            'srid=6677 type=Point table="p"."roads" (geom) sql="a" > 1',
        ),
        (
            "project_postgres",
            "postgresql://alice:***@db:5432?sslmode=disable&dbname=gis&schema=s&project=city",
        ),
        (
            "credential",
            "/vsis3/bucket/a.tif|option:NUM_THREADS=2|credential:AWS_REGION=eu"
            "|credential:AWS_SECRET_ACCESS_KEY=***|subset=a = 1 authcfg='abc1234'",
        ),
        ("vsicurl_sas", "/vsicurl/https://e.com/a.tif?sv=2021&sig=***|layername=a"),
        ("xyz_key", "type=xyz&url=https%3A%2F%2Fe.com%2F1.png%3Fkey%3D***%26v%3D1&zmax=19"),
        ("gdal_mssql", "MSSQL:;server=db,1433;uid=me;pwd=***;database=gis"),
        ("gdal_oci", "OCI:me/***@db:1521/gis"),
        ("hana_odbc", "DRIVER=HDBODBCW;SERVERNODE=db:39015;UID=me;PWD=***;CURRENTSCHEMA=s"),
    ],
)
def test_the_rest_of_the_form_is_kept(name: str, expected: str) -> None:
    assert mask_secrets(QGIS_FORMS[name]("".join(PARTS))) == expected


@pytest.mark.parametrize(
    "name",
    [
        "key",
        "apikey",
        "api_key",
        "api-key",
        "subscription-key",
        "Ocp-Apim-Subscription-Key",
        "map-key",
        "map_key",
        "k",
        "appid",
        "app_id",
        "app_code",
        "code",
        "sig",
        "tk",
        "auth",
        "authkey",
        "access_token",
        "token",
        "client_secret",
        "secretkey",
        "ticket",
        "session",
        "sessionid",
        "sid",
        "jwt",
        "bearer",
        "authorization",
        "lic",
        "license",
        "pin",
        "hmac",
        "Signature",
        "X-Amz-Signature",
        "X-Amz-Credential",
        "X-Amz-Security-Token",
        "Policy",
        "password",
        "pwd",
        "pass",
        "passwd",
        "userpass",
    ],
)
def test_url_query_names(name: str) -> None:
    url = f"https://e.com/t?v=1&{name}=S3cret&layers=a"
    masked = f"https://e.com/t?v=1&{name}=***&layers=a"
    assert mask_secrets(url) == masked
    assert (
        mask_secrets(f"type=xyz&url={pct(url)}&zmax=9")
        == f"type=xyz&url={pct(masked).replace('%2A', '*')}&zmax=9"
    )
    assert mask_secrets(url.replace("&", "&amp;")) == masked.replace("&", "&amp;")


# QGIS の文。%1 に URL や接続の文字列が入る
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # qgswmsprovider.cpp・qgsnetworkaccessmanager.cpp・qgsrasterlayer.cpp
        (
            "Map request failed [error: Forbidden url: https://e.com/1.png?key=S3cret]",
            "Map request failed [error: Forbidden url: https://e.com/1.png?key=***]",
        ),
        (
            "Tile request max retry error. Failed 3 requests for tile 4 of tileRequest 5 "
            "(url: https://e.com/1.png?apikey=S3cret)",
            "Tile request max retry error. Failed 3 requests for tile 4 of tileRequest 5 "
            "(url: https://e.com/1.png?apikey=***)",
        ),
        (
            "Network request https://e.com/a?token=S3cret timed out",
            "Network request https://e.com/a?token=*** timed out",
        ),
        (
            "Provider is not valid (provider: wms, URI: type=xyz&url=https://e.com?key=S3cret&zmax=1)",
            "Provider is not valid (provider: wms, URI: type=xyz&url=https://e.com?key=***&zmax=1)",
        ),
        # 例外の文と、ログに出した dict
        (
            "{'user': 'me', 'password': 'S3cret x', 'n': 1}",
            "{'user': 'me', 'password': ***, 'n': 1}",
        ),
        (json.dumps({"token": "S3cret", "n": None}), '{"token": ***, "n": null}'),
        (json.dumps(json.dumps({"token": "S3cret", "n": 1})), '"{\\"token\\": ***, \\"n\\": 1}"'),
        ("Authorization: Bearer S3cretS3cret==\nAccept: */*", "Authorization: ***\nAccept: */*"),
        ("sent Bearer S3cretS3cret to the server", "sent Bearer *** to the server"),
        ("login failed for me, password: S3cret", "login failed for me, password: ***"),
        (
            "ogr2ogr --config AWS_SECRET_ACCESS_KEY S3cret a.gpkg",
            "ogr2ogr --config AWS_SECRET_ACCESS_KEY *** a.gpkg",
        ),
        ("SQL: ALTER USER me PASSWORD 'S3cret'", "SQL: ALTER USER me PASSWORD ***"),
        ("PRAGMA key = 'S3cret'", "PRAGMA key = ***"),
        # 途中で切れた文
        ("exec: connect(host='db', password='S3cret S3", "exec: connect(host='db', password=***"),
        ("could not open https://me:S3cret", "could not open https://me:***"),
        ("https://S3cret@e.com/a", "https://***@e.com/a"),
    ],
)
def test_messages(text: str, expected: str) -> None:
    assert mask_secrets(text) == expected
    assert mask_secrets(expected) == expected


@pytest.mark.parametrize(
    "text",
    [
        # ファイル
        "C:/data/roads.gpkg|layername=roads|geometrytype=Point|subset=\"key\" = 'a'",
        "C:/data/secret/token.gpkg|layername=api_key",
        "/home/me/passwords/key.shp",
        "GPKG:C:/data/a.gpkg:tokens",
        "/vsizip/C:/data/a.zip/b.shp|option:ENCODING=UTF-8|option:LIST_ALL_TABLES=YES",
        "/vsis3/bucket/key/a.tif|credential:AWS_REGION=eu-west-1|credential:AWS_NO_SIGN_REQUEST=YES",
        "file:///C:/data/a.csv?type=csv&detectTypes=yes&xField=key&yField=code&crs=EPSG:4326",
        "Point?crs=EPSG:4326&field=token:string(20)&field=password:string(20)&uid={12-34}",
        "geopackage:C:/data/a.gpkg?projectName=city",
        # データベース
        "dbname='gis' host=db user='me' key='id' checkPrimaryKeyUnicity='0' table=\"p\".\"token\"",
        "service='gis' authcfg=abc1234 key='code' srid=6677 sql=\"pass\" = 1",
        "service='gis' sslmode=verify-full sslkey='/home/me/k.pem' sslcert='/home/me/c.pem'",
        "postgresql://alice@db:5432?dbname=gis&schema=public&project=city",
        # Web
        "type=xyz&url=https://tile.example.com/%7Bz%7D/%7Bx%7D/%7By%7D.png&zmax=19&zmin=0",
        "https://host:8080/tiles/1/2/3@2x.png?size=256&style=key",
        "authcfg=abc1234&contextualWMSLegend=0&crs=EPSG:3857&dpiMode=7&format=image/png&layers=a&styles",
        "https://e.com/wms?SERVICE=WMS&REQUEST=GetMap&BBOX=1,2,3,4&TIME=2020-01-01T00:00:00Z&WIDTH=256",
        "https://www.arcgis.com/sharing/rest/content/items/0123456789abcdef0123456789abcdef?f=json",
        "https://e.com/data?id=0123456789abcdef0123456789abcdef&f=json",
        "crs='EPSG:3857' url='https://e.com/FeatureServer/0' http-header:referer='https://a.example'",
        "see http://host:port/path, http://{host}:{port}/ and http://localhost:1234",
        # ふつうの文
        'password authentication failed for user "me"',
        "Wrong password: check the connection settings",
        "SyntaxError: unexpected token: ')' at line 3",
        "KeyError: 'token'",
        "Basic authentication failed; the bearer token expired",
        "Primary key field 'id' for view/query not unique.",
        "started for a test (launch_token=lt-3f9a0c4e7b2d18a65c01)",
        "pass `token=` and `password=` to connect",
        "the key=value pairs and a code=5 result",
        "max_tokens=100 token_type=bearer secretary=Bob primary_key=id foreign_key=road_id",
        "認証に失敗しました：パスワードを確かめてください（key=1）",
        "Traceback (most recent call last):",
        "password='' user='me'",
        "mail me@example.com or https://example.com/a@b",
        "100%25 done, 50% left, %zz",
    ],
)
def test_text_without_a_secret_is_not_changed(text: str) -> None:
    assert mask_secrets(text) == text


def test_the_source_lines_of_a_traceback_stay_readable() -> None:
    text = (
        "Traceback (most recent call last):\n"
        '  File "C:/p/a.py", line 3, in run\n'
        "    token = next(tokens)\n"
        '  File "C:/p/a.py", line 9, in connect\n'
        "    connect(host, password='S3cret', token=token)\n"
        "            ^^^^^^^^^^^^^^^^^^^^^^^\n"
        "ValueError: https://e.com/?key=S3cret\n"
    )
    assert mask_traceback(text) == text.replace("'S3cret'", "***").replace("key=S3cret", "key=***")


MB = 1_000_000


@pytest.mark.parametrize(
    "unit",
    [
        "the layer was loaded from the key server without any problem. ", "a", "a.", "a:", "a=",
        " ", "=", "'", '"', "\\", "%", "%25", "%26", "%3D", "&", "&a=1", ";", ",", "|", "{",
        "}", "://", "://a:", "://a:b", "@", "a@", "<", "<a ", "<password>", "key=", "?key=",
        "&key=a", "password=", "password='", "password='a' ", "password={", "password: ",
        '"password": ', "http-header:a='", "http-header:a=", "|credential:a=", "|option:",
        "SDE:", "OCI:a/", "PWD=a;", "PWD=a b", "password=a b ", "Bearer a", "eyJ",
        "-----BEGIN PRIVATE KEY-----", "/vsicrypt/", "--a ", "--config password ",
        "PRAGMA key=", "password '", "\n", "a\n", "password='a\n", "0", "あ",
    ],
    ids=repr,
)  # fmt: skip
def test_a_long_text_does_not_hang(unit: str) -> None:
    """1 MB。固まる正規表現なら何分もかかる。上限は、混んだ機械でも落ちない長さにする。"""
    text = unit * (MB // len(unit))
    started = time.perf_counter()
    mask_secrets(text)
    assert time.perf_counter() - started < 30


def test_secret_names() -> None:
    assert all(map(is_secret_name, ["password", "db_password", "apiKey", "accessToken", "PWD"]))
    assert not any(map(is_secret_name, ["key", "path", "token_type", "password_file", "user", ""]))
