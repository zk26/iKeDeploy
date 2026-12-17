"""Windows 镜像管理（规格书 §7.1 / Phase 4）。

导入链路：
    选择 ISO / WIM / ESD
      → ISO 自动挂载定位 sources/install.wim(esd)
      → DISM /Get-WimInfo 解析索引与版本
      → 复制到 payload/http/images/{id}/
      → SHA256 校验
      → 登记 images 表（status: importing → ready / error）

导入在后台线程执行（大文件复制可能数分钟），前端轮询状态。
"""

import hashlib
import json
import logging
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

from server.config import PAYLOAD_DIR
from server.db import db, now_ts

log = logging.getLogger("ikedeploy.images")

IMAGES_DIR = PAYLOAD_DIR / "http" / "images"
IMAGES_DIR.mkdir(parents=True, exist_ok=True)

# 后台导入任务互斥：同一时间只允许一个导入，避免磁盘 IO 挤兑
_import_lock = threading.Lock()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_wim_info(dism_output: str) -> list[dict]:
    """解析 DISM /Get-WimInfo /English 输出为索引列表。

    样例字段：Index : 1 / Name : Windows 11 Pro / Version : 10.0.22631.2861
    Architecture : x64。不同版本字段可能缺失，解析时容错。
    """
    indexes = []
    current: dict = {}
    for line in dism_output.splitlines():
        match = re.match(r"^\s*(Index|Name|Version|Architecture|Description)\s*:\s*(.+?)\s*$",
                         line, re.IGNORECASE)
        if not match:
            continue
        key, value = match.group(1).lower(), match.group(2)
        if key == "index":
            if current:
                indexes.append(current)
            current = {"index": int(value)}
        elif current:
            current[key] = value
    if current:
        indexes.append(current)
    return indexes


def _decode_console_output(data: bytes) -> str:
    """解码 DISM 控制台输出：优先 UTF-8，失败回退 GBK（中文 Windows 的 OEM 码页）。"""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("gbk", errors="replace")


def get_wim_info(wim_path: Path) -> list[dict]:
    """调用 DISM 读取 WIM/ESD 索引信息（/English 保证字段可解析）。"""
    result = subprocess.run(
        ["dism.exe", "/Get-WimInfo", f"/WimFile:{wim_path}", "/English"],
        capture_output=True, timeout=120,
    )
    # 中文 Windows 的 DISM 控制台输出为 GBK 编码，UTF-8 误读会产生乱码镜像名
    output = _decode_console_output(result.stdout or b"")
    if result.returncode != 0:
        stderr = _decode_console_output(result.stderr or b"")
        # DISM 错误码 740：未以管理员身份运行
        if "740" in output or "Elevated permissions" in output:
            raise RuntimeError("DISM 读取镜像需要管理员权限，请以管理员身份运行 iKeDeploy")
        raise RuntimeError(f"DISM 读取镜像失败：{output[-500:] or stderr[-500:] or '未知错误'}")
    indexes = parse_wim_info(output)
    if not indexes:
        raise RuntimeError("镜像中未找到任何索引，文件可能已损坏")
    return indexes


def mount_iso(iso_path: Path, retries: int = 3) -> tuple[str, str]:
    """挂载 ISO，返回 (install.wim/esd 路径, 挂载盘符)。

    注意：Mount-DiskImage 在输出重定向（subprocess）环境下偶尔会在挂载完成
    之前返回 Attached=False 的对象（竞态），因此挂载后轮询确认挂载状态，
    失败时自动重试。
    """
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            return _mount_iso_once(iso_path)
        except RuntimeError as exc:
            last_error = exc
            log.warning("ISO 挂载第 %s 次尝试失败：%s", attempt, exc)
            dismount_iso(iso_path)
            time.sleep(1)
    raise RuntimeError(f"ISO 挂载失败（已重试 {retries} 次）：{last_error}")


def _mount_iso_once(iso_path: Path) -> tuple[str, str]:
    """单次挂载尝试，内部轮询确认挂载完成后再定位 install.wim/esd。"""
    # $ErrorActionPreference=Stop 让挂载错误立即抛出；
    # UTF-8 输出编码避免中文路径在重定向输出中变成乱码；
    # 挂载后用 Get-DiskImage 轮询确认 Attached，规避 Mount-DiskImage 竞态；
    # Get-ChildItem 按文件名过滤（-Include 无通配符时不会生效，不能用它）。
    command = (
        "$ErrorActionPreference = 'Stop'; "
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        f"$img = Mount-DiskImage -ImagePath '{iso_path}' -PassThru; "
        "$vol = $null; "
        "for ($i = 0; $i -lt 60; $i++) { "
        f"  $img = Get-DiskImage -ImagePath '{iso_path}'; "
        "  if ($img.Attached) { "
        "    try { $vol = $img | Get-Volume } catch { $vol = $null } "
        "    if ($vol -and $vol.DriveLetter) { break } "
        "  } "
        "  Start-Sleep -Milliseconds 500 "
        "} "
        "if (-not ($vol -and $vol.DriveLetter)) { "
        f"  Dismount-DiskImage -ImagePath '{iso_path}' -ErrorAction SilentlyContinue; "
        "  throw 'ISO 挂载超时或未分配盘符' }; "
        "$root = $vol.DriveLetter + ':'; "
        "$wim = Get-ChildItem \"$root\\sources\" -File -ErrorAction SilentlyContinue | "
        "  Where-Object { $_.Name -ieq 'install.wim' -or $_.Name -ieq 'install.esd' } | "
        "  Select-Object -First 1; "
        "if (-not $wim) { "
        f"  Dismount-DiskImage -ImagePath '{iso_path}' -ErrorAction SilentlyContinue; "
        "  throw 'ISO 中未找到 sources/install.wim 或 install.esd' }; "
        "Write-Output ($wim.FullName + '|' + $vol.DriveLetter)"
    )
    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode != 0:
        detail = (result.stderr or "").strip() or (result.stdout or "").strip()
        raise RuntimeError(f"{detail[-500:] or '未知错误'}")
    wim_path, drive = result.stdout.strip().rsplit("|", 1)
    return wim_path, drive


def dismount_iso(iso_path: Path) -> None:
    subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         f"Dismount-DiskImage -ImagePath '{iso_path}' -ErrorAction SilentlyContinue"],
        capture_output=True, timeout=60,
    )


def start_import(source_path: str, image_index: int = 0) -> dict:
    """登记导入任务并后台执行，立即返回镜像记录。"""
    source = Path(source_path)
    if not source.is_file():
        raise ValueError(f"源文件不存在: {source_path}")
    suffix = source.suffix.lower()
    if suffix not in (".iso", ".wim", ".esd"):
        raise ValueError("仅支持 .iso / .wim / .esd 文件")
    if not _import_lock.acquire(blocking=False):
        raise ValueError("已有镜像导入任务进行中，请等待完成")

    image_id = uuid.uuid4().hex[:12]
    record = {
        "id": image_id,
        "name": source.stem,
        "source_type": suffix.lstrip("."),
        "source_path": str(source),
        "image_index": image_index,
        "status": "importing",
    }
    db.execute(
        """INSERT INTO images (id, name, source_type, source_path, image_index,
               status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (image_id, record["name"], record["source_type"], record["source_path"],
         image_index, "importing", now_ts()),
    )
    db.audit("admin", "image_import", target=image_id, detail={"source": str(source)})

    thread = threading.Thread(target=_import_worker, args=(image_id, source, image_index),
                              daemon=True)
    thread.start()
    return get_image(image_id)


def _import_worker(image_id: str, source: Path, image_index: int) -> None:
    iso_mounted = False
    try:
        if source.suffix.lower() == ".iso":
            wim_path, _ = mount_iso(source)
            iso_mounted = True
            wim_source = Path(wim_path)
        else:
            wim_source = source

        indexes = get_wim_info(wim_source)
        selected = next((i for i in indexes if i["index"] == image_index), None) \
            if image_index else indexes[0]
        if not selected:
            raise RuntimeError(f"指定的索引 {image_index} 不存在")

        target_dir = IMAGES_DIR / image_id
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / wim_source.name
        log.info("复制镜像 %s → %s", wim_source, target)
        shutil.copyfile(wim_source, target)

        digest = sha256_file(target)
        db.execute(
            """UPDATE images SET name = ?, version = ?, architecture = ?,
                   install_path = ?, sha256 = ?, image_index = ?, image_name = ?,
                   size = ?, status = 'ready' WHERE id = ?""",
            (selected.get("name", source.stem), selected.get("version", ""),
             selected.get("architecture", ""), str(target), digest,
             selected["index"], selected.get("name", ""),
             target.stat().st_size, image_id),
        )
        log.info("镜像 %s 导入完成 sha256=%s", image_id, digest)
    except Exception as exc:
        log.error("镜像 %s 导入失败: %s", image_id, exc)
        db.execute("UPDATE images SET status = ? WHERE id = ?",
                   (f"error: {exc}"[:200], image_id))
    finally:
        if iso_mounted:
            dismount_iso(source)
        _import_lock.release()


def get_image(image_id: str) -> dict | None:
    return db.query_one("SELECT * FROM images WHERE id = ?", (image_id,))


def list_images() -> list[dict]:
    return db.query("SELECT * FROM images ORDER BY created_at DESC")


def verify_image(image_id: str) -> dict:
    """重新计算 SHA256 并与登记值比对。"""
    image = get_image(image_id)
    if not image:
        raise ValueError("镜像不存在")
    if image["status"] != "ready":
        raise ValueError("仅 ready 状态的镜像可校验")
    path = Path(image["install_path"])
    if not path.is_file():
        raise ValueError("镜像文件已被移动或删除")
    actual = sha256_file(path)
    ok = actual == image["sha256"]
    db.audit("admin", "image_verify", target=image_id, detail={"ok": ok})
    return {"id": image_id, "ok": ok, "expected": image["sha256"], "actual": actual}


def delete_image(image_id: str) -> None:
    image = get_image(image_id)
    if not image:
        raise ValueError("镜像不存在")
    if image["install_path"]:
        target = Path(image["install_path"])
        # 只允许删除本镜像专属目录内的文件，防止误删任意路径
        expected_dir = (IMAGES_DIR / image_id).resolve()
        if str(target.resolve()).startswith(str(expected_dir)):
            shutil.rmtree(expected_dir, ignore_errors=True)
    db.execute("DELETE FROM images WHERE id = ?", (image_id,))
    db.audit("admin", "image_delete", target=image_id)
