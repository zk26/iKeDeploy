"""设备管理测试：设备登记核心、快速装机、任务进行中检测。

设备发现入口 = PXE 应答自动登记（proxydhcp → device_registry.ensure_machine），
主动网段扫描已按用户要求移除。
"""

import os
import tempfile

os.environ.setdefault("IKEDEPLOY_DATA_DIR", tempfile.mkdtemp())

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server.db import db, utcnow  # noqa: E402
from server.deploy.device_registry import ensure_machine  # noqa: E402
from server.main import app  # noqa: E402

client = TestClient(app)

_MAC_COUNTER = [0]


def _unique_mac() -> str:
    _MAC_COUNTER[0] += 1
    return f"EE:DD:CC:BB:AA:{_MAC_COUNTER[0]:02X}"


def seed_image(image_id: str) -> None:
    db.execute(
        "INSERT OR REPLACE INTO images (id, name, image_index, image_name, "
        "install_path, sha256, status, created_at) VALUES "
        "(?, 'win11', 6, 'Win11', 'x.wim', ?, 'ready', ?)",
        (image_id, "d" * 64, utcnow()))


# ---------- 设备登记核心（PXE 应答自动登记共用） ----------

def test_ensure_machine_default_hostname():
    mac = _unique_mac()
    result = ensure_machine(mac)
    assert result["created"] is True
    assert result["machine"]["mac"] == mac
    # 默认主机名 = PC- + MAC 后 4 位
    assert result["machine"]["hostname"] == "PC-" + mac.replace(":", "")[-4:].upper()

    # 重复登记幂等：不新建，返回已有记录
    result2 = ensure_machine(mac)
    assert result2["created"] is False
    assert result2["machine"]["id"] == result["machine"]["id"]
    assert result2["machine"]["hostname"] == "PC-" + mac.replace(":", "")[-4:].upper()


def test_ensure_machine_accepts_hyphen_mac():
    """连字符格式 MAC（Windows 常见）自动归一化为冒号格式。"""
    plain = _unique_mac()
    hyphen = plain.replace(":", "-")
    result = ensure_machine(hyphen)
    assert result["machine"]["mac"] == plain


def test_ensure_machine_invalid_mac():
    with pytest.raises(ValueError, match="MAC 地址无效"):
        ensure_machine("zz:11:22:33:44:55")


# ---------- 快速装机 ----------

def test_quick_deploy_happy_path():
    reg = ensure_machine(_unique_mac())
    machine_id = reg["machine"]["id"]
    mac = reg["machine"]["mac"]
    seed_image("dev-img1")

    r = client.post("/api/v1/deploy/quick", json={
        "machine_ids": [machine_id], "image_id": "dev-img1",
        "unattended": False, "hostname_prefix": "LAB",
        "admin_password": "Secret#2026",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["machines"] == 1

    job = client.get(f"/api/v1/jobs/{body['job_id']}").json()
    assert job["status"] == "running"
    assert job["destructive_authorized"] == 1
    assert job["unattended"] == 0
    assert job["custom_password"] == "Secret#2026"
    # 主机名前缀已生效
    assert job["machines"][0]["hostname"].startswith("LAB-")

    # 部署任务携带无人值守开关与自定义密码
    task = client.get("/api/v1/deploy/task", params={"mac": mac}).json()
    assert task["authorized"] is True
    assert task["unattended"] is False
    assert task["admin_password"] == "Secret#2026"


def test_quick_deploy_unattended_default_true():
    reg = ensure_machine(_unique_mac())
    seed_image("dev-img2")
    r = client.post("/api/v1/deploy/quick", json={
        "machine_ids": [reg["machine"]["id"]], "image_id": "dev-img2",
    })
    assert r.status_code == 200
    job = client.get(f"/api/v1/jobs/{r.json()['job_id']}").json()
    assert job["unattended"] == 1
    task = client.get("/api/v1/deploy/task",
                      params={"mac": reg["machine"]["mac"]}).json()
    assert task["unattended"] is True


def test_quick_deploy_missing_machine():
    seed_image("dev-img3")
    r = client.post("/api/v1/deploy/quick", json={
        "machine_ids": ["no-such-device"], "image_id": "dev-img3"})
    assert r.status_code == 400
    assert "设备不存在" in r.json()["detail"]


# ---------- 关闭确认：任务进行中检测 ----------

def test_deploy_active_endpoint():
    """有进行中批次时 active=true；软件关闭确认依赖该判定。"""
    body = client.get("/api/v1/deploy/active").json()
    assert set(body) >= {"active", "running_jobs", "winpe_building"}

    reg = ensure_machine(_unique_mac())
    seed_image("dev-img5")
    r = client.post("/api/v1/deploy/quick", json={
        "machine_ids": [reg["machine"]["id"]], "image_id": "dev-img5"})
    assert r.status_code == 200

    body = client.get("/api/v1/deploy/active").json()
    assert body["active"] is True
    assert body["running_jobs"] >= 1
    assert "装机批次进行中" in body["detail"]
