"""机器台账 API（规格书 §12.2）。"""

import json
import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from server.db import db, utcnow

log = logging.getLogger("ikedeploy.api.machines")
router = APIRouter(prefix="/api/v1")


@router.get("/machines")
def list_machines(stage: str = "", keyword: str = "") -> dict:
    sql = "SELECT * FROM machines"
    conditions, params = [], []
    if stage:
        conditions.append("stage = ?")
        params.append(stage)
    if keyword:
        conditions.append("(hostname LIKE ? OR mac LIKE ? OR board_product LIKE ?)")
        params.extend([f"%{keyword}%"] * 3)
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY last_seen DESC"
    machines = db.query(sql, tuple(params))
    # 汇总字段：异常设备数量
    for machine in machines:
        problem = machine.get("problem_devices_json")
        machine["problem_count"] = len(json.loads(problem)) if problem else 0
    return {"machines": machines}


@router.get("/machines/{machine_id}")
def machine_detail(machine_id: str) -> dict:
    machine = db.query_one("SELECT * FROM machines WHERE id = ?", (machine_id,))
    if not machine:
        raise HTTPException(status_code=404, detail="设备不存在")
    for key in ("hwids_json", "devices_json", "problem_devices_json"):
        machine[key.removesuffix("_json")] = json.loads(machine.pop(key) or "[]")
    machine["problem_count"] = len(machine["problem_devices"])
    tasks = db.query(
        "SELECT id, kind, status, created_at, finished_at, error_message "
        "FROM tasks WHERE machine_id = ? ORDER BY id DESC LIMIT 20", (machine_id,))
    machine["recent_tasks"] = tasks
    return machine


@router.delete("/machines/{machine_id}")
def delete_machine(machine_id: str) -> dict:
    result = db.execute("DELETE FROM machines WHERE id = ?", (machine_id,))
    if not result:
        raise HTTPException(status_code=404, detail="设备不存在")
    db.execute("DELETE FROM agent_tokens WHERE machine_id = ?", (machine_id,))
    db.audit("admin", "machine_delete", target=machine_id)
    return {"ok": True}


class RefreshRequest(BaseModel):
    stage: str = "refresh_pending"


@router.post("/machines/{machine_id}/refresh")
def refresh_machine(machine_id: str) -> dict:
    """下发重新采集任务（Phase 9 驱动修复复用同一任务通道）。"""
    machine = db.query_one("SELECT id FROM machines WHERE id = ?", (machine_id,))
    if not machine:
        raise HTTPException(status_code=404, detail="设备不存在")
    task_id = db.insert(
        "INSERT INTO tasks (machine_id, kind, status, created_at) "
        "VALUES (?, 'collect_inventory', 'pending', ?)",
        (machine_id, utcnow()))
    return {"ok": True, "task_id": task_id}
