"""动态引导菜单测试：批次白名单决策与 MAC 规范化。"""

import os
import tempfile
from pathlib import Path


from server.db import Database, now_ts  # noqa: E402
from server.pxe import bootmenu  # noqa: E402


def setup_db():
    database = Database(Path(tempfile.mkdtemp()) / "pxe.db")
    database.init_schema()
    bootmenu.db = database

    database.execute(
        "INSERT INTO machines (id, mac, smbios_uuid, hostname, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ("m-001", "AA:BB:CC:DD:EE:01", "UUID-0001", "PC-01", now_ts(), now_ts()))
    database.execute(
        "INSERT INTO machines (id, mac, smbios_uuid, hostname, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ("m-002", "AA:BB:CC:DD:EE:02", "UUID-0002", "PC-02", now_ts(), now_ts()))
    database.execute(
        "INSERT INTO jobs (id, name, image_id, status, created_at) VALUES (?, ?, ?, ?, ?)",
        ("job-1", "三年级装机", "img-1", "running", now_ts()))
    database.execute(
        "INSERT INTO job_machines (job_id, machine_id, status, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("job-1", "m-001", "pending", now_ts(), now_ts()))
    # 另一个非运行中批次包含 m-002
    database.execute(
        "INSERT INTO jobs (id, name, image_id, status, created_at) VALUES (?, ?, ?, ?, ?)",
        ("job-2", "已暂停批次", "img-1", "paused", now_ts()))
    database.execute(
        "INSERT INTO job_machines (job_id, machine_id, status, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("job-2", "m-002", "pending", now_ts(), now_ts()))
    return database


def test_normalize_mac():
    assert bootmenu.normalize_mac("aa-bb-cc-dd-ee-01") == "AA:BB:CC:DD:EE:01"
    assert bootmenu.normalize_mac("AA:BB:CC:DD:EE:01") == "AA:BB:CC:DD:EE:01"
    assert bootmenu.normalize_mac("aabb.ccdd.ee01") == "AA:BB:CC:DD:EE:01"


def test_whitelist_machine_enters_deploy():
    setup_db()
    script = bootmenu.render_boot_script(mac="aa:bb:cc:dd:ee:01")
    assert "wimboot" in script
    assert "boot.wim" in script
    assert "sanboot" not in script


def test_uuid_fallback_matching():
    setup_db()
    script = bootmenu.render_boot_script(mac="", uuid="UUID-0001")
    assert "wimboot" in script


def test_unknown_machine_boots_local():
    setup_db()
    script = bootmenu.render_boot_script(mac="11:22:33:44:55:66")
    assert "sanboot" in script
    assert "wimboot" not in script


def test_paused_job_never_triggers_deploy():
    """暂停/未开始批次中的设备必须引导本地硬盘（防误装机）。"""
    setup_db()
    script = bootmenu.render_boot_script(mac="AA:BB:CC:DD:EE:02")
    assert "sanboot" in script
    assert "wimboot" not in script


def test_static_bootstrap_contains_chain():
    script = bootmenu.static_bootstrap().decode()
    assert "chain http://" in script
    assert "${net0/mac}" in script
    assert "sanboot" in script
