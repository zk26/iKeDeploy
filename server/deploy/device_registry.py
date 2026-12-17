"""设备登记核心：PXE 应答自动登记与快速装机共用。

发现即入库：范围内的机器发起 PXE 引导请求时自动登记进设备管理，
默认主机名 = PC- + MAC 后 4 位（如 PC-A1B2），重复登记幂等。
"""

import uuid

from server.db import db, now_ts
from server.pxe import bootmenu


def default_hostname(mac: str) -> str:
    return "PC-" + mac.replace(":", "")[-4:].upper()


def ensure_machine(mac_raw: str, ip: str = "", actor: str = "system") -> dict:
    """按 MAC 登记设备（不存在才创建）；返回 {"machine": 行, "created": 是否新建}。

    MAC 无效抛 ValueError（中文提示）。
    """
    mac = bootmenu.normalize_mac(mac_raw)
    hex_only = mac.replace(":", "")
    if len(mac) != 17 or not all(c in "0123456789ABCDEF" for c in hex_only):
        raise ValueError(f"MAC 地址无效: {mac_raw}")
    existing = db.query_one("SELECT * FROM machines WHERE mac = ?", (mac,))
    if existing:
        return {"machine": existing, "created": False}
    machine_id = uuid.uuid4().hex[:12]
    db.execute(
        """INSERT INTO machines (id, mac, hostname, stage, created_at, updated_at)
           VALUES (?, ?, ?, 'registered', ?, ?)""",
        (machine_id, mac, default_hostname(mac), now_ts(), now_ts()))
    db.audit(actor, "machine_register", target=machine_id,
             detail={"mac": mac, "ip": ip or None})
    machine = db.query_one("SELECT * FROM machines WHERE id = ?", (machine_id,))
    return {"machine": machine, "created": True}
