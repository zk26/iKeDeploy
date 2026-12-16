"""部署任务 API：WinPE 端获取装机任务、磁盘授权校验、unattend 与分区脚本分发。

安全流程（规格书 §7.3 推荐链路）：
    WinPE 获取任务（必须命中运行中批次）
      → 采集磁盘信息提交校验（指纹/USB/授权）
      → 校验通过才下发分区脚本与 unattend
    任一环节失败 WinPE 端安全退出，不执行擦盘
"""

import logging
import secrets
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from server.config import PXE_CONFIG
from server.db import db, utcnow
from server.deploy import disk_policy, unattend as unattend_mod
from server.pxe import bootmenu

log = logging.getLogger("ikedeploy.api.deploy")
router = APIRouter(prefix="/api/v1/deploy")

# 每台机器本次部署的临时凭据（内存持有，重启即失效，Agent 首登后轮换）
_temp_credentials: dict[str, str] = {}


class DiskCheckRequest(BaseModel):
    mac: str
    index: int = Field(ge=0)
    model: str = ""
    serial: str = ""
    size_bytes: int = Field(default=0, ge=0)
    bus_type: str = ""


@router.get("/task")
def deploy_task(mac: str = "") -> dict:
    """下发装机任务：镜像、索引、部署模式、授权状态。

    未命中运行中批次时返回 authorized=false，WinPE 据此安全退出。
    """
    job = bootmenu.find_active_job(mac)
    if not job:
        return {"authorized": False, "reason": "设备不在任何运行中批次"}

    image = db.query_one("SELECT * FROM images WHERE id = ?", (job["image_id"],))
    if not image or image["status"] != "ready":
        return {"authorized": False,
                "reason": f"批次镜像不可用（{job['image_id']}），请检查镜像管理"}

    job_row = db.query_one(
        "SELECT destructive_authorized, apply_mode, unattended, custom_password "
        "FROM jobs WHERE id = ?", (job["id"],))
    # 临时凭据：本机已有则复用，否则生成；快速装机自定义密码优先
    password = _temp_credentials.setdefault(mac, unattend_mod.generate_password())
    if job_row and job_row["custom_password"]:
        password = job_row["custom_password"]
        _temp_credentials[mac] = password

    task = {
        "authorized": True,
        "job": {
            "id": job["id"],
            "name": job["name"],
            "apply_mode": job_row["apply_mode"] if job_row else "dism",
            "destructive_authorized": bool(
                job_row["destructive_authorized"]) if job_row else False,
        },
        "machine": {"mac": bootmenu.normalize_mac(mac)},
        "image": {
            "id": image["id"],
            "path": image["install_path"],
            "index": image["image_index"],
            "sha256": image["sha256"],
            "name": image["image_name"] or image["name"],
        },
        "firmware": "uefi",
        "pxe_dry_run": PXE_CONFIG["dry_run"],
        # 无人值守开关：关闭时 WinPE 跳过 unattend，OOBE 由用户手动完成
        # （Agent 经 SetupComplete.cmd 预装，回执与台账不受影响）
        "unattended": bool(job_row["unattended"]) if job_row else True,
        "admin_password": password,
    }
    machine = db.query_one(
        "SELECT * FROM machines WHERE mac = ?",
        (bootmenu.normalize_mac(mac),))
    task["machine"]["hostname"] = machine["hostname"] if machine else ""
    # 匹配驱动包（§9.5），WinPE 端在镜像应用后注入目标系统
    if machine:
        from server.deploy import job_manager
        task["driver_packs"] = job_manager.driver_packs_for_machine(machine)
    else:
        task["driver_packs"] = []
    db.audit("deploy", "task_dispatch", target=job["id"], detail={"mac": mac})
    return task


@router.get("/active")
def deploy_active() -> dict:
    """是否有装机任务进行中（Electron 关闭软件前的二次确认依据）。

    进行中 = 存在 running 批次且还有未完成的目标机器，或 WinPE 引导文件
    正在自动部署（下载/安装/构建阶段）。
    """
    rows = db.query(
        """SELECT j.id FROM jobs j WHERE j.status = 'running' AND EXISTS (
               SELECT 1 FROM job_machines jm WHERE jm.job_id = j.id
               AND jm.status IN ('pending', 'dispatched', 'deploying'))""")
    from server.deploy import winpe_auto
    building = winpe_auto.status().get("stage") in ("download", "install", "build")
    detail = ""
    if rows:
        detail = f"{len(rows)} 个装机批次进行中，关闭软件会中断 PXE 服务导致部署失败"
    elif building:
        detail = "WinPE 引导文件正在部署，关闭软件会导致构建中断"
    return {"active": bool(rows) or building, "running_jobs": len(rows),
            "winpe_building": building, "detail": detail}


@router.post("/check-disk")
def check_disk(body: DiskCheckRequest) -> dict:
    """磁盘授权校验：通过才允许 WinPE 继续分区与擦除。"""
    job = bootmenu.find_active_job(body.mac)
    if not job:
        raise HTTPException(status_code=403, detail="设备不在运行中批次，拒绝磁盘操作")
    job_row = db.query_one(
        "SELECT destructive_authorized FROM jobs WHERE id = ?", (job["id"],))
    destructive = bool(job_row["destructive_authorized"]) if job_row else False

    decision = disk_policy.evaluate_disk(
        body.model_dump(), authorized_disks=None,
        destructive_authorized=destructive)
    db.audit("deploy", "disk_check", target=job["id"],
             detail={"mac": body.mac, "serial": body.serial,
                     "ok": decision.ok, "reason": decision.reason})
    log.warning("磁盘校验 mac=%s serial=%s → %s (%s)",
                body.mac, body.serial, decision.ok, decision.reason)
    return {"ok": decision.ok, "reason": decision.reason}


@router.get("/diskpart")
def diskpart(firmware: str = "uefi", disk: int = 0) -> PlainTextResponse:
    """分区脚本：仅在批次校验通过后由 WinPE 拉取。"""
    return PlainTextResponse(disk_policy.diskpart_script(firmware, disk),
                             media_type="text/plain")


@router.get("/firstboot/setupcomplete", response_class=PlainTextResponse)
def firstboot_setupcomplete() -> str:
    """Agent 预置钩子：SetupComplete.cmd 原文。"""
    path = Path(__file__).resolve().parent.parent.parent / "winpe" / "firstboot" / "SetupComplete.cmd"
    return path.read_text(encoding="utf-8")


@router.get("/firstboot/install-agent", response_class=PlainTextResponse)
def firstboot_install_agent() -> str:
    """Agent 预置钩子：Install-Agent.ps1 原文。"""
    path = Path(__file__).resolve().parent.parent.parent / "winpe" / "firstboot" / "Install-Agent.ps1"
    return path.read_text(encoding="utf-8")


class DeployReportRequest(BaseModel):
    job_id: str = ""
    status: str = "succeeded"
    error_message: str = ""


@router.post("/report")
def deploy_report(body: DeployReportRequest) -> dict:
    """WinPE 部署完成回执：批次进度流转 + 台账 stage 同步。"""
    task_mac = ""
    result = {"ok": True}
    if body.job_id:
        job = db.query_one("SELECT id, image_id FROM jobs WHERE id = ?", (body.job_id,))
        if not job:
            raise HTTPException(status_code=404, detail="批次不存在")
        # 回执机器通过最近下发的部署任务确定（task_dispatch 审计含 mac）
        audit = db.query_one(
            "SELECT detail_json FROM audit_logs WHERE action = 'task_dispatch' "
            "AND target = ? ORDER BY id DESC", (body.job_id,))
        if audit:
            import json
            task_mac = (json.loads(audit["detail_json"]) or {}).get("mac", "")
        machine_id = None
        if task_mac:
            machine = db.query_one(
                "SELECT id FROM machines WHERE mac = ?",
                (bootmenu.normalize_mac(task_mac),))
            machine_id = machine["id"] if machine else None
        if machine_id:
            from server.deploy import job_manager
            job_manager.report_machine(body.job_id, machine_id,
                                       body.status, body.error_message)
            result["machine_id"] = machine_id
    return result


@router.get("/unattend")
def unattend(mac: str = "", hostname: str = "") -> PlainTextResponse:
    """生成该机器的 autounattend.xml（须命中运行中批次）。"""
    job = bootmenu.find_active_job(mac)
    if not job:
        raise HTTPException(status_code=403, detail="设备不在运行中批次")
    image = db.query_one("SELECT * FROM images WHERE id = ?", (job["image_id"],))
    if not image or image["status"] != "ready":
        raise HTTPException(status_code=404, detail="批次镜像不可用")

    password = _temp_credentials.setdefault(mac, unattend_mod.generate_password())
    machine = db.query_one(
        "SELECT hostname, static_ip, static_netmask, static_gateway, static_dns "
        "FROM machines WHERE mac = ?",
        (bootmenu.normalize_mac(mac),))
    static_ip_config = None
    if machine and machine["static_ip"] and machine["static_netmask"]:
        static_ip_config = {
            "ip": machine["static_ip"],
            "netmask": machine["static_netmask"],
            "gateway": machine["static_gateway"] or "",
            "dns": machine["static_dns"] or "",
        }
    xml = unattend_mod.generate_unattend(
        hostname=hostname or (machine["hostname"] if machine else ""),
        mac=mac,
        image_index=image["image_index"] or 1,
        admin_password=password,
        firmware="uefi",
        static_ip_config=static_ip_config,
    )
    unattend_mod.validate_unattend(xml)
    return PlainTextResponse(xml, media_type="application/xml")
