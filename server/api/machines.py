"""机器台账 API（规格书 §12.2）。"""

import ipaddress
import json
import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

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


def _validate_ip(field: str, value: str, allow_none: bool = False) -> str:
    """校验 IPv4 地址字段，空值表示清除该配置。"""
    if not value or not value.strip():
        if allow_none:
            return ""
        return value
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{field} 不是合法的 IP 地址: {value}")
    if address.version != 4:
        raise HTTPException(status_code=400, detail=f"{field} 仅支持 IPv4 地址")
    return str(address)


def _mask_to_prefix(netmask: str) -> int:
    """子网掩码 → 前缀长度（如 255.255.255.0 → 24）。"""
    try:
        return ipaddress.ip_network(f"0.0.0.0/{netmask}", strict=False).prefixlen
    except ValueError:
        raise HTTPException(status_code=400, detail=f"子网掩码不合法: {netmask}")


class MachineEditRequest(BaseModel):
    """固定 IP 编辑：留空字段表示清除（恢复 DHCP）。"""
    static_ip: str = Field(default="")
    static_netmask: str = Field(default="")
    static_gateway: str = Field(default="")
    static_dns: str = Field(default="")


@router.put("/machines/{machine_id}")
def edit_machine(machine_id: str, body: MachineEditRequest) -> dict:
    """编辑机器固定 IP 配置（部署时 unattend 首登下发）。"""
    machine = db.query_one("SELECT id FROM machines WHERE id = ?", (machine_id,))
    if not machine:
        raise HTTPException(status_code=404, detail="设备不存在")

    static_ip = _validate_ip("固定 IP", body.static_ip, allow_none=True)
    static_netmask = ""
    static_gateway = ""
    static_dns = ""
    if static_ip:
        # 填了固定 IP 后掩码必填，网关/DNS 可选
        static_netmask = _validate_ip("子网掩码", body.static_netmask)
        if not static_netmask:
            raise HTTPException(status_code=400, detail="设置了固定 IP 时子网掩码必填")
        _mask_to_prefix(static_netmask)
        static_gateway = _validate_ip("默认网关", body.static_gateway, allow_none=True)
        static_dns = _validate_ip("DNS", body.static_dns, allow_none=True)

    db.execute(
        """UPDATE machines SET static_ip = ?, static_netmask = ?,
               static_gateway = ?, static_dns = ?, updated_at = ? WHERE id = ?""",
        (static_ip or None, static_netmask or None, static_gateway or None,
         static_dns or None, utcnow(), machine_id))
    db.audit("admin", "machine_edit", target=machine_id,
             detail={"static_ip": static_ip or None})
    updated = db.query_one("SELECT * FROM machines WHERE id = ?", (machine_id,))
    return updated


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
