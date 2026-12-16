"""设备管理测试：网段扫描校验、PXE 发现、设备登记、快速装机。"""

import os
import tempfile

os.environ.setdefault("IKEDEPLOY_DATA_DIR", tempfile.mkdtemp())

from fastapi.testclient import TestClient  # noqa: E402

from server.db import db, utcnow  # noqa: E402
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


# ---------- 网段扫描 ----------

def test_scan_invalid_subnet():
    r = client.post("/api/v1/scan", json={"subnet": "not-a-subnet"})
    assert r.status_code == 400
    assert "无效的网段" in r.json()["detail"]


def test_scan_oversized_subnet():
    """超过单次扫描上限的网段必须被拒绝（在探测开始前）。"""
    r = client.post("/api/v1/scan", json={"subnet": "10.0.0.0/8"})
    assert r.status_code == 400
    assert "网段过大" in r.json()["detail"]


# ---------- PXE 被动发现 ----------

def test_pxe_discovered_endpoint():
    r = client.get("/api/v1/discover/pxe")
    assert r.status_code == 200
    assert "devices" in r.json()


# ---------- 设备登记 ----------

def test_register_machine_default_hostname():
    mac = _unique_mac()
    r = client.post("/api/v1/machines/register", json={"mac": mac})
    assert r.status_code == 200
    body = r.json()
    assert body["created"] is True
    assert body["machine"]["mac"] == mac
    # 默认主机名 = PC- + MAC 后 4 位
    assert body["machine"]["hostname"] == "PC-" + mac.replace(":", "")[-4:].upper()

    # 重复登记幂等：不新建，返回已有记录
    r2 = client.post("/api/v1/machines/register",
                     json={"mac": mac, "hostname": "自定义名"})
    assert r2.status_code == 200
    assert r2.json()["created"] is False
    assert r2.json()["machine"]["hostname"] == "PC-" + mac.replace(":", "")[-4:].upper()


def test_register_machine_invalid_mac():
    r = client.post("/api/v1/machines/register", json={"mac": "zz:11:22:33:44:55"})
    assert r.status_code == 400
    assert "MAC 地址无效" in r.json()["detail"]


# ---------- 快速装机 ----------

def test_quick_deploy_happy_path():
    reg = client.post("/api/v1/machines/register",
                      json={"mac": _unique_mac()}).json()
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
    reg = client.post("/api/v1/machines/register",
                      json={"mac": _unique_mac()}).json()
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

    reg = client.post("/api/v1/machines/register",
                      json={"mac": _unique_mac()}).json()
    seed_image("dev-img5")
    r = client.post("/api/v1/deploy/quick", json={
        "machine_ids": [reg["machine"]["id"]], "image_id": "dev-img5"})
    assert r.status_code == 200

    body = client.get("/api/v1/deploy/active").json()
    assert body["active"] is True
    assert body["running_jobs"] >= 1
    assert "装机批次进行中" in body["detail"]
