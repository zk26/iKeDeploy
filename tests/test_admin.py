"""Phase 10 测试：概览统计、任务中心、审计日志、设置接口。"""

import json
import os
import tempfile
from pathlib import Path

os.environ.setdefault("IKEDEPLOY_DATA_DIR", tempfile.mkdtemp())

from fastapi.testclient import TestClient  # noqa: E402

from server.db import db, now_ts  # noqa: E402
from server.main import app  # noqa: E402

client = TestClient(app)


def seed_machine(machine_id: str, stage: str = "online") -> None:
    import uuid
    db.execute(
        "INSERT OR REPLACE INTO machines (id, smbios_uuid, mac, hostname, hwids_json,"
        " stage, created_at, updated_at) VALUES (?, ?, ?, ?, '[]', ?, ?, ?)",
        (machine_id, machine_id,
         f"AA:BB:CC:DD:EA:{uuid.uuid4().hex[:2].upper()}",
         "PC-" + machine_id[-4:], stage, now_ts(), now_ts()))


def test_overview_stats_real_data():
    seed_machine("ov-1", "online")
    seed_machine("ov-2", "driver_problem")
    seed_machine("ov-3", "finished")
    overview = client.get("/api/v1/overview").json()
    assert overview["machines"]["total"] >= 3
    assert overview["machines"]["problem"] >= 1
    assert overview["version"]
    assert "pxe" in overview
    assert overview["deploy_progress"]["total"] >= 0


def test_tasks_list_and_filters():
    seed_machine("tk-1")
    db.execute(
        "INSERT INTO tasks (machine_id, kind, payload_json, status, created_at) "
        "VALUES ('tk-1', 'collect_inventory', ?, 'succeeded', ?)",
        (json.dumps({}), now_ts()))
    db.execute(
        "INSERT INTO tasks (machine_id, kind, status, error_message, created_at) "
        "VALUES ('tk-1', 'install_drivers', 'failed', '驱动包下载失败', ?)", (now_ts(),))

    all_tasks = client.get("/api/v1/tasks").json()["tasks"]
    assert len(all_tasks) >= 2
    failed = client.get("/api/v1/tasks", params={"status": "failed"}).json()["tasks"]
    assert all(t["status"] == "failed" for t in failed)
    assert any(t["error_message"] == "驱动包下载失败" for t in failed)
    by_kind = client.get("/api/v1/tasks", params={"kind": "collect_inventory"}).json()["tasks"]
    assert all(t["kind"] == "collect_inventory" for t in by_kind)
    # hostname 关联与 result JSON 解析
    assert any(t.get("hostname") for t in all_tasks)


def test_task_retry():
    seed_machine("tk-2")
    task_id = db.insert(
        "INSERT INTO tasks (machine_id, kind, status, error_message, created_at) "
        "VALUES ('tk-2', 'install_drivers', 'failed', 'x', ?)", (now_ts(),))
    result = client.post(f"/api/v1/tasks/{task_id}/retry").json()
    assert result["ok"]
    task = db.query_one("SELECT * FROM tasks WHERE id = ?", (task_id,))
    assert task["status"] == "pending"
    assert task["error_message"] is None
    # dispatched 不可重试
    dispatched_id = db.insert(
        "INSERT INTO tasks (machine_id, kind, status, created_at) "
        "VALUES ('tk-2', 'install_drivers', 'dispatched', ?)", (now_ts(),))
    assert client.post(f"/api/v1/tasks/{dispatched_id}/retry").status_code == 400
    assert client.post("/api/v1/tasks/999999/retry").status_code == 404


def test_audit_query():
    db.audit("admin", "test_action_xyz", target="obj-1", detail={"k": "v"})
    logs = client.get("/api/v1/audit", params={"action": "test_action_xyz"}).json()["logs"]
    assert logs and logs[0]["detail"] == {"k": "v"}
    by_category = client.get("/api/v1/audit", params={"category": "admin"}).json()["logs"]
    assert all(e["category"] == "admin" for e in by_category)


def test_settings_endpoints():
    settings = client.get("/api/v1/settings").json()
    assert settings["version"]
    assert settings["dry_run"] is False  # 快速装机流程默认正式应答
    assert Path(settings["data_dir"]).exists()
    assert isinstance(settings["payload"], list)

    # DRY-RUN 切换（运行时开关，测试后恢复默认）
    off = client.post("/api/v1/settings/dry-run", json={"dry_run": False}).json()
    assert off["dry_run"] is False
    assert client.get("/api/v1/settings").json()["dry_run"] is False
    on = client.post("/api/v1/settings/dry-run", json={"dry_run": True}).json()
    assert on["dry_run"] is True
    # 审计记录了切换
    logs = client.get("/api/v1/audit", params={"action": "dry_run_toggle"}).json()["logs"]
    assert len(logs) >= 2


def test_settings_dirs_override():
    """目录覆盖：写入 data-config.json、校验目录存在性、空串恢复默认。"""
    data_dir = Path(os.environ["IKEDEPLOY_DATA_DIR"])

    # 不存在的目录被拒绝
    bad = client.post("/api/v1/settings/dirs",
                      json={"payload_dir": str(data_dir / "no-such-dir")})
    assert bad.status_code == 400

    # 有效目录写入成功并持久化
    target = tempfile.mkdtemp(prefix="ikedeploy-payload-")
    ok = client.post("/api/v1/settings/dirs", json={"payload_dir": target}).json()
    assert ok["ok"]
    saved = json.loads((data_dir / "data-config.json").read_text(encoding="utf-8"))
    assert saved["payload_dir"] == str(Path(target).resolve())
    settings = client.get("/api/v1/settings").json()
    assert settings["payload_dir_configured"] == saved["payload_dir"]

    # 空串恢复默认并写审计
    reset = client.post("/api/v1/settings/dirs", json={"payload_dir": ""}).json()
    assert reset["ok"]
    saved = json.loads((data_dir / "data-config.json").read_text(encoding="utf-8"))
    assert "payload_dir" not in saved
    logs = client.get("/api/v1/audit", params={"action": "dirs_update"}).json()["logs"]
    assert logs


def test_dedicated_pages_phase10():
    for module, marker in (
            ("/tasks", "任务列表"), ("/logs", "审计日志"), ("/settings", "DRY-RUN")):
        response = client.get(module)
        assert response.status_code == 200, module
        assert marker in response.text


def test_overview_page_renders():
    response = client.get("/")
    assert response.status_code == 200
    assert "iKeDeploy" in response.text


def test_build_script_collects_server_package():
    """打包脚本必须收集整个 server 包（防止隐式导入丢失）。"""
    script = (Path(__file__).resolve().parent.parent / "scripts" / "build_server.ps1"
              ).read_text(encoding="utf-8")
    assert "--collect-submodules server" in script
    assert "server/templates" in script and "server/static" in script
    assert "--hidden-import uvicorn" in script
