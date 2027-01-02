"""レイヤのソースから秘密の値を伏せる。"""

from __future__ import annotations

import pytest
from qgis_puppeteer.qgis_tools.source_secrets import mask_secrets


@pytest.mark.parametrize(
    "source",
    [
        # PostgreSQL。QGIS の publicSource() は、最後の password= と空白入りを残す
        "dbname='gis' host=db user='me' password='S3cret' key='id' table=\"p\".\"t\" (geom)",
        "dbname='gis' host=db user='me' password=S3cret",
        "dbname='gis' password='S3cret S3cret' sslmode=disable",
        r"dbname='gis' password='S3cret\' S3cret' sslmode=disable",
        "PG:dbname=gis password = S3cret",
        "postgresql://me:S3cret@db:5432/gis",
        # ほかのデータベース
        "MYSQL:gis,host=db,user=me,password=S3cret,tables=t",
        "MSSQL:server=db;database=gis;uid=me;PWD=S3cret;tables=t",
        # WMS / WFS / XYZ。中の URL は符号化されていることがある
        "contextualWMSLegend=0&url=https://example.com/wms&username=me&password=S3cret",
        "type=xyz&url=https://example.com/%7Bz%7D/%7Bx%7D.png?apikey=S3cret&zmax=19",
        "type=xyz&url=https%3A%2F%2Fexample.com%2F%7Bz%7D.png%3Fkey%3DS3cret%26v%3D1&zmax=19",
        "type=xyz&url=https%3A%2F%2Fexample.com%2F1.png%3Fv%3D1%26access_token%3DS3cret&zmin=0",
        "url=https%253A%252F%252Fexample.com%253Fapi_key%253DS3cret%2526v%253D1",
        "url=https://me:S3cret@example.com/wms&layers=a",
        "url=https%3A%2F%2Fme%3AS3cret%40example.com%2Fwms&layers=a",
        "/vsicurl/https://example.com/a.tif?sv=1&sig=S3cret%2BS3cret%3D&se=2",
        "/vsicurl/https://example.com/a.tif?X-Amz-Credential=S3cret&X-Amz-Signature=S3cret",
        "url=https://example.com&http-header:Authorization=Bearer S3cret&layers=a",
        "http-header:X-Auth='S3cret' url='https://example.com'",
    ],
)
def test_the_value_is_hidden(source: str) -> None:
    masked = mask_secrets(source)
    assert "S3cret" not in masked
    assert "***" in masked
    # 2 度かけても変わらない（ほかの部分を食べない）
    assert mask_secrets(masked) == masked


def test_the_rest_is_kept() -> None:
    assert (
        mask_secrets("dbname='gis' user='me' password='a b' key='id' authcfg=abc1234 (geom)")
        == "dbname='gis' user='me' password=*** key='id' authcfg=abc1234 (geom)"
    )
    assert (
        mask_secrets("type=xyz&url=https%3A%2F%2Fe.com%2F1.png%3Fkey%3Dabc%26v%3D1&zmax=19")
        == "type=xyz&url=https%3A%2F%2Fe.com%2F1.png%3Fkey%3D***%26v%3D1&zmax=19"
    )


@pytest.mark.parametrize(
    "source",
    [
        "C:/data/roads.gpkg|layername=roads",
        "/data/token/passwords.shp",
        "Point?crs=EPSG:4326&field=token:string(20)&uid={1-2}",
        'dbname=\'gis\' host=db key=\'id\' table="public"."roads" (geom) sql="token" = 5',
        "file:///C:/data/a.csv?type=csv&xField=x&yField=y&crs=EPSG:4326",
        "url=https://example.com:8080/tiles/%7Bz%7D@2x.png&http-header:referer=https://a.example",
        "url=https%3A%2F%2Fexample.com%3A8080%2Ftiles%2F1%402x.png",
    ],
)
def test_a_source_without_a_secret_is_not_changed(source: str) -> None:
    assert mask_secrets(source) == source
