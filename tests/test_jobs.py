"""Phase 8 测试：批次状态机、驱动下发、部署回执流转。"""

import json
import os
import tempfile
from pathlib import Path

os.environ.setdefault("IKEDEPLOY_DATA_DIR", tempfile.mkdtemp())

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server.db import db, now_ts  # noqa: E402
from server.deploy import driver_manager, job_manager  # noqa: E402
from server.main import app  # noqa: E402

client = TestClient(app)


_MAC_COUNTER = [0]


def seed_machine(machine_id: str, vendor="ASUS", product="PRIME P8-01") -> None:
    """每次调用分配唯一 MAC（后缀两位十六进制，递增）。"""
    _MAC_COUNTER[0] += 1
    mac_suffix = f"{_MAC_COUNTER[0]:02X}"
    db.execute(
        "INSERT OR REPLACE INTO machines (id, smbios_uuid, mac, hostname, "
        "board_vendor, board_product, hwids_json, stage, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, '[]', 'online', ?, ?)",
        (machine_id, machine_id,
         f"AA:BB:CC:DD:EE:{mac_suffix}",
         "PC-" + machine_id[-2:], vendor, product, now_ts(), now_ts()))


def seed_image(image_id: str) -> None:
    db.execute(
        "INSERT OR REPLACE INTO images (id, name, image_index, image_name, "
        "install_path, sha256, status, created_at) VALUES "
        "(?, 'win11', 6, 'Win11', 'x.wim', ?, 'ready', ?)",
        (image_id, "c" * 64, now_ts()))


def make_driver_pack(hwid="PCI\\VEN_ABCD&DEV_1A2B") -> str:
    root = Path(tempfile.mkdtemp()) / "Pack"
    root.mkdir()
    (root / "test.inf").write_text(
        "[Version]\nSignature=\"$Windows NT$\"\n[Manufacturer]\n%M%=M_Sec, NTamd64\n"
        "[M_Sec]\n%Dev% = Inst, " + hwid + "\n", encoding="utf-8")
    return driver_manager.start_import(str(root), "P8 驱动")["id"]


# ---------- 批次状态机 ----------

def test_job_full_lifecycle():
    seed_machine("job-m1")
    seed_image("job-img1")
    job = job_manager.create_job("全周期批次", "job-img1", ["job-m1"])
    assert job["status"] == "draft"
    assert len(job["machines"]) == 1

    started = job_manager.start_job(job["id"], destructive_authorized=True)
    assert started["status"] == "running"
    assert started["destructive_authorized"] == 1
    assert started["machines"][0]["status"] == "pending"

    paused = job_manager.set_job_status(job["id"], "paused")
    assert paused["status"] == "paused"
    # manager 直调恢复：授权是显式参数（无参恢复按安全默认重置）
    resumed = job_manager.start_job(job["id"], True)
    assert resumed["status"] == "running"
    assert resumed["destructive_authorized"] == 1

    # API resume 接口：保留既有授权设置
    job_manager.set_job_status(job["id"], "paused")
    via_api = client.post(f"/api/v1/jobs/{job['id']}/resume").json()
    assert via_api["destructive_authorized"] == 1

    stopped = job_manager.set_job_status(job["id"], "stopped")
    assert stopped["status"] == "stopped"
    with pytest.raises(ValueError):
        job_manager.set_job_status(job["id"], "running")  # stopped 是终态


def test_job_invalid_transitions():
    seed_machine("job-m2")
    seed_image("job-img2")
    job = job_manager.create_job("非法流转", "job-img2", ["job-m2"])
    with pytest.raises(ValueError):
        job_manager.set_job_status(job["id"], "stopped")  # draft 不能直接停止
    with pytest.raises(ValueError):
        job_manager.create_job("缺镜像", "no-such-image", ["job-m2"])
    with pytest.raises(ValueError):
        job_manager.create_job("缺目标", "job-img2", [])
    with pytest.raises(ValueError):
        job_manager.create_job("幽灵目标", "job-img2", ["ghost-machine"])


def test_job_report_auto_finish():
    """全部机器回执后批次自动 finished。"""
    seed_machine("job-m3")
    seed_machine("job-m4")
    seed_image("job-img3")
    job = job_manager.create_job("自动完结", "job-img3", ["job-m3", "job-m4"])
    job_manager.start_job(job["id"], True)
    job_manager.report_machine(job["id"], "job-m3", "succeeded")
    detail = job_manager.get_job(job["id"])
    assert detail["status"] == "running"  # 还有一台未回执

    job_manager.report_machine(job["id"], "job-m4", "failed", "磁盘校验失败")
    detail = job_manager.get_job(job["id"])
    assert detail["status"] == "finished"
    machine = db.query_one("SELECT stage FROM machines WHERE id = 'job-m4'")
    assert machine["stage"] == "driver_problem"  # 失败机器标记待驱动排查


def test_running_job_cannot_delete():
    seed_machine("job-m5")
    seed_image("job-img5")
    job = job_manager.create_job("运行中删除", "job-img5", ["job-m5"])
    job_manager.start_job(job["id"], True)
    with pytest.raises(ValueError):
        job_manager.delete_job(job["id"])
    job_manager.set_job_status(job["id"], "stopped")
    job_manager.delete_job(job["id"])
    assert job_manager.get_job(job["id"]) is None


# ---------- 驱动下发与匹配 ----------

def test_task_payload_includes_matched_drivers():
    seed_machine("drv-t1", vendor="Intel", product="NUC-P8")
    seed_image("drv-img1")
    pack_id = make_driver_pack()
    driver_manager.set_board_mapping("Intel", "NUC-P8", pack_id)
    job = job_manager.create_job("驱动下发", "drv-img1", ["drv-t1"])
    job_manager.start_job(job["id"], True)

    mac = db.query_one("SELECT mac FROM machines WHERE id='drv-t1'")["mac"]
    task = client.get(f"/api/v1/deploy/task?mac={mac}").json()
    assert task["authorized"]
    assert len(task["driver_packs"]) == 1
    assert task["driver_packs"][0]["pack_id"] == pack_id
    assert task["driver_packs"][0]["url"].endswith("/bundle")


def test_driver_bundle_stream():
    pack_id = make_driver_pack()
    response = client.get(f"/api/v1/drivers/{pack_id}/bundle")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    import io
    import zipfile
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert "test.inf" in archive.namelist()


def test_deploy_report_updates_progress():
    seed_machine("rep-m1")
    seed_image("rep-img1")
    job = job_manager.create_job("回执流转", "rep-img1", ["rep-m1"])
    job_manager.start_job(job["id"], True)
    mac = db.query_one("SELECT mac FROM machines WHERE id='rep-m1'")["mac"]

    # 先触发 task_dispatch 审计（report 通过它定位机器）
    client.get(f"/api/v1/deploy/task?mac={mac}")
    result = client.post("/api/v1/deploy/report", json={
        "job_id": job["id"], "status": "succeeded"}).json()
    assert result["ok"]
    jm = db.query_one(
        "SELECT status FROM job_machines WHERE job_id = ? AND machine_id = 'rep-m1'",
        (job["id"],))
    assert jm["status"] == "finished"
    job_row = db.query_one("SELECT status FROM jobs WHERE id = ?", (job["id"],))
    assert job_row["status"] == "finished"  # 唯一目标完成 → 批次自动完结


# ---------- API 与页面 ----------

def test_jobs_api_and_page():
    seed_machine("api-m1")
    seed_image("api-img1")
    job = client.post("/api/v1/jobs", json={
        "name": "API 批次", "image_id": "api-img1",
        "target_machine_ids": ["api-m1"]}).json()
    assert job["status"] == "draft"

    started = client.post(f"/api/v1/jobs/{job['id']}/start",
                          json={"destructive_authorized": True}).json()
    assert started["status"] == "running"
    listed = client.get("/api/v1/jobs").json()["jobs"]
    assert any(j["id"] == job["id"] and j["total"] == 1 for j in listed)

    assert client.post(f"/api/v1/jobs/{job['id']}/stop").json()["status"] == "stopped"
    assert client.delete(f"/api/v1/jobs/{job['id']}").json()["ok"]
    # 批次页已并入设备管理（/devices），旧 /jobs 页面不再存在
    page = client.get("/jobs")
    assert page.status_code == 200
    assert "创建装机批次" not in page.text


def test_deploy_ps1_has_driver_injection():
    content = (Path(__file__).resolve().parent.parent / "winpe" / "deploy.ps1"
               ).read_text(encoding="utf-8")
    assert "driver_packs" in content
    assert "/Add-Driver" in content
    assert "/Image:W:" in content  # 注入目标系统而非运行中 PE
