"""装机批次 API（规格书 §12.1）。"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from server.deploy import job_manager

router = APIRouter(prefix="/api/v1")


class JobCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    image_id: str = Field(min_length=1)
    target_machine_ids: list[str] = Field(min_length=1)
    apply_mode: str = Field(default="dism", pattern="^(dism|setup)$")


class JobStartRequest(BaseModel):
    destructive_authorized: bool = False


@router.get("/jobs")
def list_jobs() -> dict:
    return {"jobs": job_manager.list_jobs()}


@router.post("/jobs")
def create_job(body: JobCreateRequest) -> dict:
    try:
        return job_manager.create_job(body.name, body.image_id,
                                      body.target_machine_ids, body.apply_mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/jobs/{job_id}")
def job_detail(job_id: str) -> dict:
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="批次不存在")
    return job


@router.post("/jobs/{job_id}/start")
def start_job(job_id: str, body: JobStartRequest) -> dict:
    try:
        return job_manager.start_job(job_id, body.destructive_authorized)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/jobs/{job_id}/pause")
def pause_job(job_id: str) -> dict:
    try:
        return job_manager.set_job_status(job_id, "paused")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/jobs/{job_id}/resume")
def resume_job(job_id: str) -> dict:
    """恢复暂停批次（保持既有授权设置）。"""
    try:
        job = job_manager.get_job(job_id)
        if not job:
            raise ValueError("批次不存在")
        return job_manager.start_job(job_id, bool(job["destructive_authorized"]))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/jobs/{job_id}/stop")
def stop_job(job_id: str) -> dict:
    try:
        return job_manager.set_job_status(job_id, "stopped")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/jobs/{job_id}")
def delete_job(job_id: str) -> dict:
    try:
        job_manager.delete_job(job_id)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
