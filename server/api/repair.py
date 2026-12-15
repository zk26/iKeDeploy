"""驱动修复 API（规格书 §9.6）。"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from server.deploy import driver_repair

router = APIRouter(prefix="/api/v1")


class BatchRepairRequest(BaseModel):
    machine_ids: list[str] = Field(default_factory=list)


@router.get("/drivers/repair/candidates")
def repair_candidates() -> dict:
    """异常设备 + 可匹配驱动包的机器清单。"""
    return {"candidates": driver_repair.repair_candidates()}


@router.get("/machines/{machine_id}/drivers/plan")
def repair_plan(machine_id: str) -> dict:
    """查看单台设备的修复计划（不影响设备状态）。"""
    machine = driver_repair.get_machine(machine_id)
    if not machine:
        raise HTTPException(status_code=404, detail="设备不存在")
    return driver_repair.build_repair_plan(machine)


@router.post("/machines/{machine_id}/drivers/install")
def queue_repair(machine_id: str) -> dict:
    try:
        return driver_repair.queue_repair(machine_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/drivers/repair/batch")
def batch_repair(body: BatchRepairRequest) -> dict:
    return driver_repair.batch_repair(body.machine_ids or None)
