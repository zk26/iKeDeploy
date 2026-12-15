"""磁盘安全策略（规格书 §7.3，强制模块）。

核心原则：
- 默认禁止擦除，破坏性操作必须显式授权
- 不得擦除 USB 存储设备
- 目标磁盘指纹必须与授权一致，指纹变化即停止
- 多候选系统盘无法确定时停止

磁盘信息由 WinPE 端采集后提交，本模块只做纯逻辑判定（可单测）。
"""

import logging
import re
from dataclasses import dataclass

log = logging.getLogger("ikedeploy.deploy.disk_policy")

# 常见 USB 总线类型（Get-Disk BusType）
USB_BUS_TYPES = {"USB"}

# 系统保留盘符/小容量阈值（<32GB 视为可疑非系统盘）
MIN_SYSTEM_DISK_GB = 32


@dataclass
class DiskDecision:
    ok: bool
    reason: str


def evaluate_disk(disk: dict, authorized_disks: list[dict] | None = None,
                  destructive_authorized: bool = False) -> DiskDecision:
    """评估单块磁盘是否允许执行擦除与部署。

    disk: {index, model, serial, size_bytes, bus_type}
    authorized_disks: 批次创建时登记的目标磁盘指纹列表（型号+序列号）
    destructive_authorized: 该批次是否已开启破坏性操作授权
    """
    serial = str(disk.get("serial") or "").strip()
    bus_type = str(disk.get("bus_type") or "").strip().upper()
    size_bytes = int(disk.get("size_bytes") or 0)

    if bus_type in USB_BUS_TYPES:
        return DiskDecision(False, "USB 存储设备禁止擦除")

    if not serial:
        return DiskDecision(False, "磁盘序列号为空，无法校验指纹")

    if not destructive_authorized:
        return DiskDecision(False, "该批次未开启破坏性操作授权")

    if authorized_disks:
        # 批次登记了指纹：必须命中其中之一
        match = any(
            str(a.get("serial") or "").strip().upper() == serial.upper()
            for a in authorized_disks
        )
        if not match:
            return DiskDecision(False,
                                "磁盘指纹与批次授权不一致（可能已换盘），停止部署")
    else:
        # 未登记指纹：仅允许容量达到系统盘阈值且总线类型为内部存储
        if size_bytes < MIN_SYSTEM_DISK_GB * 1024 ** 3:
            return DiskDecision(False, f"磁盘容量 {size_bytes // 1024**3}GB 低于系统盘阈值，"
                                       "且批次未登记指纹，拒绝操作")
        if bus_type and bus_type not in ("SATA", "SAS", "NVME", "RAID", "SCSI", ""):
            return DiskDecision(False, f"未知总线类型 {bus_type}，拒绝操作")

    return DiskDecision(True, "磁盘校验通过")


def sanitize_hostname(hostname: str, fallback_mac: str = "") -> str:
    """Windows 计算机名：≤15 字符，仅字母数字与连字符，须含字母。"""
    cleaned = re.sub(r"[^A-Za-z0-9-]", "", hostname or "").strip("-")
    cleaned = cleaned[:15]
    # 计算机名须含字母（纯数字/连字符非法），不满足则回退 MAC 派生名
    if not cleaned or not any(c.isalpha() for c in cleaned):
        hex_part = re.sub(r"[^0-9A-Fa-f]", "", fallback_mac)[-6:].upper()
        cleaned = f"IK-{hex_part}" if hex_part else "IK-DEPLOY"
    return cleaned


def diskpart_gpt(disk_index: int = 0) -> str:
    """UEFI + GPT 分区脚本（规格书 §7.4）。

    分区布局：EFI 300MB | MSR 16MB | Windows（剩余-缓存）| 缓存卷 8GB（持久，供
    镜像下载，与目标系统卷分离——规格书 §7.2 缓存卷要求）
    """
    return f"""rem iKeDeploy UEFI/GPT 分区脚本（目标磁盘 {disk_index}）
select disk {disk_index}
clean
convert gpt
create partition efi size=300
format quick fs=fat32 label=System
assign letter=S
create partition msr size=16
create partition primary
format quick fs=ntfs label=Windows
assign letter=W
shrink minimum=8192
create partition primary
format quick fs=ntfs label=DeployCache
assign letter=T
"""


def diskpart_mbr(disk_index: int = 0) -> str:
    """Legacy BIOS + MBR 分区脚本（不得复用 GPT 脚本）。"""
    return f"""rem iKeDeploy BIOS/MBR 分区脚本（目标磁盘 {disk_index}）
select disk {disk_index}
clean
create partition primary size=100
format quick fs=ntfs label="System Reserved"
active
assign letter=S
create partition primary
format quick fs=ntfs label=Windows
assign letter=W
shrink minimum=8192
create partition primary
format quick fs=ntfs label=DeployCache
assign letter=T
"""


def diskpart_script(firmware: str, disk_index: int = 0) -> str:
    """按固件类型返回对应分区脚本。"""
    if str(firmware).lower() in ("uefi", "efi"):
        return diskpart_gpt(disk_index)
    return diskpart_mbr(disk_index)
