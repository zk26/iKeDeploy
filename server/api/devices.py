"""设备管理 API：快速装机。

设备发现入口 = PXE 应答（proxydhcp 收到范围内引导请求即自动登记，
见 server/deploy/device_registry.ensure_machine），本模块不再提供主动扫描。

设计目标（用户简化流程）：
    PXE 设置应答范围 → 机器网络启动自动登记 → 勾选设备 → 选 ISO → 选项 → 一键装机
    「装机批次」不再是用户概念，内部自动创建单次批次驱动既有部署引擎。
"""

import logging
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from server.db import db, now_ts
from server.deploy import job_manager

log = logging.getLogger("ikedeploy.api.devices")
router = APIRouter(prefix="/api/v1")


class QuickDeployRequest(BaseModel):
    machine_ids: list[str] = Field(min_length=1)
    image_id: str = Field(min_length=1)
    unattended: bool = True
    hostname_prefix: str = ""
    admin_password: str = ""


@router.post("/deploy/quick")
def quick_deploy(body: QuickDeployRequest) -> dict:
    """快速装机：勾选设备 → 选镜像 → 选项 → 内部自动创建并启动批次。

    装机弹窗的确认即破坏性授权（目标机器将被分区重装）。
    """
    machines = db.query(
        "SELECT id, mac, hostname FROM machines WHERE id IN "
        f"({','.join('?' * len(body.machine_ids))})", tuple(body.machine_ids))
    missing = set(body.machine_ids) - {m["id"] for m in machines}
    if missing:
        raise HTTPException(status_code=400,
                            detail=f"设备不存在: {', '.join(sorted(missing))}")
    if body.hostname_prefix:
        # 按前缀批量生成主机名：前缀 + MAC 后 4 位，保证同批唯一
        for machine in machines:
            suffix = machine["mac"].replace(":", "")[-4:].upper()
            db.execute(
                "UPDATE machines SET hostname = ?, updated_at = ? WHERE id = ?",
                (f"{body.hostname_prefix.strip()}-{suffix}", now_ts(),
                 machine["id"]))

    try:
        job = job_manager.create_job(
            name=f"快速装机 {time.strftime('%m-%d %H:%M')}",
            image_id=body.image_id,
            target_machine_ids=list(body.machine_ids))
        job_manager.start_job(job["id"], destructive_authorized=True)
        db.execute(
            """UPDATE jobs SET unattended = ?, hostname_prefix = ?,
                   custom_password = ? WHERE id = ?""",
            (1 if body.unattended else 0, body.hostname_prefix.strip() or None,
             body.admin_password.strip() or None, job["id"]))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    db.audit("admin", "quick_deploy", target=job["id"],
             detail={"machines": len(body.machine_ids),
                     "image": body.image_id, "unattended": body.unattended})
    return {"ok": True, "job_id": job["id"],
            "machines": len(body.machine_ids)}
