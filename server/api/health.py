"""健康检查与系统状态 API（规格书 §12.1）。"""

import platform
import time

from fastapi import APIRouter

from server.config import APP_NAME, VERSION, DATABASE_PATH, PXE_CONFIG, SERVER_CONFIG
from server.db import db

router = APIRouter(prefix="/api/v1")

_STARTED_AT = time.time()


@router.get("/health")
def health() -> dict:
    """存活探针：Electron 壳与部署链路均依赖此接口判断服务就绪。"""
    return {"status": "ok", "app": APP_NAME, "version": VERSION}


@router.get("/system/status")
def system_status() -> dict:
    """系统运行信息：运行时长、数据库、各资源计数、网络服务状态。"""
    uptime_seconds = int(time.time() - _STARTED_AT)
    db_size = DATABASE_PATH.stat().st_size if DATABASE_PATH.exists() else 0

    def count(table: str) -> int:
        try:
            row = db.query_one(f"SELECT COUNT(*) AS c FROM {table}")
            return int(row["c"]) if row else 0
        except Exception:
            return -1

    return {
        "app": APP_NAME,
        "version": VERSION,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "uptime_seconds": uptime_seconds,
        "database": {
            "path": str(DATABASE_PATH),
            "size_bytes": db_size,
        },
        "counts": {
            "machines": count("machines"),
            "images": count("images"),
            "driver_packs": count("driver_packs"),
            "tasks": count("tasks"),
            "jobs": count("jobs"),
        },
        "services": {
            "host": SERVER_CONFIG["host"],
            "port": SERVER_CONFIG["port"],
            "pxe": {
                "enabled": PXE_CONFIG["enabled"],
                "dry_run": PXE_CONFIG["dry_run"],
            },
        },
    }
