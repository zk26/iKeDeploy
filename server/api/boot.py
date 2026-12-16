"""引导文件 HTTP 服务（规格书 §6.2 / Phase 3）。

TFTP 只传 iPXE 与 bootstrap；wimboot / boot.wim 等文件全部走 HTTP：
- 白名单映射，杜绝任意文件读取
- 支持单区间 Range（断点续传）
- 文件清单接口带 SHA256（供部署端校验完整性）
"""

import hashlib
import logging
import re
import shutil
import tarfile
import tempfile
import threading
import urllib.request
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from server.config import PAYLOAD_DIR
from server.db import db

log = logging.getLogger("ikedeploy.api.boot")
router = APIRouter()

BOOT_DIR = PAYLOAD_DIR / "http" / "boot"
BOOT_DIR.mkdir(parents=True, exist_ok=True)
TFTP_DIR = PAYLOAD_DIR / "tftp"

# URL 文件名 → 磁盘文件名（bootmenu 生成的引导链与之一一对应）
BOOT_FILES = {
    "wimboot": "wimboot",
    "bootmgr": "bootmgr.exe",
    "bcd": "BCD",
    "boot.sdi": "boot.sdi",
    "boot.wim": "boot.wim",
}

# 在线下载目录（规格书：能下载的提供下载，不能下载的说明来源）
# 源顺序：GitHub 直连 → 国内加速代理（复用自动更新的节点思想）
_PROXIES = ["https://ghfast.top/", "https://gh-proxy.com/"]

_BOOTFILE_CATALOG = {
    "undionly.kpxe": {
        "scope": "tftp", "kind": "download",
        "label": "iPXE Legacy 引导（BIOS）",
        "urls": [
            "https://github.com/ipxe/ipxe/releases/download/v2.0.0/ipxeboot.tar.gz",
        ],
        "extract": "ipxeboot/undionly.kpxe",
    },
    "ipxe.efi": {
        "scope": "tftp", "kind": "download",
        "label": "iPXE UEFI x86-64",
        "urls": [
            "https://github.com/ipxe/ipxe/releases/download/v2.0.0/ipxeboot.tar.gz",
        ],
        "extract": "ipxeboot/ipxe.efi",
    },
    "ipxe32.efi": {
        "scope": "tftp", "kind": "download",
        "label": "iPXE UEFI IA32",
        "urls": [
            "https://github.com/ipxe/ipxe/releases/download/v2.0.0/ipxeboot.tar.gz",
        ],
        "extract": "ipxeboot/i386/ipxe.efi",
    },
    "wimboot": {
        "scope": "http", "kind": "download",
        "label": "wimboot 加载器",
        "urls": [
            "https://github.com/ipxe/wimboot/releases/download/v2.9.0/wimboot",
        ],
        "extract": None,
    },
    "bootmgr": {"scope": "http", "kind": "build",
                "label": "Windows 启动管理器（WinPE 构建）"},
    "bcd": {"scope": "http", "kind": "build", "label": "BCD 引导配置（WinPE 构建）"},
    "boot.sdi": {"scope": "http", "kind": "build", "label": "RAM 磁盘驱动（WinPE 构建）"},
    "boot.wim": {"scope": "http", "kind": "build", "label": "WinPE 启动镜像（WinPE 构建）"},
    "bootstrap.ipxe": {"scope": "tftp", "kind": "builtin", "label": "内置动态生成"},
}


def _candidate_urls(base_url: str) -> list[str]:
    """GitHub 直连 + 加速代理候选列表。"""
    urls = [base_url]
    urls.extend(proxy + base_url for proxy in _PROXIES)
    return urls


def _fetch(url: str, target: Path, timeout: int = 120,
           progress: "callable | None" = None) -> None:
    """下载到文件；progress(done_bytes, total_bytes) 用于前端按钮进度。"""
    request = urllib.request.Request(url, headers={"User-Agent": "iKeDeploy/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response, \
            target.open("wb") as stream:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = response.read(262144)
            if not chunk:
                break
            stream.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)


def _looks_valid(path: Path) -> bool:
    """基本校验：非 HTML 错误页且大小合理。"""
    if path.stat().st_size < 4096:
        return False
    head = path.read_bytes()[:2]
    if head.startswith(b"<"):
        return False
    return True


# 引导文件后台下载任务状态（前端轮询 /boot/download-status 显示按钮进度）
_dl_lock = threading.Lock()
_dl_state = {"name": None, "state": "idle", "percent": None,
             "downloaded": 0, "detail": "", "error": ""}


def _download_job(name: str, entry: dict, target_dir: Path) -> None:
    """后台下载线程：多源多代理尝试，进度写入 _dl_state。"""
    target = target_dir / name
    tmp_dir = Path(tempfile.mkdtemp(prefix="ikedeploy-dl-"))
    tried = []

    def report(done: int, total: int) -> None:
        with _dl_lock:
            _dl_state["percent"] = int(done / total * 100) if total else None
            _dl_state["downloaded"] = done

    try:
        for base_url in entry["urls"]:
            for url in _candidate_urls(base_url):
                try:
                    archive = tmp_dir / ("archive-" + url.split("/")[-1].split("?")[0])
                    log.warning("下载引导文件 %s ← %s", name, url)
                    with _dl_lock:
                        _dl_state["detail"] = url
                        _dl_state["percent"] = None
                    _fetch(url, archive, progress=report)
                    if not _looks_valid(archive):
                        raise ValueError("下载内容无效（可能是错误页）")
                    if entry["extract"]:
                        # tar.gz：解包提取对应文件
                        with tarfile.open(archive, "r:gz") as tar:
                            member = tar.getmember(entry["extract"])
                            source = tar.extractfile(member)
                            if source is None:
                                raise ValueError(f"压缩包内无 {entry['extract']}")
                            target.write_bytes(source.read())
                    else:
                        shutil.copyfile(archive, target)
                    if not _looks_valid(target):
                        raise ValueError("提取结果无效")
                    size = target.stat().st_size
                    db.audit("admin", "bootfile_download", target=name,
                             detail={"url": url, "size": size})
                    with _dl_lock:
                        _dl_state.update({"state": "done", "percent": 100,
                                          "detail": f"{url}（{size // 1024} KB）"})
                    return
                except Exception as exc:
                    tried.append(f"{url}: {exc}")
                    log.warning("下载失败 %s ← %s → %s", name, url, exc)
        with _dl_lock:
            _dl_state.update({
                "state": "error",
                "error": "所有下载源均失败，请检查网络后重试，或手动下载后放到 " +
                         str(target_dir) + "；尝试记录：" + "；".join(tried[:3])})
    except Exception as exc:  # 线程兜底，避免状态卡在下载中
        with _dl_lock:
            _dl_state.update({"state": "error", "error": str(exc)})
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


@router.post("/api/v1/boot/download/{name}")
def download_bootfile(name: str) -> dict:
    """在线下载引导文件（iPXE 三件 + wimboot），后台任务，进度轮询 download-status。"""
    entry = _BOOTFILE_CATALOG.get(name)
    if not entry or entry["kind"] != "download":
        raise HTTPException(
            status_code=400,
            detail="该文件不支持在线下载" + (
                f"（{entry['label']}），请运行 scripts/build_winpe.ps1 生成"
                if entry and entry["kind"] == "build" else ""))
    target_dir = (TFTP_DIR if entry["scope"] == "tftp" else BOOT_DIR)
    target_dir.mkdir(parents=True, exist_ok=True)
    with _dl_lock:
        if _dl_state["state"] == "downloading":
            raise HTTPException(
                status_code=409,
                detail=f"已有下载任务进行中（{_dl_state['name']}），请等待完成后再试")
        _dl_state.update({"name": name, "state": "downloading", "percent": None,
                          "downloaded": 0, "detail": "", "error": ""})
    threading.Thread(target=_download_job, args=(name, entry, target_dir),
                     daemon=True, name="bootfile-download").start()
    return {"ok": True, "started": True, "name": name}


@router.get("/api/v1/boot/download-status")
def download_status() -> dict:
    """当前下载任务进度（前端 1 秒轮询，按钮显示 下载中 xx%）。"""
    with _dl_lock:
        return dict(_dl_state)


@router.get("/api/v1/boot/catalog")
def boot_catalog() -> dict:
    """引导文件目录：期望清单 + 来源标记（download/build/builtin）。"""
    items = []
    for name, entry in _BOOTFILE_CATALOG.items():
        if entry["kind"] == "builtin":
            # bootstrap.ipxe 由 TFTP 动态生成，磁盘上不落盘，视为始终就绪
            items.append({"name": name, "scope": entry["scope"], "kind": entry["kind"],
                          "label": entry["label"], "exists": True, "size": 0})
            continue
        base = TFTP_DIR if entry["scope"] == "tftp" else BOOT_DIR
        path = base / name
        items.append({
            "name": name, "scope": entry["scope"], "kind": entry["kind"],
            "label": entry["label"], "exists": path.is_file(),
            "size": path.stat().st_size if path.is_file() else 0,
        })
    return {"files": items}


@router.get("/api/v1/boot/winpe/auto-status")
def winpe_auto_status() -> dict:
    """一键部署 WinPE 引导文件的当前进度（前端轮询）。"""
    from server.deploy import winpe_auto
    return winpe_auto.status()


@router.post("/api/v1/boot/winpe/auto-deploy")
def winpe_auto_deploy() -> dict:
    """一键部署：ADK 检测/静默安装 + 自动构建 boot.wim 等引导文件。"""
    from server.deploy import winpe_auto
    try:
        return winpe_auto.start()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


_RANGE_RE = re.compile(r"bytes=(\d+)-(\d*)")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@router.get("/api/v1/boot/files")
def boot_files() -> dict:
    """引导文件清单：存在性、大小、SHA256（缺失文件 sha256 为空）。"""
    files = []
    for url_name, disk_name in BOOT_FILES.items():
        path = BOOT_DIR / disk_name
        exists = path.is_file()
        files.append({
            "name": url_name,
            "disk_name": disk_name,
            "exists": exists,
            "size": path.stat().st_size if exists else 0,
            "sha256": _sha256(path) if exists else "",
        })
    return {"directory": str(BOOT_DIR), "files": files}


@router.get("/api/v1/boot/tftp-files")
def tftp_files() -> dict:
    """TFTP 引导文件清单（iPXE 二进制，Phase 3 由用户放入）。"""
    tftp_dir = PAYLOAD_DIR / "tftp"
    tftp_dir.mkdir(parents=True, exist_ok=True)
    files = []
    for name in ("undionly.kpxe", "ipxe.efi", "ipxe32.efi"):
        path = tftp_dir / name
        exists = path.is_file()
        files.append({
            "name": name,
            "exists": exists,
            "size": path.stat().st_size if exists else 0,
            "sha256": _sha256(path) if exists else "",
        })
    return {"directory": str(tftp_dir), "files": files}


@router.get("/boot/{filename}")
def download_boot_file(filename: str, request: Request):
    """下载引导文件，支持 Range: bytes=start-end 单区间。"""
    disk_name = BOOT_FILES.get(filename)
    if not disk_name:
        return JSONResponse({"detail": "未知的引导文件"}, status_code=404)
    path = (BOOT_DIR / disk_name).resolve()
    # 双重防护：白名单之外即使构造路径也无法命中；此处再确认未逃逸目录
    if not str(path).startswith(str(BOOT_DIR.resolve())) or not path.is_file():
        return JSONResponse({"detail": "引导文件不存在，请先运行 WinPE 构建脚本"}, status_code=404)

    file_size = path.stat().st_size
    range_header = request.headers.get("range", "")
    match = _RANGE_RE.fullmatch(range_header.strip()) if range_header else None

    if not match:
        return StreamingResponse(
            _iter_file(path, 0, file_size),
            media_type="application/octet-stream",
            headers={"Content-Length": str(file_size), "Accept-Ranges": "bytes"},
        )

    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) else file_size - 1
    end = min(end, file_size - 1)
    if start > end or start >= file_size:
        return JSONResponse({"detail": "Range 超出文件范围"}, status_code=416,
                            headers={"Content-Range": f"bytes */{file_size}"})
    length = end - start + 1
    return StreamingResponse(
        _iter_file(path, start, length),
        status_code=206,
        media_type="application/octet-stream",
        headers={
            "Content-Length": str(length),
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
        },
    )


def _iter_file(path: Path, offset: int, length: int, chunk_size: int = 1024 * 256):
    """按偏移与长度流式读取文件切片。"""
    with path.open("rb") as stream:
        stream.seek(offset)
        remaining = length
        while remaining > 0:
            chunk = stream.read(min(chunk_size, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
