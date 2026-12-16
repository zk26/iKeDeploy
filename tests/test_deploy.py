"""Phase 5 部署测试：磁盘安全策略、unattend 生成、分区脚本、部署 API。"""

import os
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path


from fastapi.testclient import TestClient  # noqa: E402

from server.db import Database, utcnow  # noqa: E402
from server.deploy import disk_policy, unattend as unattend_mod  # noqa: E402
from server.main import app  # noqa: E402
from server.pxe import bootmenu  # noqa: E402

client = TestClient(app)
PROJECT_ROOT = Path(__file__).resolve().parent.parent


# ---------- 磁盘安全策略 ----------

def good_disk(**overrides):
    disk = {"index": 0, "model": "Samsung SSD", "serial": "S6PXNS0R",
            "size_bytes": 512 * 1024 ** 3, "bus_type": "NVME"}
    disk.update(overrides)
    return disk


def test_usb_always_rejected():
    decision = disk_policy.evaluate_disk(good_disk(bus_type="USB"),
                                         destructive_authorized=True)
    assert not decision.ok
    assert "USB" in decision.reason


def test_unauthorized_wipe_rejected():
    """未开启破坏性授权时必须拒绝（默认禁止擦除）。"""
    decision = disk_policy.evaluate_disk(good_disk(), destructive_authorized=False)
    assert not decision.ok
    assert "授权" in decision.reason


def test_fingerprint_mismatch_rejected():
    decision = disk_policy.evaluate_disk(
        good_disk(serial="DIFFERENT-SN"),
        authorized_disks=[{"serial": "S6PXNS0R"}],
        destructive_authorized=True)
    assert not decision.ok
    assert "指纹" in decision.reason


def test_fingerprint_match_allowed():
    decision = disk_policy.evaluate_disk(
        good_disk(), authorized_disks=[{"serial": "s6pxns0r"}],
        destructive_authorized=True)
    assert decision.ok


def test_empty_serial_rejected():
    decision = disk_policy.evaluate_disk(good_disk(serial="  "),
                                         destructive_authorized=True)
    assert not decision.ok


def test_small_disk_without_fingerprint_rejected():
    decision = disk_policy.evaluate_disk(good_disk(size_bytes=16 * 1024 ** 3),
                                         destructive_authorized=True)
    assert not decision.ok


def test_hostname_sanitization():
    assert disk_policy.sanitize_hostname("机房-01号机") == "IK-DEPLOY"
    assert disk_policy.sanitize_hostname("My Computer #1!") == "MyComputer1"
    assert len(disk_policy.sanitize_hostname("A" * 30)) <= 15
    assert disk_policy.sanitize_hostname("", "AA-BB-CC-DD-EE-01") == "IK-DDEE01"


def test_diskpart_scripts_distinct():
    gpt = disk_policy.diskpart_gpt()
    mbr = disk_policy.diskpart_mbr()
    assert "convert gpt" in gpt and "convert gpt" not in mbr
    assert "active" in mbr and "active" not in gpt
    # 缓存卷独立于系统卷（规格书 §7.2）
    for script in (gpt, mbr):
        assert "DeployCache" in script
        assert "assign letter=T" in script
    assert disk_policy.diskpart_script("UEFI", 2).endswith("assign letter=T\n")
    assert "select disk 2" in disk_policy.diskpart_script("bios", 2)


# ---------- unattend 生成 ----------

def make_unattend() -> str:
    return unattend_mod.generate_unattend(
        hostname="机房 PC 01", mac="AA:BB:CC:DD:EE:01",
        image_index=6, admin_password="TmP1234567890ab",
        firmware="uefi")


def test_unattend_valid_xml():
    xml = make_unattend()
    unattend_mod.validate_unattend(xml)
    root = ET.fromstring(xml)
    assert root.tag == "{urn:schemas-microsoft-com:unattend}unattend"


def test_unattend_no_wipe_disk():
    """规格书红线：不得默认 WillWipeDisk=true。"""
    assert "WillWipeDisk>false" in make_unattend()
    assert "WillWipeDisk>true" not in make_unattend()


def test_unattend_computer_name_sanitized():
    xml = make_unattend()
    assert "<ComputerName>" in xml
    # 中文机房名必须被清洗为合法计算机名
    assert "机房" not in xml.split("<ComputerName>")[1].split("</ComputerName>")[0]


def test_unattend_no_hardcoded_password():
    xml1 = unattend_mod.generate_unattend("PC-1", "AA:BB:CC:DD:EE:01", 1,
                                          unattend_mod.generate_password())
    xml2 = unattend_mod.generate_unattend("PC-2", "AA:BB:CC:DD:EE:02", 1,
                                          unattend_mod.generate_password())
    import re
    pw1 = re.search(r"<Value>([A-Za-z0-9]{16})</Value>", xml1).group(1)
    pw2 = re.search(r"<Value>([A-Za-z0-9]{16})</Value>", xml2).group(1)
    assert pw1 != pw2  # 每台机器独立临时凭据


def test_unattend_short_password_rejected():
    import pytest
    with pytest.raises(ValueError):
        unattend_mod.generate_unattend("PC", "AA:BB:CC:DD:EE:01", 1, "short")


def test_unattend_agent_hook():
    xml = make_unattend()
    assert "Install-Agent.ps1" in xml


def test_unattend_static_ip_injected():
    """台账固定 IP 配置必须写入 unattend 首登命令。"""
    config = {"ip": "192.168.110.101", "netmask": "255.255.255.0",
              "gateway": "192.168.110.1", "dns": "223.5.5.5"}
    xml = unattend_mod.generate_unattend(
        hostname="PC-IP", mac="AA:BB:CC:DD:EE:09", image_index=1,
        admin_password="TmP1234567890ab", static_ip_config=config)
    unattend_mod.validate_unattend(xml)
    assert "New-NetIPAddress" in xml
    assert "192.168.110.101" in xml
    assert "PrefixLength 24" in xml  # 掩码 → CIDR
    assert "192.168.110.1" in xml    # 网关
    assert "Set-DnsClientServerAddress" in xml
    assert "223.5.5.5" in xml


def test_unattend_no_static_ip_by_default():
    """未配置固定 IP 时不注入任何静态地址命令（保持 DHCP）。"""
    assert "New-NetIPAddress" not in make_unattend()


def test_static_ip_command_bad_mask_rejected():
    import pytest
    with pytest.raises(ValueError):
        unattend_mod.build_static_ip_command("192.168.110.101", "bad-mask", "", "")


# ---------- 部署 API ----------

def seed_deploy_fixtures():
    database = Database(Path(os.environ["IKEDEPLOY_DATA_DIR"]) / "pxe.db")
    database.init_schema()
    bootmenu.db = database
    database.execute(
        "INSERT OR REPLACE INTO machines (id, mac, hostname, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("m-d1", "AA:BB:CC:DD:EE:11", "PC-11", utcnow(), utcnow()))
    database.execute(
        "INSERT OR REPLACE INTO images (id, name, image_index, image_name, "
        "install_path, sha256, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("img-ok", "win11", 6, "Windows 11 Pro", "payload/images/img-ok/install.wim",
         "a" * 64, "ready", utcnow()))
    database.execute(
        "INSERT OR REPLACE INTO jobs (id, name, image_id, status, "
        "destructive_authorized, apply_mode, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("job-d1", "部署批次", "img-ok", "running", 1, "dism", utcnow()))
    database.execute(
        "INSERT OR REPLACE INTO job_machines (job_id, machine_id, status, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        ("job-d1", "m-d1", "pending", utcnow(), utcnow()))
    return database


def test_deploy_task_requires_running_job():
    seed_deploy_fixtures()
    result = client.get("/api/v1/deploy/task?mac=11:22:33:44:55:66").json()
    assert not result["authorized"]


def test_deploy_task_full_payload():
    seed_deploy_fixtures()
    result = client.get("/api/v1/deploy/task?mac=AA-BB-CC-DD-EE-11").json()
    assert result["authorized"]
    assert result["job"]["destructive_authorized"] is True
    assert result["image"]["index"] == 6
    assert result["image"]["sha256"] == "a" * 64
    assert result["machine"]["hostname"] == "PC-11"
    assert len(result["admin_password"]) == 16
    # 再次获取任务必须复用同一临时凭据（保证 unattend 一致）
    again = client.get("/api/v1/deploy/task?mac=AA-BB-CC-DD-EE-11").json()
    assert again["admin_password"] == result["admin_password"]


def test_disk_check_rejects_usb():
    seed_deploy_fixtures()
    result = client.post("/api/v1/deploy/check-disk", json={
        "mac": "AA-BB-CC-DD-EE-11", "index": 0, "model": "USB Drive",
        "serial": "USB123", "size_bytes": 512 * 1024 ** 3, "bus_type": "USB",
    }).json()
    assert not result["ok"]
    assert "USB" in result["reason"]


def test_disk_check_requires_authorization():
    database = Database(Path(os.environ["IKEDEPLOY_DATA_DIR"]) / "pxe.db")
    database.execute("UPDATE jobs SET destructive_authorized = 0 WHERE id = 'job-d1'")
    seed = client.post("/api/v1/deploy/check-disk", json={
        "mac": "AA-BB-CC-DD-EE-11", "index": 0, "model": "Samsung SSD",
        "serial": "SN001", "size_bytes": 512 * 1024 ** 3, "bus_type": "NVME",
    }).json()
    assert not seed["ok"]
    database.execute("UPDATE jobs SET destructive_authorized = 1 WHERE id = 'job-d1'")
    ok = client.post("/api/v1/deploy/check-disk", json={
        "mac": "AA-BB-CC-DD-EE-11", "index": 0, "model": "Samsung SSD",
        "serial": "SN001", "size_bytes": 512 * 1024 ** 3, "bus_type": "NVME",
    }).json()
    assert ok["ok"]


def test_diskpart_endpoint():
    response = client.get("/api/v1/deploy/diskpart?firmware=uefi&disk=1")
    assert response.status_code == 200
    assert "convert gpt" in response.text
    assert "select disk 1" in response.text


def test_unattend_endpoint():
    seed_deploy_fixtures()
    response = client.get("/api/v1/deploy/unattend?mac=AA-BB-CC-DD-EE-11")
    assert response.status_code == 200
    assert "WillWipeDisk>false" in response.text


def test_unattend_endpoint_requires_batch():
    client2 = TestClient(app)
    response = client2.get("/api/v1/deploy/unattend?mac=FF:EE:DD:CC:BB:AA")
    assert response.status_code == 403


def test_firstboot_endpoints():
    sc = client.get("/api/v1/deploy/firstboot/setupcomplete")
    assert sc.status_code == 200
    assert "Install-Agent.ps1" in sc.text
    ia = client.get("/api/v1/deploy/firstboot/install-agent")
    assert ia.status_code == 200
    assert "ikedeploy-agent.json" in ia.text


def test_deploy_ps1_safety_gates():
    """部署脚本必须包含全部安全闸门。"""
    content = (PROJECT_ROOT / "winpe" / "deploy.ps1").read_text(encoding="utf-8")
    assert "check-disk" in content       # 磁盘授权校验
    assert "SHA256" in content           # 镜像完整性
    assert "安全退出" in content         # 失败不擦盘
    assert "DRY-RUN" in content          # DRY-RUN 保护
    assert "192.168" not in content      # 无硬编码 IP
