"""Phase 9 测试：驱动修复编排、任务 payload 安全、回执阶段同步。"""

import json
import os
import subprocess
import tempfile
import uuid
from pathlib import Path

os.environ.setdefault("IKEDEPLOY_DATA_DIR", tempfile.mkdtemp())

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server.db import db, now_ts  # noqa: E402
from server.deploy import driver_manager, driver_repair  # noqa: E402
from server.main import app  # noqa: E402

client = TestClient(app)


def make_pack(hwid: str, name: str = "P9 驱动") -> str:
    root = Path(tempfile.mkdtemp()) / "Pack"
    root.mkdir()
    (root / "drv.inf").write_text(
        "[Version]\nSignature=\"$Windows NT$\"\n[Manufacturer]\n%M%=M_Sec, NTamd64\n"
        f"[M_Sec]\n%Dev% = Inst, {hwid}\n", encoding="utf-8")
    return driver_manager.start_import(str(root), name)["id"]


def seed_machine(machine_id: str, hwids: list[str], problems: list[dict],
                 vendor="ASUS", product="P9-BOARD", stage="driver_problem",
                 mac_suffix: str | None = None) -> None:
    mac_suffix = mac_suffix or uuid.uuid4().hex[:2].upper()
    db.execute(
        "INSERT OR REPLACE INTO machines (id, smbios_uuid, mac, hostname, "
        "board_vendor, board_product, hwids_json, problem_devices_json, stage, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (machine_id, machine_id, f"AA:BB:CC:DD:EF:{mac_suffix}",
         "PC-" + machine_id[-4:], vendor, product,
         json.dumps(hwids), json.dumps(problems, ensure_ascii=False),
         stage, now_ts(), now_ts()))


def problem(hwid: str, code: int = 28) -> dict:
    return {"instance_id": "PCI\\VEN_TEST", "name": "未知设备",
            "problem_code": code, "hwids": [hwid]}


def test_plan_coverage():
    pack_id = make_pack("PCI\\VEN_A001&DEV_0001")
    seed_machine("plan-1", ["PCI\\VEN_A001&DEV_0001", "ACPI\\PNP0A03"],
                 [problem("PCI\\VEN_A001&DEV_0001"), problem("PCI\\VEN_B002&DEV_0002")],
                 vendor="Vendor-A", product="Board-A")
    driver_manager.set_board_mapping("Vendor-A", "Board-A", pack_id)

    machine = driver_repair.get_machine("plan-1")
    plan = driver_repair.build_repair_plan(machine)
    assert plan["problem_count"] == 2
    assert plan["can_repair"]
    assert pack_id in [p["pack_id"] for p in plan["packs"]]
    # 一个 hwid 被覆盖，另一个未覆盖
    assert "PCI\\VEN_A001&DEV_0001" in plan["covered_hwids"]
    assert "PCI\\VEN_B002&DEV_0002" in plan["uncovered_hwids"]


def test_queue_requires_problems_and_packs():
    seed_machine("plan-2", [], [], stage="online")
    with pytest.raises(ValueError, match="没有异常设备"):
        driver_repair.queue_repair("plan-2")

    seed_machine("plan-3", ["PCI\\VEN_C003&DEV_0003"],
                 [problem("PCI\\VEN_C003&DEV_0003")],
                 vendor="Vendor-None", product="Board-None")
    with pytest.raises(ValueError, match="没有匹配的驱动包"):
        driver_repair.queue_repair("plan-3")

    with pytest.raises(ValueError, match="设备不存在"):
        driver_repair.queue_repair("no-such-machine")


def test_queue_creates_safe_payload_and_dedups():
    hwid = "PCI\\VEN_D004&DEV_0004"
    pack_id = make_pack(hwid)
    seed_machine("q-1", [hwid], [problem(hwid)],
                 vendor="Vendor-Q", product="Board-Q")
    driver_manager.set_board_mapping("Vendor-Q", "Board-Q", pack_id)

    result = driver_repair.queue_repair("q-1")
    assert result["ok"] and not result.get("dedup")
    task = db.query_one("SELECT * FROM tasks WHERE id = ?", (result["task_id"],))
    assert task["kind"] == "install_drivers"
    assert task["status"] == "pending"
    payload = json.loads(task["payload_json"])
    assert len(payload["packs"]) == 1
    # 安全约束：payload 只允许服务端相对分发 URL，不得含外部地址
    for pack in payload["packs"]:
        assert pack["url"].startswith("/api/v1/drivers/")
        assert "http" not in pack["url"]
    machine = driver_repair.get_machine("q-1")
    assert machine["stage"] == "repair_pending"

    # 幂等：已有排队任务时复用
    again = driver_repair.queue_repair("q-1")
    assert again["dedup"]
    assert again["task_id"] == result["task_id"]


def test_candidates_and_batch():
    hwid_e = "PCI\\VEN_E005&DEV_0005"
    pack_id = make_pack(hwid_e)
    seed_machine("c-1", [hwid_e], [problem(hwid_e)],
                 vendor="Vendor-C", product="Board-C")
    driver_manager.set_board_mapping("Vendor-C", "Board-C", pack_id)
    seed_machine("c-2", ["PCI\\VEN_F006&DEV_0006"],
                 [problem("PCI\\VEN_F006&DEV_0006")],
                 vendor="Vendor-X", product="Board-X")  # 无驱动包
    seed_machine("c-3", [], [], stage="online")  # 无异常

    candidates = driver_repair.repair_candidates()
    ids = {c["machine_id"] for c in candidates}
    assert "c-1" in ids and "c-2" in ids
    assert "c-3" not in ids
    assert next(c for c in candidates if c["machine_id"] == "c-1")["can_repair"]
    assert not next(c for c in candidates if c["machine_id"] == "c-2")["can_repair"]

    result = driver_repair.batch_repair(["c-1", "c-2"])
    queued_ids = {q["machine_id"] for q in result["queued"]}
    assert "c-1" in queued_ids
    assert "c-2" not in queued_ids
    skipped_ids = {s["machine_id"] for s in result["skipped"]}
    assert "c-2" in skipped_ids

    # 不指定机器时只处理可修复设备
    auto = driver_repair.batch_repair()
    assert all(q["machine_id"] != "c-2" for q in auto["queued"])
    assert "c-2" not in {s["machine_id"] for s in auto["skipped"]}


def test_repair_result_updates_stage():
    driver_repair.apply_repair_result("stage-1", {"remaining_problem_devices": 0})
    machine = db.query_one("SELECT stage FROM machines WHERE id = 'stage-1'")
    assert machine is None or machine["stage"] == "online"  # 不存在时不报错

    seed_machine("stage-2", [], [problem("PCI\\VEN_9009")])
    driver_repair.apply_repair_result("stage-2", {"remaining_problem_devices": 2})
    assert driver_repair.get_machine("stage-2")["stage"] == "driver_problem"
    driver_repair.apply_repair_result("stage-2", {"remaining_problem_devices": 0})
    assert driver_repair.get_machine("stage-2")["stage"] == "online"


def test_agent_report_triggers_repair_stage():
    """Agent 回执 install_drivers 时服务端自动同步设备阶段。"""
    token = "T" * 20
    seed_machine("rep-9", [], [problem("PCI\\VEN_9919")], stage="repair_pending")
    import hashlib
    db.execute(
        "INSERT OR REPLACE INTO agent_tokens (machine_id, token_hash, created_at, "
        "last_used, revoked) VALUES (?, ?, ?, ?, 0)",
        ("rep-9", hashlib.sha256(token.encode()).hexdigest(), now_ts(), now_ts()))
    task_id = db.insert(
        "INSERT INTO tasks (machine_id, kind, status, created_at) "
        "VALUES ('rep-9', 'install_drivers', 'dispatched', ?)", (now_ts(),))

    response = client.post(
        f"/api/v1/agents/rep-9/tasks/{task_id}/report",
        json={"status": "succeeded",
              "result": {"installed": [], "failed_packs": [],
                         "remaining_problem_devices": 0}},
        headers={"X-Agent-Token": token})
    assert response.status_code == 200
    assert driver_repair.get_machine("rep-9")["stage"] == "online"


def test_repair_api_endpoints():
    candidates = client.get("/api/v1/drivers/repair/candidates")
    assert candidates.status_code == 200
    assert "candidates" in candidates.json()

    hwid = "PCI\\VEN_7A07&DEV_0007"
    pack_id = make_pack(hwid)
    seed_machine("api-9", [hwid], [problem(hwid)],
                 vendor="Vendor-API", product="Board-API")
    driver_manager.set_board_mapping("Vendor-API", "Board-API", pack_id)

    plan = client.get("/api/v1/machines/api-9/drivers/plan").json()
    assert plan["can_repair"] and plan["problem_count"] == 1

    install = client.post("/api/v1/machines/api-9/drivers/install")
    assert install.status_code == 200
    assert install.json()["ok"]

    batch = client.post("/api/v1/drivers/repair/batch",
                        json={"machine_ids": []}).json()
    assert batch["ok"]
    assert client.get("/api/v1/machines/ghost-9/drivers/plan").status_code == 404


def test_agent_script_handles_install_drivers():
    content = (Path(__file__).resolve().parent.parent / "agent" / "PxeAgent.ps1"
               ).read_text(encoding="utf-8")
    assert "install_drivers" in content
    assert "pnputil.exe /add-driver" in content
    assert "scan-devices" in content
    assert "payload = $task.payload" in content  # 主循环必须透传 payload

    command = (
        "$errors = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile("
        f"'{(Path(__file__).resolve().parent.parent / 'agent' / 'PxeAgent.ps1')}', "
        "[ref]$null, [ref]$errors); "
        "if ($errors.Count -gt 0) { $errors | ForEach-Object { $_.Message }; exit 1 }")
    result = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout
