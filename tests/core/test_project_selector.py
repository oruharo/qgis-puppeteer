"""``instance`` を project で選ぶときの規則と、project から作る自動の label。

``list`` / ``use`` / ``request`` / ``wait`` は、どれも ``select_by_selector`` で選ぶ。
"""

from __future__ import annotations

import pytest
from qgis_puppeteer.client import _match_selector
from qgis_puppeteer.hub_state import (
    HubState,
    generate_auto_label,
    project_matches,
    select_by_selector,
    validate_label,
)
from qgis_puppeteer.protocol import InstanceInfo, RegisterRequest, Role

POSTGRES = (
    "postgresql://editor:hunter2@db.example.com:5432/"
    "?sslmode=disable&dbname=gis&schema=public&project=City%20roads"
)
GEOPACKAGE = "geopackage:C:/data/city.gpkg?projectName=roads"


@pytest.mark.parametrize(
    ("selector", "project"),
    [
        # 名前だけ
        ("roads", "C:/prod/roads.qgz"),
        ("roads.qgz", "C:/prod/roads.qgz"),
        ("ROADS", "C:/prod/Roads.QGZ"),
        ("roads.v2", "C:/prod/roads.v2.qgz"),
        ("roads", "/home/me/roads.qgs"),
        ("old.qgz", "old.qgz"),
        # パス
        ("C:/prod/roads.qgz", "C:/prod/roads.qgz"),
        ("c:\\PROD\\roads.qgz", "C:/prod/roads.qgz"),
        ("C:/prod/../prod//roads.qgz", "C:/prod/roads.qgz"),
        ("\\\\Server\\share\\roads.qgz", "//server/share/roads.qgz"),
        ("/home/me/roads.qgz", "/home/me/roads.qgz"),
        # file: の URL
        ("file:///C:/prod/city%20roads.qgz", "C:/prod/city roads.qgz"),
        ("file://C:/prod/roads.qgz", "C:/prod/roads.qgz"),
        ("FILE:///home/me/roads.qgz", "/home/me/roads.qgz"),
        ("file://localhost/home/me/roads.qgz", "/home/me/roads.qgz"),
        ("file://server/share/roads.qgz", "//server/share/roads.qgz"),
        ("C:/prod/roads.qgz", "file:///C:/prod/roads.qgz"),
        ("roads", "file:///C:/prod/roads.qgz"),
        # データベースの中の project
        ("City roads", POSTGRES),
        (POSTGRES, POSTGRES),
        (POSTGRES, POSTGRES.replace("hunter2", "***")),
        ("roads", GEOPACKAGE),
        (GEOPACKAGE, GEOPACKAGE),
    ],
)
def test_matches(selector: str, project: str) -> None:
    assert project_matches(selector, project)


@pytest.mark.parametrize(
    ("selector", "project"),
    [
        # 同じ名前の別のフォルダ
        ("D:/test/roads.qgz", "C:/prod/roads.qgz"),
        ("test/roads.qgz", "C:/prod/roads.qgz"),
        ("prod/roads.qgz", "C:/prod/roads.qgz"),
        ("D:\\test\\roads.qgz", "C:/prod/roads.qgz"),
        ("file:///D:/test/roads.qgz", "C:/prod/roads.qgz"),
        ("C:/prod/roads", "C:/prod/roads.qgz"),
        # ``.`` から後ろは拡張子とは限らない
        ("roads.v2", "C:/prod/roads.qgz"),
        ("roads.bak", "C:/prod/roads.qgz"),
        ("roads", "C:/prod/roads.v2.qgz"),
        ("roads.qgs", "C:/prod/roads.qgz"),
        # POSIX では別のファイル
        ("/home/me/Roads.qgz", "/home/me/roads.qgz"),
        ("Roads", "/home/me/roads.qgz"),
        # データベースの project を、接続先やファイルの名前では選ばない
        ("gis", POSTGRES),
        ("city", GEOPACKAGE),
        ("C:/data/city.gpkg", GEOPACKAGE),
        (POSTGRES.replace("City%20roads", "other"), POSTGRES),
        ("C:/prod/roads.qgz", GEOPACKAGE),
    ],
)
def test_does_not_match(selector: str, project: str) -> None:
    assert not project_matches(selector, project)


def _instance(label: str, project: str | None) -> InstanceInfo:
    return InstanceInfo(instance_id=f"w-{label}", label=label, pid=1, project=project)


def test_list_request_and_wait_use_the_same_rule() -> None:
    state = HubState()
    for conn, (label, project) in enumerate(
        [("prod", "C:/prod/roads.qgz"), ("test", "D:/test/roads.qgz"), ("empty", None)]
    ):
        state.register_worker(
            str(conn),
            RegisterRequest(id="r", role=Role.WORKER, pid=conn + 1, label=label, project=project),
        )
    listed = state.list_instances()
    full = "d:\\test\\roads.qgz"
    test_id = next(i.instance_id for i in listed if i.label == "test")
    assert [i.label for i in select_by_selector(full, listed)] == ["test"]
    assert state.resolve_instance(full).instance_id == test_id
    found = _match_selector(full, listed)
    assert found is not None
    assert found.label == "test"

    # 名前だけなら両方。勝手に選ばない
    assert state.resolve_instance("roads").error.code == "instance_ambiguous"
    assert _match_selector("roads", listed) is None
    assert state.resolve_instance("E:/other/roads.qgz").error.code == "instance_not_found"


def test_a_label_wins_over_a_project() -> None:
    items = [_instance("roads", None), _instance("x", "C:/prod/roads.qgz")]
    assert [i.label for i in select_by_selector("roads", items)] == ["roads"]


@pytest.mark.parametrize(
    ("project", "expected"),
    [
        ("C:/w/@work.qgz", "work-4321"),
        ("C:/w/@@.qgz", "worker-54321"),
        ("C:/w/a\tb\n.qgz", "ab-4321"),
        ("file:///C:/w/city%20roads.qgz", "city roads-4321"),
        ("C:/w/12345.qgz", "12345-4321"),
        (POSTGRES, "City roads-4321"),
        (GEOPACKAGE, "roads-4321"),
        ("postgresql://editor:hunter2@db.example.com/gis", "project-4321"),
        ("postgresql://editor:hun?ter2@db.example.com/?project=roads", "roads-4321"),
        ("other:secret/place", "project-4321"),
    ],
)
def test_automatic_label(project: str, expected: str) -> None:
    label = generate_auto_label(project, 54321)
    assert label == expected
    assert validate_label(label).ok


@pytest.mark.parametrize("length", [100, 124, 250])
def test_a_long_project_name_still_registers(length: int) -> None:
    state = HubState()
    project = "C:/w/" + "a" * length + ".qgz"
    for conn in ("1", "2"):
        outcome = state.register_worker(
            conn, RegisterRequest(id="r", role=Role.WORKER, pid=int(conn) * 10000, project=project)
        )
        assert outcome.ok
