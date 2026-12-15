"""统一管理 API：概览统计 / 任务列表 / 审计日志 / 设置（规格书 §12.6-12.9）。"""

import json
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from server.config import DATABASE_PATH, DATA_DIR, PAYLOAD_DIR, VERSION, PXE_CONFIG
from server.db import db, utcnow
from server.pxe.service import pxe_manager

log = logging.getLogger("ikedeploy.api.admin")
router = APIRouter(prefix="/api/v1")


@router.get("/overview")
def overview() -> dict:
    """总览页统计（真实数据）。"""
    machines = db.query_one(
        """SELECT COUNT(*) AS total,
                  SUM(CASE WHEN stage = 'online' THEN 1 ELSE 0 END) AS online,
                  SUM(CASE WHEN stage = 'deploying' THEN 1 ELSE 0 END) AS deploying,
                  SUM(CASE WHEN stage = 'driver_problem' THEN 1 ELSE 0 END) AS problem,
                  SUM(CASE WHEN stage = 'finished' THEN 1 ELSE 0 END) AS finished
           FROM machines""")
    jobs = db.query_one(
        """SELECT COUNT(*) AS total,
                  SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END) AS running
           FROM jobs""")
    jm = db.query_one(
        """SELECT COUNT(*) AS total,
                  SUM(CASE WHEN status = 'finished' THEN 1 ELSE 0 END) AS done,
                  SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed
           FROM job_machines""")
    images = db.query_one(
        "SELECT COUNT(*) AS total FROM images WHERE status = 'ready'")
    packs = db.query_one(
        "SELECT COUNT(*) AS total, COALESCE(SUM(hwid_count), 0) AS hwids "
        "FROM driver_packs WHERE status = 'ready'")
    tasks_pending = db.query_one(
        "SELECT COUNT(*) AS total FROM tasks WHERE status IN ('pending', 'dispatched')")
    pxes = pxe_manager.status()
    return {
        "machines": machines,
        "jobs": jobs,
        "deploy_progress": jm,
        "images_ready": images["total"],
        "driver_packs": packs,
        "tasks_pending": tasks_pending["total"],
        "pxe": pxes,
        "version": VERSION,
    }


@router.get("/tasks")
def list_tasks(status: str = "", kind: str = "", machine_id: str = "",
               limit: int = 100) -> dict:
    sql = """SELECT t.*, m.hostname FROM tasks t
             LEFT JOIN machines m ON m.id = t.machine_id"""
    conditions, params = [], []
    if status:
        conditions.append("t.status = ?")
        params.append(status)
    if kind:
        conditions.append("t.kind = ?")
        params.append(kind)
    if machine_id:
        conditions.append("t.machine_id = ?")
        params.append(machine_id)
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY t.id DESC LIMIT ?"
    params.append(min(limit, 500))
    tasks = db.query(sql, tuple(params))
    for task in tasks:
        if task.get("result_json"):
            task["result"] = json.loads(task.pop("result_json"))
        else:
            task.pop("result_json", None)
        if task.get("payload_json"):
            task["payload"] = json.loads(task.pop("payload_json"))
        else:
            task.pop("payload_json", None)
    return {"tasks": tasks}


@router.post("/tasks/{task_id}/retry")
def retry_task(task_id: int) -> dict:
    """失败任务重试：重置为 pending 重新排队。"""
    task = db.query_one("SELECT * FROM tasks WHERE id = ?", (task_id,))
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task["status"] not in ("failed", "succeeded"):
        raise HTTPException(status_code=400, detail="仅失败/已完成任务可重新排队")
    db.execute(
        "UPDATE tasks SET status = 'pending', result_json = NULL, "
        "error_message = NULL, finished_at = NULL, started_at = NULL WHERE id = ?",
        (task_id,))
    db.audit("admin", "task_retry", target=str(task_id),
             detail={"machine": task["machine_id"], "kind": task["kind"]})
    return {"ok": True}


@router.get("/audit")
def list_audit(action: str = "", category: str = "", limit: int = 200) -> dict:
    sql = "SELECT * FROM audit_logs"
    conditions, params = [], []
    if action:
        conditions.append("action = ?")
        params.append(action)
    if category:
        conditions.append("category = ?")
        params.append(category)
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(min(limit, 1000))
    logs = db.query(sql, tuple(params))
    for entry in logs:
        if entry.get("detail_json"):
            entry["detail"] = json.loads(entry.pop("detail_json"))
        else:
            entry.pop("detail_json", None)
    return {"logs": logs}


class SettingsUpdate(BaseModel):
    dry_run: bool | None = None


def _read_dir_config() -> dict:
    """实时读取目录覆盖配置（DIR_CONFIG 仅在进程启动时加载）。"""
    config_file = DATA_DIR / "data-config.json"
    if config_file.exists():
        try:
            return json.loads(config_file.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


@router.get("/settings")
def get_settings() -> dict:
    status = pxe_manager.status()
    dir_config = _read_dir_config()
    return {
        "version": VERSION,
        "dry_run": PXE_CONFIG["dry_run"],
        "pxe_running": status["enabled"],
        "data_dir": str(DATA_DIR),
        "database": str(DATABASE_PATH),
        "payload_dir": str(PAYLOAD_DIR),
        "data_dir_configured": dir_config.get("data_dir", ""),
        "payload_dir_configured": dir_config.get("payload_dir", ""),
        "payload": pxe_manager.payload_files(),
        "db_size": DATABASE_PATH.stat().st_size if DATABASE_PATH.exists() else 0,
    }


class DirsUpdate(BaseModel):
    data_dir: str | None = None
    payload_dir: str | None = None


def _validate_dir(value: str, label: str) -> str:
    """目录覆盖值校验：空串表示恢复默认；非空必须是已存在的目录。"""
    value = value.strip()
    if not value:
        return ""
    if not Path(value).is_dir():
        raise HTTPException(status_code=400, detail=f"{label}不存在或不是目录：{value}")
    return str(Path(value).resolve())


@router.post("/settings/dirs")
def update_dirs(body: DirsUpdate) -> dict:
    """保存目录覆盖配置（data-config.json），重启应用后生效。"""
    config = {}
    config_file = DATA_DIR / "data-config.json"
    if config_file.exists():
        try:
            config = json.loads(config_file.read_text(encoding="utf-8"))
        except Exception:
            config = {}
    changed = {}
    if body.data_dir is not None:
        value = _validate_dir(body.data_dir, "数据目录")
        if value:
            config["data_dir"] = value
        else:
            config.pop("data_dir", None)
        changed["data_dir"] = value or "（默认）"
    if body.payload_dir is not None:
        value = _validate_dir(body.payload_dir, "payload 目录")
        if value:
            config["payload_dir"] = value
        else:
            config.pop("payload_dir", None)
        changed["payload_dir"] = value or "（默认）"
    config_file.write_text(json.dumps(config, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    db.audit("admin", "dirs_update", detail=changed)
    return {"ok": True, "message": "已保存，重启应用后生效", "changed": changed}


@router.post("/settings/dry-run")
def toggle_dry_run(body: SettingsUpdate) -> dict:
    """DRY-RUN 开关：开启后 PXE 只记录不响应（保护生产网络）。"""
    from server.config import set_dry_run
    set_dry_run(bool(body.dry_run))
    db.audit("admin", "dry_run_toggle", detail={"dry_run": bool(body.dry_run)})
    return {"ok": True, "dry_run": bool(body.dry_run)}
