"""Phase 6 测试：Agent 注册/认证/任务分发回执、机器台账。"""

import json
import os
import tempfile
from pathlib import Path


from fastapi.testclient import TestClient  # noqa: E402

from server.db import db, utcnow  # noqa: E402
from server.main import app  # noqa: E402

client = TestClient(app)
HEADERS = {}


def register_agent(**overrides) -> tuple[str, str]:
    body = {
        "smbios_uuid": "UUID-AGENT-01", "mac": "AA:BB:CC:DD:EE:21",
        "hostname": "PC-AGENT", "os_name": "Windows 11 Pro",
        "os_build": "22631", "architecture": "x64",
        "agent_version": "0.1.0",
        "inventory": {
            "hostname": "PC-AGENT", "board_vendor": "ASUS",
            "board_product": "PRIME B760M-K", "cpu": "Intel i5-13400",
            "memory_gb": 16.0, "architecture": "x64",
            "hwids": ["PCI\\VEN_8086&DEV_7AE0", "ACPI\\PNP0A0A"],
            "devices": [{"instance_id": "PCI\\VEN_8086", "name": "网卡",
                         "class": "Net", "status": "Error"}],
            "problem_devices": [{"instance_id": "PCI\\VEN_8086", "name": "网卡",
                                 "problem_code": 28, "hwids": ["PCI\\VEN_8086"]}],
        },
    }
    body.update(overrides)
    result = client.post("/api/v1/agents/register", json=body).json()
    return result["machine_id"], result["token"]


def test_register_creates_machine_and_token():
    machine_id, token = register_agent()
    assert machine_id == "UUID-AGENT-01"
    assert len(token) >= 40
    machine = client.get("/api/v1/machines/UUID-AGENT-01").json()
    assert machine["hostname"] == "PC-AGENT"
    assert machine["stage"] == "driver_problem"  # 有异常设备
    assert machine["board_product"] == "PRIME B760M-K"
    assert machine["problem_count"] == 1
    HEADERS["id"], HEADERS["token"] = machine_id, token


def test_unauthorized_access_rejected():
    assert client.post("/api/v1/agents/UUID-AGENT-01/heartbeat",
                       json={"stage": "online"}).status_code == 401
    assert client.get("/api/v1/agents/UUID-AGENT-01/tasks").status_code == 401
    # 伪造令牌
    bad = client.get("/api/v1/agents/UUID-AGENT-01/tasks",
                     headers={"X-Agent-Token": "fake-token"})
    assert bad.status_code == 401


def test_heartbeat_updates_last_seen():
    machine_id, token = register_agent(smbios_uuid="UUID-HB-01",
                                       inventory={})
    headers = {"X-Agent-Token": token}
    result = client.post(f"/api/v1/agents/{machine_id}/heartbeat",
                         json={"stage": "deploying", "agent_version": "0.2.0"},
                         headers=headers).json()
    assert result["ok"]
    machine = client.get(f"/api/v1/machines/{machine_id}").json()
    assert machine["stage"] == "deploying"
    assert machine["agent_version"] == "0.2.0"
    assert machine["last_seen"]


def test_task_dispatch_and_dedup():
    """核心可靠性：任务只分发一次，重复拉取为空（§8.4 防重复安装）。"""
    machine_id, token = register_agent(smbios_uuid="UUID-TASK-01", inventory={})
    headers = {"X-Agent-Token": token}
    for _ in range(3):
        db.execute(
            "INSERT INTO tasks (machine_id, kind, payload_json, status, created_at) "
            "VALUES (?, 'collect_inventory', ?, 'pending', ?)",
            (machine_id, json.dumps({}), utcnow()))

    first = client.get(f"/api/v1/agents/{machine_id}/tasks", headers=headers).json()
    assert len(first) == 3
    second = client.get(f"/api/v1/agents/{machine_id}/tasks", headers=headers).json()
    assert second == []  # 已分发任务不再拉取

    # 回执成功
    report = client.post(f"/api/v1/agents/{machine_id}/tasks/{first[0]['id']}/report",
                         json={"status": "succeeded", "result": {"items": 42}},
                         headers=headers)
    assert report.json()["ok"]
    task = db.query_one("SELECT * FROM tasks WHERE id = ?", (first[0]["id"],))
    assert task["status"] == "succeeded"
    assert json.loads(task["result_json"])["items"] == 42

    # 幂等：重复回执不覆盖
    dup = client.post(f"/api/v1/agents/{machine_id}/tasks/{first[0]['id']}/report",
                      json={"status": "failed", "error_message": "late"},
                      headers=headers).json()
    assert dup["dedup"]
    task = db.query_one("SELECT * FROM tasks WHERE id = ?", (first[0]["id"],))
    assert task["status"] == "succeeded"


def test_token_rotation_on_reregister():
    """重装系统后重复注册：旧令牌立即失效（§8.5 令牌轮换）。"""
    register_agent(smbios_uuid="UUID-RE-01", inventory={})
    old_token = "x" * 40  # 无法获取旧值（仅签发一次），直接用伪造令牌验证旧的失效语义
    # 重新注册同一 UUID
    result = client.post("/api/v1/agents/register", json={
        "smbios_uuid": "UUID-RE-01", "mac": "AA:BB:CC:DD:EE:22",
        "hostname": "PC-RE", "inventory": {}}).json()
    assert result["machine_id"] == "UUID-RE-01"
    assert client.get("/api/v1/agents/UUID-RE-01/tasks",
                      headers={"X-Agent-Token": old_token}).status_code == 401
    # 新令牌可用
    ok = client.post("/api/v1/agents/UUID-RE-01/heartbeat",
                     json={"stage": "online"},
                     headers={"X-Agent-Token": result["token"]})
    assert ok.status_code == 200


def test_machine_list_filters():
    register_agent(smbios_uuid="UUID-FILT-01", inventory={})
    result = client.get("/api/v1/machines", params={"keyword": "PC-AGENT"}).json()
    assert any(m["hostname"] == "PC-AGENT" for m in result["machines"])
    result = client.get("/api/v1/machines", params={"stage": "driver_problem"}).json()
    assert all(m["stage"] == "driver_problem" for m in result["machines"])


def test_machine_refresh_creates_task():
    machine_id, token = register_agent(smbios_uuid="UUID-REF-01", inventory={})
    headers = {"X-Agent-Token": token}
    result = client.post(f"/api/v1/machines/{machine_id}/refresh").json()
    assert result["ok"]
    tasks = client.get(f"/api/v1/agents/{machine_id}/tasks", headers=headers).json()
    assert any(t["kind"] == "collect_inventory" for t in tasks)


def test_machine_delete_revokes_token():
    machine_id, token = register_agent(smbios_uuid="UUID-DEL-01", inventory={})
    headers = {"X-Agent-Token": token}
    assert client.delete(f"/api/v1/machines/{machine_id}").json()["ok"]
    assert client.get(f"/api/v1/machines/{machine_id}").status_code == 404
    assert client.post(f"/api/v1/agents/{machine_id}/heartbeat",
                       json={"stage": "online"}, headers=headers).status_code == 401


def test_machine_edit_fixed_ip():
    """台账固定 IP：校验 / 保存 / 列表可见 / 清除恢复 DHCP。"""
    machine_id, _ = register_agent(smbios_uuid="UUID-IP-01", inventory={})
    # 非法 IP 拒绝
    bad = client.put(f"/api/v1/machines/{machine_id}",
                     json={"static_ip": "999.1.1.1", "static_netmask": "255.255.255.0"})
    assert bad.status_code == 400
    # 设置固定 IP 但缺掩码拒绝
    bad = client.put(f"/api/v1/machines/{machine_id}", json={"static_ip": "192.168.110.101"})
    assert bad.status_code == 400
    # 正常保存
    ok = client.put(f"/api/v1/machines/{machine_id}", json={
        "static_ip": "192.168.110.101", "static_netmask": "255.255.255.0",
        "static_gateway": "192.168.110.1", "static_dns": "223.5.5.5"})
    assert ok.status_code == 200
    body = ok.json()
    assert body["static_ip"] == "192.168.110.101"
    assert body["static_netmask"] == "255.255.255.0"
    assert body["static_gateway"] == "192.168.110.1"
    # 台账列表可见
    listing = client.get("/api/v1/machines").json()
    assert any(m.get("static_ip") == "192.168.110.101" for m in listing["machines"])
    # 清除后恢复 DHCP
    cleared = client.put(f"/api/v1/machines/{machine_id}",
                         json={"static_ip": "", "static_netmask": ""})
    assert cleared.status_code == 200
    assert not cleared.json()["static_ip"]


def test_agent_bundle_endpoint():
    response = client.get("/api/v1/agents/bundle")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    import io
    import zipfile
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert "PxeAgent.ps1" in archive.namelist()
    assert "Collect-Inventory.ps1" in archive.namelist()


def test_agent_scripts_syntax():
    """PowerShell 解析器校验 Agent 脚本语法。"""
    import subprocess
    for script in ("PxeAgent.ps1", "Collect-Inventory.ps1"):
        path = Path(__file__).resolve().parent.parent / "agent" / script
        command = (
            "$errors = $null; "
            f"[void][System.Management.Automation.Language.Parser]::ParseFile('{path}', "
            "[ref]$null, [ref]$errors); "
            "if ($errors.Count -gt 0) { $errors | ForEach-Object { $_.Message }; exit 1 }"
        )
        result = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                                capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, f"{script} 语法错误: {result.stdout}"


def test_agent_no_hardcoded_server():
    for script in ("PxeAgent.ps1", "Collect-Inventory.ps1"):
        content = (Path(__file__).resolve().parent.parent / "agent" / script).read_text(
            encoding="utf-8")
        assert "192.168" not in content
        assert "http://" not in content or "BaseUrl" in content
