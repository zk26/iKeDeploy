"""镜像管理 API（规格书 §12.4）。"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from server.deploy import image_manager

router = APIRouter(prefix="/api/v1")


class ImportRequest(BaseModel):
    source_path: str = Field(min_length=1)
    image_index: int = Field(default=0, ge=0, description="镜像索引，0=自动取第一个")


@router.get("/images")
def list_images() -> dict:
    return {"images": image_manager.list_images()}


@router.post("/images/import")
def import_image(body: ImportRequest) -> dict:
    """启动后台导入，立即返回镜像记录（status=importing，前端轮询）。"""
    try:
        return image_manager.start_import(body.source_path, body.image_index)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/images/{image_id}")
def image_detail(image_id: str) -> dict:
    image = image_manager.get_image(image_id)
    if not image:
        raise HTTPException(status_code=404, detail="镜像不存在")
    return image


@router.post("/images/{image_id}/verify")
def verify_image(image_id: str) -> dict:
    try:
        return image_manager.verify_image(image_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/images/{image_id}")
def delete_image(image_id: str) -> dict:
    try:
        image_manager.delete_image(image_id)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
