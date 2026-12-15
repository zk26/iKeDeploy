"""Phase 7 测试：INF 解析、驱动包导入、主板映射、hwid 匹配推荐。"""

import json
import os
import tempfile
from pathlib import Path

os.environ.setdefault("IKEDEPLOY_DATA_DIR", tempfile.mkdtemp())

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server.db import db, utcnow  # noqa: E402
from server.deploy import driver_manager  # noqa: E402
from server.main import app  # noqa: E402

client = TestClient(app)

SAMPLE_INF = """; Realtek NIC driver sample
[Version]
Signature = "$Windows NT$"

[Manufacturer]
%RTL%=RTLSection, NTamd64

[RTLSection]
%RTL8168.DeviceDesc% = RTL8168.Install, PCI\\VEN_10EC&DEV_8168
%RTL8125.DeviceDesc% = RTL8125.Install, PCI\\VEN_10EC&DEV_8125, PCI\\VEN_10EC&DEV_3000

[Strings]
RTL8168.DeviceDesc = "Realtek PCIe GbE Family Controller"
"""


def make_pack_tree(inf_content: str = SAMPLE_INF) -> Path:
    root = Path(tempfile.mkdtemp()) / "Realtek-Driver"
    (root / "x64").mkdir(parents=True)
    (root / "x64" / "rt640x64.inf").write_text(inf_content, encoding="utf-8")
    (root / "readme.txt").write_text("driver pack", encoding="utf-8")
    return root


def test_parse_inf_hwids():
    empty = Path(tempfile.mkdtemp()) / "empty.inf"
    empty.write_text("", encoding="utf-8")
    assert driver_manager.parse_inf_hwids(empty) == []
    root = make_pack_tree()
    inf = root / "x64" / "rt640x64.inf"
    hwids = driver_manager.parse_inf_hwids(inf)
    assert "PCI\\VEN_10EC&DEV_8168" in hwids
    assert "PCI\\VEN_10EC&DEV_8125" in hwids
    assert "PCI\\VEN_10EC&DEV_3000" in hwids
    # 注释与字符串节不得混入
    assert all(not h.startswith("%") for h in hwids)


def test_import_pack_from_directory():
    root = make_pack_tree()
    pack = driver_manager.start_import(str(root), "Realtek 网卡")
    assert pack["status"] == "ready"
    assert pack["inf_count"] == 1
    assert pack["hwid_count"] == 3
    hwid_rows = driver_manager.pack_hwids(pack["id"])
    assert {row["hwid"] for row in hwid_rows} >= {
        "PCI\\VEN_10EC&DEV_8168", "PCI\\VEN_10EC&DEV_8125"}
    assert any("rt640x64.inf" in row["inf_name"] for row in hwid_rows)


def test_import_rejects_empty_pack():
    empty = Path(tempfile.mkdtemp()) / "empty"
    empty.mkdir()
    with pytest.raises(ValueError):
        driver_manager.start_import(str(empty))


def test_import_rejects_bad_archive():
    bad = Path(tempfile.mkdtemp()) / "fake.zip"
    bad.write_text("not a zip")
    with pytest.raises(Exception):
        driver_manager.start_import(str(bad))


def test_board_mapping_crud():
    root = make_pack_tree()
    pack = driver_manager.start_import(str(root))
    driver_manager.set_board_mapping("ASUS", "PRIME B760M-K", pack["id"], 50)
    mappings = driver_manager.list_board_mappings()
    assert any(m["pack_id"] == pack["id"] and m["board_vendor"] == "ASUS"
               for m in mappings)
    driver_manager.delete_board_mapping("ASUS", "PRIME B760M-K", pack["id"])
    assert not any(m["pack_id"] == pack["id"] for m in driver_manager.list_board_mappings())


def _seed_machine(machine_id: str, hwids: list[str], vendor: str = "ASUS",
                  product: str = "PRIME B760M-K") -> None:
    db.execute(
        "INSERT OR REPLACE INTO machines (id, smbios_uuid, mac, hostname, "
        "board_vendor, board_product, hwids_json, problem_devices_json, "
        "stage, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'online', ?, ?)",
        (machine_id, machine_id, "AA:BB:CC:DD:EE:30", "PC-" + machine_id[-3:],
         vendor, product, json.dumps(hwids), "[]", utcnow(), utcnow()))


def test_match_priority_exact_hwid_over_board_map():
    """§9.5：精确 hwid 命中的包优先级高于主板映射。"""
    exact_pack = driver_manager.start_import(str(make_pack_tree()), "精确包")
    # 映射包使用不含机器 hwid 的 INF，确保它只能通过主板映射命中
    other_inf = SAMPLE_INF.replace("VEN_10EC&DEV_8168", "VEN_9999&DEV_0001") \
        .replace("VEN_10EC&DEV_8125", "VEN_8888&DEV_0002") \
        .replace("VEN_10EC&DEV_3000", "VEN_7777&DEV_0003")
    board_pack = driver_manager.start_import(str(make_pack_tree(other_inf)), "映射包")
    driver_manager.set_board_mapping("ASUS", "PRIME B760M-K", board_pack["id"], 50)

    _seed_machine("hwid-match-1", ["PCI\\VEN_10EC&DEV_8168"])  # 命中精确包
    machine = db.query_one("SELECT * FROM machines WHERE id = 'hwid-match-1'")
    suggestions = driver_manager.match_packs(machine)
    by_id = {s["pack_id"]: s for s in suggestions}
    assert by_id[exact_pack["id"]]["reason"] == "exact_hwid"
    assert by_id[exact_pack["id"]]["priority"] == 10
    assert by_id[board_pack["id"]]["reason"] == "board_map"


def test_match_by_board_map_only():
    pack = driver_manager.start_import(str(make_pack_tree()), "仅映射")
    driver_manager.set_board_mapping("Gigabyte", "B650 AORUS", pack["id"])
    _seed_machine("hwid-match-2", ["PCI\\VEN_ABCD&DEV_EF01"],
                  vendor="Gigabyte", product="B650 AORUS")
    machine = db.query_one("SELECT * FROM machines WHERE id = 'hwid-match-2'")
    suggestions = driver_manager.match_packs(machine)
    assert len(suggestions) == 1
    assert suggestions[0]["pack_id"] == pack["id"]
    assert suggestions[0]["reason"] == "board_map"


def test_drivers_api_full_cycle():
    root = make_pack_tree()
    pack = client.post("/api/v1/drivers/import", json={
        "source_path": str(root), "name": "API 网卡驱动"}).json()
    assert pack["status"] == "ready"
    assert pack["inf_count"] == 1

    detail = client.get(f"/api/v1/drivers/{pack['id']}").json()
    assert len(detail["hwids"]) == 3
    assert any("rt640x64.inf" in f for f in detail["inf_files"])

    mappings = client.get("/api/v1/drivers/mappings/board").json()
    assert isinstance(mappings["mappings"], list)

    # 设备推荐 + 批准固化
    _seed_machine("hwid-api-1", ["PCI\\VEN_10EC&DEV_8168"])
    suggestions = client.get("/api/v1/machines/hwid-api-1/drivers").json()
    assert any(s["pack_id"] == pack["id"] for s in suggestions["suggestions"])
    approve = client.post("/api/v1/machines/hwid-api-1/drivers/approve").json()
    assert pack["id"] in approve["approved"]
    # 批准后成为已批准主板映射
    mappings = client.get("/api/v1/drivers/mappings/board").json()["mappings"]
    assert any(m["pack_id"] == pack["id"] and m["approved"] for m in mappings)

    # 删除
    assert client.delete(f"/api/v1/drivers/{pack['id']}").json()["ok"]
    assert client.get(f"/api/v1/drivers/{pack['id']}").status_code == 404


def test_drivers_page_renders():
    response = client.get("/drivers")
    assert response.status_code == 200
    assert "导入驱动包" in response.text
    assert "主板驱动映射" in response.text
