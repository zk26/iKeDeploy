"""PXE 管理 API 与动态引导脚本端点（规格书 §6 / §12）。"""

import logging

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from server.config import PXE_CONFIG, set_allowed_subnets
from server.db import db
from server.pxe import bootmenu
from server.pxe.service import pxe_manager

log = logging.getLogger("ikedeploy.api.pxe")
router = APIRouter(prefix="/api/v1")


class PxeToggle(BaseModel):
    enabled: bool


class DryRunToggle(BaseModel):
    dry_run: bool


class SubnetsUpdate(BaseModel):
    subnets: list[str] = []


@router.get("/pxe/status")
def pxe_status() -> dict:
    return pxe_manager.status()


@router.post("/pxe/toggle")
async def pxe_toggle(body: PxeToggle) -> dict:
    """启停 PXE 网络服务；启动失败时返回明确错误且不影响主服务。"""
    if body.enabled:
        await pxe_manager.start()
        db.audit("admin", "pxe_start", detail={"dry_run": PXE_CONFIG["dry_run"]})
    else:
        await pxe_manager.stop()
        db.audit("admin", "pxe_stop")
    return pxe_manager.status()


@router.post("/pxe/dry-run")
async def pxe_dry_run(body: DryRunToggle) -> dict:
    """切换 DRY-RUN；运行中的服务同步更新应答模式。"""
    PXE_CONFIG["dry_run"] = body.dry_run
    if pxe_manager.proxydhcp:
        pxe_manager.proxydhcp.dry_run = body.dry_run
    db.audit("admin", "pxe_dry_run", detail={"dry_run": body.dry_run})
    log.warning("PXE DRY-RUN 已切换为 %s", body.dry_run)
    return pxe_manager.status()


@router.post("/pxe/subnets")
async def pxe_subnets(body: SubnetsUpdate) -> dict:
    """设置网段白名单（空 = 不限制）；校验失败返回 400，运行中服务即时生效。"""
    try:
        normalized = set_allowed_subnets(body.subnets)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    db.audit("admin", "pxe_subnets", detail={"allowed_subnets": normalized})
    log.warning("PXE 网段白名单已更新：%s", normalized or "（不限制）")
    return pxe_manager.status()


@router.get("/boot/bootstrap.ipxe", response_class=PlainTextResponse)
def boot_bootstrap() -> str:
    """HTTP 形式的静态 bootstrap（TFTP 之外的备用入口）。"""
    return bootmenu.static_bootstrap().decode()


@router.get("/boot/script", response_class=PlainTextResponse)
def boot_script(mac: str = Query(default=""), uuid: str = Query(default=""),
                arch: str = Query(default="")) -> str:
    """iPXE 动态引导脚本：按 MAC/UUID 决定是否进入装机流程。"""
    return bootmenu.render_boot_script(mac=mac, uuid=uuid, arch=arch)
