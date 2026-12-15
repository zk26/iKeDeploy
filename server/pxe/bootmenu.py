"""动态引导菜单（规格书 §6.3）。

引导决策：
- 客户端属于「运行中批次」的白名单 → 进入 WinPE 部署链
- 否则 → 直接从本地硬盘启动，绝不误入装机流程
- 已运行 iPXE 的客户端通过 HTTP 拉取本脚本，天然避免 TFTP 循环
"""

import logging

from server.config import SERVER_CONFIG
from server.db import db

log = logging.getLogger("ikedeploy.pxe.bootmenu")

# 静态 bootstrap：iPXE 从 TFTP 拿到后，带自身 MAC/UUID 请求 HTTP 动态脚本
STATIC_BOOTSTRAP = """#!ipxe
# iKeDeploy PXE 引导入口（由 TFTP 分发）
dhcp
chain http://{server}:{port}/api/v1/boot/script?mac=${{net0/mac}}&uuid=${{uuid}}&arch=${{arch}} || goto local_boot

:local_boot
sanboot --no-describe --drive 0x80 || exit
"""

# 非批次设备：直接引导本地硬盘
LOCAL_BOOT_SCRIPT = """#!ipxe
# 该设备不在装机批次中，引导本地硬盘
sanboot --no-describe --drive 0x80 || exit
"""


def static_bootstrap() -> bytes:
    """TFTP 分发的静态 bootstrap.ipxe 内容。"""
    server_ip = SERVER_CONFIG.get("server_ip") or "127.0.0.1"
    return STATIC_BOOTSTRAP.format(server=server_ip, port=SERVER_CONFIG["port"]).encode()


def normalize_mac(mac: str) -> str:
    """统一 MAC 格式为大写冒号分隔（iPXE 传 aa:bb:cc，DHCP 也可能 AA-BB-CC）。"""
    cleaned = mac.strip().replace("-", ":").replace(".", "").upper()
    if ":" not in cleaned and len(cleaned) == 12:
        cleaned = ":".join(cleaned[i:i + 2] for i in range(0, 12, 2))
    return cleaned


def find_active_job(mac: str, uuid: str = "") -> dict | None:
    """查询设备是否处于运行中批次的目标白名单内。

    匹配优先级：MAC 精确匹配 → SMBIOS UUID 匹配。
    仅 status='running' 的批次会触发装机（pending/paused 均不触发）。
    """
    mac = normalize_mac(mac)
    if not mac and not uuid:
        return None

    machines = []
    if mac:
        machines = db.query("SELECT id FROM machines WHERE mac = ?", (mac,))
    if not machines and uuid:
        machines = db.query("SELECT id FROM machines WHERE smbios_uuid = ?", (uuid,))
    if not machines:
        return None

    machine_id = machines[0]["id"]
    return db.query_one(
        """SELECT j.id, j.name, j.image_id, j.apply_mode, jm.status AS machine_status
           FROM jobs j
           JOIN job_machines jm ON jm.job_id = j.id
           WHERE j.status = 'running' AND jm.machine_id = ?
           ORDER BY j.created_at DESC LIMIT 1""",
        (machine_id,),
    )


def render_boot_script(mac: str, uuid: str = "", arch: str = "") -> str:
    """生成 iPXE 动态引导脚本（HTTP /api/v1/boot/script 的响应体）。"""
    job = find_active_job(mac, uuid)
    if not job:
        log.info("设备 mac=%s 不在活动批次，引导本地硬盘", mac)
        return LOCAL_BOOT_SCRIPT

    server_ip = SERVER_CONFIG.get("server_ip") or "127.0.0.1"
    base = f"http://{server_ip}:{SERVER_CONFIG['port']}"
    log.info("设备 mac=%s 命中批次 %s，进入 WinPE 部署链", mac, job["id"])
    # wimboot 引导文件由 Phase 3 提供；此处生成完整引导链
    return f"""#!ipxe
# 设备已授权进入装机批次 {job['name']}（{job['id']}）
set base {base}
kernel ${{base}}/boot/wimboot
initrd ${{base}}/boot/bootmgr
initrd ${{base}}/boot/bcd
initrd ${{base}}/boot/boot.sdi
initrd ${{base}}/boot/boot.wim
boot
"""
