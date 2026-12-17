"""驱动中心 API（规格书 §12.5）。"""

import io
import json
import zipfile
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from server.db import db, now_ts
from server.deploy import driver_manager

router = APIRouter(prefix="/api/v1")


class ImportRequest(BaseModel):
    source_path: str = Field(min_length=1)
    name: str = ""


class MappingRequest(BaseModel):
    board_vendor: str = Field(min_length=1)
    board_product: str = Field(min_length=1)
    pack_id: str = Field(min_length=1)
    priority: int = Field(default=100)


@router.get("/drivers")
def list_drivers() -> dict:
    return {"packs": driver_manager.list_packs()}


@router.post("/drivers/import")
def import_driver(body: ImportRequest) -> dict:
    try:
        return driver_manager.start_import(body.source_path, body.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/drivers/{pack_id}")
def driver_detail(pack_id: str) -> dict:
    pack = driver_manager.get_pack(pack_id)
    if not pack:
        raise HTTPException(status_code=404, detail="驱动包不存在")
    hwids = driver_manager.pack_hwids(pack_id)
    pack["hwids"] = [row["hwid"] for row in hwids]
    pack["inf_files"] = sorted({row["inf_name"] for row in hwids})
    return pack


@router.get("/drivers/{pack_id}/bundle")
def driver_bundle(pack_id: str) -> StreamingResponse:
    """驱动包 zip 分发（WinPE 部署时下载注入目标系统）。"""
    pack = driver_manager.get_pack(pack_id)
    if not pack:
        raise HTTPException(status_code=404, detail="驱动包不存在")
    local = Path(pack["local_path"])
    if not local.is_dir():
        raise HTTPException(status_code=404, detail="驱动包文件已缺失，请重新导入")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for file in local.rglob("*"):
            if file.is_file():
                archive.write(file, file.relative_to(local))
    buffer.seek(0)
    return StreamingResponse(
        buffer, media_type="application/zip",
        headers={"Content-Disposition":
                 f"attachment; filename=driver-{pack_id}.zip"})


@router.delete("/drivers/{pack_id}")
def delete_driver(pack_id: str) -> dict:
    try:
        driver_manager.delete_pack(pack_id)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/drivers/mappings/board")
def board_mappings() -> dict:
    return {"mappings": driver_manager.list_board_mappings()}


@router.post("/drivers/mappings/board")
def add_board_mapping(body: MappingRequest) -> dict:
    try:
        driver_manager.set_board_mapping(body.board_vendor, body.board_product,
                                         body.pack_id, body.priority)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/drivers/mappings/board")
def remove_board_mapping(board_vendor: str, board_product: str, pack_id: str) -> dict:
    driver_manager.delete_board_mapping(board_vendor, board_product, pack_id)
    return {"ok": True}


@router.get("/machines/{machine_id}/drivers")
def machine_driver_suggestions(machine_id: str) -> dict:
    """按 §9.5 规则推荐驱动包（精确 hwid 优先，其次主板映射）。"""
    machine = db.query_one("SELECT * FROM machines WHERE id = ?", (machine_id,))
    if not machine:
        raise HTTPException(status_code=404, detail="设备不存在")
    suggestions = driver_manager.match_packs(machine)

    # 附带该机器缺失驱动详情（用于驱动修复场景 §9.6）
    problem = json.loads(machine.get("problem_devices_json") or "[]")
    return {"machine_id": machine_id, "suggestions": suggestions,
            "problem_devices": problem}


@router.post("/machines/{machine_id}/drivers/approve")
def approve_suggestions(machine_id: str) -> dict:
    """把推荐结果固化为已批准的主板映射。"""
    machine = db.query_one("SELECT * FROM machines WHERE id = ?", (machine_id,))
    if not machine:
        raise HTTPException(status_code=404, detail="设备不存在")
    suggestions = driver_manager.match_packs(machine)
    approved = []
    for item in suggestions:
        if not machine.get("board_vendor"):
            break
        driver_manager.set_board_mapping(machine["board_vendor"],
                                         machine["board_product"],
                                         item["pack_id"], item["priority"])
        approved.append(item["pack_id"])
    db.audit("admin", "driver_mapping_approve", target=machine_id,
             detail={"packs": approved})
    return {"ok": True, "approved": approved}
