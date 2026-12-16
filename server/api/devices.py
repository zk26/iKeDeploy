"""设备管理 API：网段扫描、PXE 被动发现、设备登记、快速装机。

设计目标（用户简化流程）：
    设置网段 → 扫描出在线设备 → 登记到设备列表
    → 勾选设备 → 选 ISO → 设无人值守等选项 → 一键装机
    「装机批次」不再是用户概念，内部自动创建单次批次驱动既有部署引擎。
"""

import logging
import time
import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from server.db import db, utcnow
from server.deploy import discovery, job_manager
from server.pxe.service import pxe_manager

log = logging.getLogger("ikedeploy.api.devices")
router = APIRouter(prefix="/api/v1")


class ScanRequest(BaseModel):
    subnet: str = Field(min_length=1)


@router.post("/scan")
def scan_devices(body: ScanRequest) -> dict:
    """主动扫描网段：返回在线设备 [{ip, mac}]，并标记是否已在设备列表。"""
    try:
        devices = discovery.scan_subnet(body.subnet)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"扫描失败：{exc}")
    registered = {row["mac"] for row in db.query("SELECT mac FROM machines")}
    for item in devices:
        item["registered"] = item["mac"] in registered
    db.audit("admin", "subnet_scan", detail={"subnet": body.subnet,
                                             "found": len(devices)})
    return {"subnet": body.subnet, "devices": devices}


@router.get("/discover/pxe")
def pxe_discovered() -> dict:
    """PXE 被动发现：从 PXE 实时日志提取发起过引导请求的设备（按 MAC 去重）。"""
    events = pxe_manager.events()
    discovered: dict[str, dict] = {}
    for event in events:
        if event.get("event") != "pxe_discover" or not event.get("mac"):
            continue
        mac = event["mac"]
        current = discovered.setdefault(mac, {"mac": mac, "arch": "",
                                              "last_time": ""})
        detail = event.get("detail") or ""
        if "arch=" in detail:
            arch = detail.split("arch=")[1].split(" ")[0]
            current["arch"] = arch
        if event.get("time", "") > current["last_time"]:
            current["last_time"] = event["time"]
    registered = {row["mac"] for row in db.query("SELECT mac FROM machines")}
    devices = sorted(discovered.values(), key=lambda item: item["last_time"])
    for item in devices:
        item["registered"] = item["mac"] in registered
    return {"devices": devices}


class RegisterRequest(BaseModel):
    mac: str = Field(min_length=12)
    hostname: str = ""
    ip: str = ""


def _default_hostname(mac: str) -> str:
    return "PC-" + mac.replace(":", "")[-4:].upper()


@router.post("/machines/register")
def register_machine(body: RegisterRequest) -> dict:
    """登记设备到设备列表（扫描结果 / PXE 发现的 MAC 均可登记）。"""
    from server.pxe import bootmenu
    mac = bootmenu.normalize_mac(body.mac)
    hex_only = mac.replace(":", "")
    if len(mac) != 17 or not all(c in "0123456789ABCDEF" for c in hex_only):
        raise HTTPException(status_code=400, detail=f"MAC 地址无效: {body.mac}")
    existing = db.query_one("SELECT * FROM machines WHERE mac = ?", (mac,))
    if existing:
        return {"ok": True, "machine": existing, "created": False}
    machine_id = uuid.uuid4().hex[:12]
    db.execute(
        """INSERT INTO machines (id, mac, hostname, stage, created_at, updated_at)
           VALUES (?, ?, ?, 'registered', ?, ?)""",
        (machine_id, mac, body.hostname.strip() or _default_hostname(mac),
         utcnow(), utcnow()))
    db.audit("admin", "machine_register", target=machine_id,
             detail={"mac": mac, "ip": body.ip or None})
    machine = db.query_one("SELECT * FROM machines WHERE id = ?", (machine_id,))
    return {"ok": True, "machine": machine, "created": True}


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
                (f"{body.hostname_prefix.strip()}-{suffix}", utcnow(),
                 machine["id"]))
    elif any(not machine["hostname"] for machine in machines):
        for machine in machines:
            if not machine["hostname"]:
                db.execute(
                    "UPDATE machines SET hostname = ?, updated_at = ? WHERE id = ?",
                    (_default_hostname(machine["mac"]), utcnow(), machine["id"]))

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
