"""Agent API（规格书 §12.3 / §8.5）。

认证模型：
- 注册：新机器首次注册成功后服务端签发一次性设备令牌（仅返回一次，服务端只存哈希）
- 后续所有调用携带 X-Agent-Token，服务端校验哈希与吊销状态
- 任务轮询原子分发（pending → dispatched），天然防止重复拉取重复安装
"""

import hashlib
import logging
import secrets
import zipfile
import io
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from server.config import VERSION
from server.db import db, now_ts

log = logging.getLogger("ikedeploy.api.agents")
router = APIRouter(prefix="/api/v1/agents")

AGENT_DIR = Path(__file__).resolve().parent.parent.parent / "agent"


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _auth_machine(machine_id: str, token: str) -> None:
    """设备令牌校验：哈希比对 + 吊销状态。"""
    row = db.query_one("SELECT token_hash, revoked FROM agent_tokens WHERE machine_id = ?",
                       (machine_id,))
    if not row or row["revoked"]:
        raise HTTPException(status_code=401, detail="设备令牌无效或已吊销")
    if not secrets.compare_digest(row["token_hash"], _hash_token(token)):
        raise HTTPException(status_code=401, detail="设备令牌校验失败")
    db.execute("UPDATE agent_tokens SET last_used = ? WHERE machine_id = ?",
               (now_ts(), machine_id))


class RegisterRequest(BaseModel):
    smbios_uuid: str = ""
    mac: str = ""
    hostname: str = ""
    os_name: str = ""
    os_build: str = ""
    architecture: str = ""
    agent_version: str = ""
    inventory: dict = Field(default_factory=dict)


class HeartbeatRequest(BaseModel):
    stage: str = "online"
    agent_version: str = ""


class TaskReportRequest(BaseModel):
    status: str  # succeeded / failed
    result: dict = Field(default_factory=dict)
    error_message: str = ""


class InventoryUpdate(BaseModel):
    inventory: dict


@router.post("/register")
def register(body: RegisterRequest) -> dict:
    """设备注册：机器 ID 优先 SMBIOS UUID，缺省 MAC，最后服务端生成。"""
    machine_id = body.smbios_uuid or body.mac or f"auto-{secrets.token_hex(6)}"
    existing = db.query_one("SELECT id FROM machines WHERE id = ?", (machine_id,))
    if existing:
        # 重装系统后重复注册：补全信息并轮换令牌（旧令牌立即失效）
        db.execute("UPDATE agent_tokens SET revoked = 1 WHERE machine_id = ?", (machine_id,))
    else:
        db.execute(
            """INSERT INTO machines (id, smbios_uuid, mac, hostname, os_name, os_build,
                   architecture, agent_version, stage, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'online', ?, ?)""",
            (machine_id, body.smbios_uuid, body.mac, body.hostname, body.os_name,
             body.os_build, body.architecture, body.agent_version, now_ts(), now_ts()))
    db.execute(
        "UPDATE machines SET hostname = ?, os_name = ?, os_build = ?, architecture = ?, "
        "agent_version = ?, stage = 'online', last_seen = ?, updated_at = ? WHERE id = ?",
        (body.hostname, body.os_name, body.os_build, body.architecture,
         body.agent_version, now_ts(), now_ts(), machine_id))

    token = secrets.token_urlsafe(32)
    db.execute(
        "INSERT OR REPLACE INTO agent_tokens (machine_id, token_hash, created_at, "
        "last_used, revoked) VALUES (?, ?, ?, ?, 0)",
        (machine_id, _hash_token(token), now_ts(), now_ts()))
    db.audit("agent", "register", target=machine_id, detail={"hostname": body.hostname})

    if body.inventory:
        apply_inventory(machine_id, body.inventory)
    return {"machine_id": machine_id, "token": token,
            "actions": ["disable_temp_account"]}


@router.post("/{machine_id}/heartbeat")
def heartbeat(machine_id: str, body: HeartbeatRequest,
              x_agent_token: str = Header(default="")) -> dict:
    _auth_machine(machine_id, x_agent_token)
    db.execute(
        "UPDATE machines SET stage = ?, agent_version = COALESCE(NULLIF(?, ''), agent_version), "
        "last_seen = ?, updated_at = ? WHERE id = ?",
        (body.stage, body.agent_version, now_ts(), now_ts(), machine_id))
    # 顺带返回待执行任务数量，Agent 减少一次无效轮询
    pending = db.query_one(
        "SELECT COUNT(*) AS c FROM tasks WHERE machine_id = ? AND status IN ('pending','dispatched')",
        (machine_id,))["c"]
    return {"ok": True, "pending_tasks": pending}


@router.get("/{machine_id}/tasks")
def pull_tasks(machine_id: str, limit: int = 5,
               x_agent_token: str = Header(default="")) -> list[dict]:
    """拉取待执行任务并原子标记为 dispatched（防重复执行）。"""
    _auth_machine(machine_id, x_agent_token)
    tasks = db.query(
        "SELECT * FROM tasks WHERE machine_id = ? AND status = 'pending' "
        "ORDER BY id LIMIT ?", (machine_id, min(limit, 20)))
    dispatched = []
    for task in tasks:
        changed = db.execute(
            "UPDATE tasks SET status = 'dispatched', started_at = ? "
            "WHERE id = ? AND status = 'pending'",
            (now_ts(), task["id"]))
        if changed:  # 原子更新成功才算分发
            dispatched.append({"id": task["id"], "kind": task["kind"],
                               "payload": task["payload_json"]})
    return dispatched


@router.post("/{machine_id}/tasks/{task_id}/report")
def report_task(machine_id: str, task_id: int, body: TaskReportRequest,
                x_agent_token: str = Header(default="")) -> dict:
    _auth_machine(machine_id, x_agent_token)
    task = db.query_one("SELECT * FROM tasks WHERE id = ? AND machine_id = ?",
                        (task_id, machine_id))
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task["status"] in ("succeeded", "failed"):
        # 幂等回执：重复上报直接确认，不覆盖首次结果
        return {"ok": True, "dedup": True}
    import json
    db.execute(
        "UPDATE tasks SET status = ?, finished_at = ?, result_json = ?, error_message = ? "
        "WHERE id = ?",
        ("succeeded" if body.status == "succeeded" else "failed",
         now_ts(),
         json.dumps(body.result, ensure_ascii=False) if body.result else None,
         body.error_message, task_id))

    # 驱动修复任务的回执需同步设备阶段（§9.6）
    if task["kind"] == "install_drivers":
        from server.deploy import driver_repair
        driver_repair.apply_repair_result(machine_id, body.result or {})

    return {"ok": True}


def apply_inventory(machine_id: str, inventory: dict) -> None:
    """把采集到的硬件清单写入 machines 台账。"""
    import json
    hwids = inventory.get("hwids", [])
    devices = inventory.get("devices", [])
    problem = inventory.get("problem_devices", [])
    stage = "driver_problem" if problem else inventory.get("stage", "online")
    db.execute(
        """UPDATE machines SET hostname = COALESCE(NULLIF(?, ''), hostname),
               board_vendor = COALESCE(NULLIF(?, ''), board_vendor),
               board_product = COALESCE(NULLIF(?, ''), board_product),
               model = COALESCE(NULLIF(?, ''), model),
               cpu = COALESCE(NULLIF(?, ''), cpu),
               memory_gb = ?, os_name = COALESCE(NULLIF(?, ''), os_name),
               os_build = COALESCE(NULLIF(?, ''), os_build),
               architecture = COALESCE(NULLIF(?, ''), architecture),
               hwids_json = ?, devices_json = ?, problem_devices_json = ?,
               stage = ?, last_seen = ?, updated_at = ? WHERE id = ?""",
        (inventory.get("hostname", ""), inventory.get("board_vendor", ""),
         inventory.get("board_product", ""), inventory.get("model", ""),
         inventory.get("cpu", ""), inventory.get("memory_gb"),
         inventory.get("os_name", ""), inventory.get("os_build", ""),
         inventory.get("architecture", ""),
         json.dumps(hwids, ensure_ascii=False), json.dumps(devices, ensure_ascii=False),
         json.dumps(problem, ensure_ascii=False), stage,
         now_ts(), now_ts(), machine_id))


@router.post("/{machine_id}/inventory")
def update_inventory(machine_id: str, body: InventoryUpdate,
                     x_agent_token: str = Header(default="")) -> dict:
    _auth_machine(machine_id, x_agent_token)
    apply_inventory(machine_id, body.inventory)
    return {"ok": True}


@router.get("/bundle")
def agent_bundle() -> StreamingResponse:
    """打包 agent 目录供 WinPE/首登下载（Install-Agent.ps1 消费）。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for script in AGENT_DIR.glob("*.ps1"):
            archive.write(script, script.name)
    buffer.seek(0)
    return StreamingResponse(buffer, media_type="application/zip",
                             headers={"Content-Disposition":
                                      "attachment; filename=agent.zip"})
