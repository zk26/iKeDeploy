"""驱动包管理（规格书 §9）。

导入链路：
    zip / 7z / 目录
      → 解压或复制到 payload/http/drivers/{id}/
      → 扫描全部 .inf，解析安装行提取硬件 ID（PCI\VEN_ / USB\VID_ / ACPI\ / *PNP）
      → 登记 driver_packs + pack_hwids
      → SHA256

匹配规则（规格书 §9.5，按优先级）：
    1. 精确 hwid 命中（机器采集的硬件 ID 与 pack_hwids 交集）
    2. 主板映射（board_vendor + board_product → pack，approved 优先）
"""

import hashlib
import logging
import re
import shutil
import subprocess
import uuid
import zipfile
from pathlib import Path

from server.config import PAYLOAD_DIR
from server.db import db, utcnow

log = logging.getLogger("ikedeploy.drivers")

DRIVERS_DIR = PAYLOAD_DIR / "http" / "drivers"
DRIVERS_DIR.mkdir(parents=True, exist_ok=True)

# 硬件 ID 形态：PCI\VEN_xxxx&DEV_xxxx、USB\VID_xxxx&PID_xxxx、ACPI\xxxx、*PNPxxxx
HWID_RE = re.compile(
    r"^(PCI\\VEN_[0-9A-Fa-f]{4}(?:&DEV_[0-9A-Fa-f]{4})?|"
    r"USB\\VID_[0-9A-Fa-f]{4}(?:&PID_[0-9A-Fa-f]{4})?|"
    r"ACPI\\[A-Za-z0-9]{3,}|"
    r"\*[A-Za-z]{4,8})$")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_inf_hwids(inf_path: Path) -> list[str]:
    """解析单个 INF 的安装行，返回去重后的硬件 ID 列表。

    INF 结构（简化处理，覆盖主流驱动）：
        [Manufacturer]
        %Mfg%=Models, NTamd64
        [Models.NTamd64]
        %DeviceDesc% = Install, PCI\VEN_10EC&DEV_8168
        [Strings]
        DeviceDesc = "Realtek Gigabit Ethernet"
    """
    hwids: list[str] = []
    section: str = ""
    strings: dict[str, str] = {}
    for raw_line in inf_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.split(";")[0].strip()  # 去注释
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].lower()
            continue
        if section == "strings":
            match = re.match(r"^%?([\w.%\-]+)%?\s*=\s*(.+)$", line)
            if match:
                strings[match.group(1).lower()] = match.group(2).strip().strip('"')
            continue
        if not section or section in ("manufacturer", "strings"):
            continue
        # 模型安装行：%Desc% = InstallSection, HWID1[, HWID2...]
        # parts[0] 是 "描述 = 安装节"，硬件 ID 自 parts[1] 起
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2 or "=" not in parts[0]:
            continue
        for token in parts[1:]:
            token = token.strip()
            if HWID_RE.match(token):
                hwids.append(token.upper())
    return sorted(set(hwids))


def scan_pack_inf(pack_dir: Path) -> dict[str, list[str]]:
    """递归扫描驱动包目录内全部 INF → {inf 相对路径: hwids}。"""
    result = {}
    for inf in pack_dir.rglob("*.inf"):
        try:
            hwids = parse_inf_hwids(inf)
        except OSError as exc:
            log.warning("INF 读取失败 %s: %s", inf, exc)
            continue
        if hwids:
            result[str(inf.relative_to(pack_dir)).replace("\\", "/")] = hwids
    return result


def _extract_archive(source: Path, target_dir: Path) -> None:
    suffix = source.suffix.lower()
    if suffix == ".zip":
        with zipfile.ZipFile(source) as archive:
            archive.extractall(target_dir)
    elif suffix == ".7z":
        seven_zip = shutil.which("7z") or shutil.which("7za")
        if not seven_zip:
            raise ValueError("未找到 7z.exe，请安装 7-Zip 或改用 zip 包")
        result = subprocess.run([seven_zip, "x", str(source), f"-o{target_dir}", "-y"],
                                capture_output=True, text=True, timeout=600)
        if result.returncode != 0:
            raise ValueError(f"7z 解压失败：{result.stderr[-300:]}")
    else:
        raise ValueError("仅支持 .zip / .7z 压缩包或目录导入")


def start_import(source_path: str, name: str = "") -> dict:
    """登记驱动包并同步导入（驱动包通常远小于系统镜像）。"""
    source = Path(source_path)
    if not source.exists():
        raise ValueError(f"源路径不存在: {source_path}")

    pack_id = uuid.uuid4().hex[:12]
    target_dir = DRIVERS_DIR / pack_id
    target_dir.mkdir(parents=True, exist_ok=True)

    try:
        if source.is_dir():
            shutil.copytree(source, target_dir, dirs_exist_ok=True)
        else:
            _extract_archive(source, target_dir)

        inf_map = scan_pack_inf(target_dir)
        if not inf_map:
            raise ValueError("驱动包内未找到含硬件 ID 的 INF 文件")

        total_hwids = set()
        for hwids in inf_map.values():
            total_hwids.update(hwids)

        pack_name = name or source.stem
        digest = sha256_file(source) if source.is_file() else ""
        db.execute(
            """INSERT INTO driver_packs (id, name, source, local_path, sha256,
                   inf_count, hwid_count, size, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ready', ?)""",
            (pack_id, pack_name, str(source), str(target_dir), digest,
             len(inf_map), len(total_hwids),
             sum(f.stat().st_size for f in target_dir.rglob("*") if f.is_file()),
             utcnow()))
        db.execute_many([
            ("INSERT OR REPLACE INTO pack_hwids (pack_id, hwid, inf_name) VALUES (?, ?, ?)",
             (pack_id, hwid, inf_name))
            for inf_name, hwids in inf_map.items() for hwid in hwids
        ])
        db.audit("admin", "driver_import", target=pack_id,
                 detail={"name": pack_name, "infs": len(inf_map),
                         "hwids": len(total_hwids)})
    except Exception:
        shutil.rmtree(target_dir, ignore_errors=True)
        raise
    return get_pack(pack_id)


def get_pack(pack_id: str) -> dict | None:
    return db.query_one("SELECT * FROM driver_packs WHERE id = ?", (pack_id,))


def list_packs() -> list[dict]:
    return db.query("SELECT * FROM driver_packs ORDER BY created_at DESC")


def pack_hwids(pack_id: str) -> list[dict]:
    return db.query(
        "SELECT hwid, inf_name FROM pack_hwids WHERE pack_id = ? ORDER BY hwid",
        (pack_id,))


def delete_pack(pack_id: str) -> None:
    pack = get_pack(pack_id)
    if not pack:
        raise ValueError("驱动包不存在")
    if pack["local_path"]:
        target = Path(pack["local_path"]).resolve()
        if str(target).startswith(str(DRIVERS_DIR.resolve())):
            shutil.rmtree(target, ignore_errors=True)
    db.execute("DELETE FROM driver_packs WHERE id = ?", (pack_id,))
    db.execute("DELETE FROM pack_hwids WHERE pack_id = ?", (pack_id,))
    db.audit("admin", "driver_delete", target=pack_id)


# ---------- 主板映射与匹配 ----------

def set_board_mapping(board_vendor: str, board_product: str, pack_id: str,
                      priority: int = 100, approved: bool = True) -> None:
    if not get_pack(pack_id):
        raise ValueError("驱动包不存在")
    db.execute(
        """INSERT OR REPLACE INTO board_driver_map
               (board_vendor, board_product, pack_id, priority, auto_suggested,
                approved, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (board_vendor.strip(), board_product.strip(), pack_id, priority,
         0, 1 if approved else 0, utcnow()))


def list_board_mappings() -> list[dict]:
    return db.query("""
        SELECT m.*, p.name AS pack_name
        FROM board_driver_map m LEFT JOIN driver_packs p ON p.id = m.pack_id
        ORDER BY m.board_vendor, m.board_product, m.priority""")


def delete_board_mapping(board_vendor: str, board_product: str, pack_id: str) -> None:
    db.execute(
        "DELETE FROM board_driver_map WHERE board_vendor = ? AND board_product = ? "
        "AND pack_id = ?", (board_vendor, board_product, pack_id))


def match_packs(machine: dict) -> list[dict]:
    """按规格书 §9.5 优先级匹配驱动包，返回推荐列表。

    返回项：{pack_id, pack_name, reason, priority}
    reason: exact_hwid（精确命中）| board_map（主板映射）
    """
    import json
    hwids = {h.upper() for h in json.loads(machine.get("hwids_json") or "[]")}
    matched: dict[str, dict] = {}

    # 1. 精确 hwid
    if hwids:
        for row in db.query(
                "SELECT DISTINCT pack_id FROM pack_hwids WHERE hwid IN "
                f"({','.join('?' * len(hwids))})", tuple(hwids)):
            pack = get_pack(row["pack_id"])
            if pack and pack["status"] == "ready":
                matched[pack["id"]] = {"pack_id": pack["id"], "pack_name": pack["name"],
                                       "reason": "exact_hwid", "priority": 10}

    # 2. 主板映射（approved 的优先级更高，exact 已命中的不降级）
    for row in db.query(
            "SELECT * FROM board_driver_map WHERE board_vendor = ? AND board_product = ?",
            (machine.get("board_vendor") or "", machine.get("board_product") or "")):
        if row["pack_id"] in matched:
            continue
        pack = get_pack(row["pack_id"])
        if pack and pack["status"] == "ready":
            matched[pack["id"]] = {
                "pack_id": pack["id"], "pack_name": pack["name"],
                "reason": "board_map" if row["approved"] else "board_map_unapproved",
                "priority": row["priority"]}

    return sorted(matched.values(), key=lambda m: m["priority"])
