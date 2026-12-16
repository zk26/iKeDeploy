"""WinPE 引导文件一键部署（ADK 检测 → 静默安装 → 自动构建）。

链路：检测 ADK 是否就绪
      → 缺失则下载 adksetup.exe / adkwinpesetup.exe（微软官方 fwlink 直链）
      → 静默安装（服务端以管理员运行时免 UAC；否则弹一次 UAC）
      → 自动运行 build_winpe.ps1 生成 boot.wim 等引导文件
      → 引导清单全部就绪

说明：WinPE 文件受微软授权限制，不能随安装包分发，只能在本机构建；
本模块把整条链路自动化，用户在 PXE 页点一个按钮即可完成。
后台线程执行，前端轮询状态。
"""

import ctypes
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from server.config import LOG_DIR, SERVER_CONFIG
from server.db import db

log = logging.getLogger("ikedeploy.deploy.winpe_auto")

# 微软官方直链（ADK 与 WinPE 加载项），fwlink 会重定向到最新版本
ADK_SETUP_URL = "https://go.microsoft.com/fwlink/?linkid=2289980"
WINPE_SETUP_URL = "https://go.microsoft.com/fwlink/?linkid=2289981"

# 安装器成功退出码：0 正常；3010/1641 表示"成功但需重启"（不应视为失败）
INSTALL_OK_CODES = {0, 3010, 1641}

# 期望生成的引导文件（build_winpe.ps1 产物）
BUILD_PRODUCTS = ["boot.wim", "boot.sdi", "BCD", "bootmgr.exe"]

_state = {
    "stage": "idle",     # idle / download / install / build / done / error
    "message": "",
    "error": "",
    "updated_at": "",
}
_lock = threading.RLock()  # 可重入：start() 持锁时会调用 _set_stage()
_thread: threading.Thread | None = None


def is_admin() -> bool:
    """当前进程是否管理员权限。"""
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def copype_path() -> Path | None:
    """定位 ADK 的 copype.cmd，存在即认为 ADK + WinPE 加载项就绪。"""
    program_files = Path(os.environ.get("ProgramFiles(x86)",
                                        r"C:\Program Files (x86)"))
    path = (program_files / "Windows Kits" / "10" /
            "Assessment and Deployment Kit" /
            "Windows Preinstallation Environment" / "copype.cmd")
    return path if path.is_file() else None


def _scripts_dir() -> Path:
    """build_winpe.ps1 所在目录：打包模式 resources/scripts，开发模式项目 scripts。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "scripts"
    return Path(__file__).resolve().parent.parent.parent / "scripts"


def status() -> dict:
    return dict(_state)


def _set_stage(stage: str, message: str = "", error: str = "") -> None:
    with _lock:
        _state["stage"] = stage
        _state["message"] = message
        _state["error"] = error
        _state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")


def _download(url: str, target: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "iKeDeploy/0.1"})
    with urllib.request.urlopen(request, timeout=120) as response, \
            target.open("wb") as stream:
        shutil.copyfileobj(response, stream)


def _install_ok(code: int) -> bool:
    """安装器退出码是否视为成功（含"成功但需重启"的 3010/1641）。"""
    return code in INSTALL_OK_CODES


def _run_elevated(command: list[str], log_file: Path | None = None) -> int:
    """静默运行安装器：管理员进程直接跑；否则弹一次 UAC。"""
    if is_admin():
        result = subprocess.run(command, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=3600)
        return result.returncode
    # 非管理员（开发模式）：通过 PowerShell Start-Process 触发 UAC 提权
    powershell = (
        "$p = Start-Process -FilePath '%s' -ArgumentList '%s' "
        "-Verb RunAs -Wait -PassThru; exit $p.ExitCode"
    ) % (command[0], " ".join(command[1:]))
    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command", powershell],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=3600)
    return result.returncode


def _auto_download_bootfiles() -> list[str]:
    """下载缺失的可在线获取引导文件（iPXE/wimboot），返回失败的文件名。"""
    from server.api.boot import BOOT_DIR, TFTP_DIR, _BOOTFILE_CATALOG, download_bootfile
    failed = []
    for name, entry in _BOOTFILE_CATALOG.items():
        if entry["kind"] != "download":
            continue
        base = TFTP_DIR if entry["scope"] == "tftp" else BOOT_DIR
        if (base / name).is_file():
            continue
        _set_stage("download", f"自动下载引导文件：{entry['label']}…")
        try:
            download_bootfile(name)
            log.info("自动下载引导文件成功：%s", name)
        except Exception as exc:
            # 单个文件失败不中断整链（GitHub 被墙等），提示用户手动补
            log.warning("自动下载引导文件 %s 失败：%s", name, exc)
            failed.append(name)
    return failed


def _worker() -> None:
    """后台执行：下载安装器 → 静默安装 → 自动构建。"""
    try:
        from server.api.boot import BOOT_DIR

        if copype_path():
            _set_stage("install", "ADK 已安装，跳过安装步骤")
        else:
            _set_stage("download", "正在下载 ADK 安装器（微软官方直链）…")
            tmp_dir = Path(tempfile.mkdtemp(prefix="ikedeploy-adk-"))
            adk_setup = tmp_dir / "adksetup.exe"
            winpe_setup = tmp_dir / "adkwinpesetup.exe"
            _download(ADK_SETUP_URL, adk_setup)
            _download(WINPE_SETUP_URL, winpe_setup)
            if adk_setup.stat().st_size < 1024 * 512:
                raise RuntimeError("ADK 安装器下载异常（文件过小）")

            _set_stage("install", "正在静默安装 Windows ADK（约 1GB，需 10-20 分钟）…")
            code = _run_elevated([str(adk_setup), "/q", "/norestart", "/ceip", "off",
                                  "/features", "OptionId.DeploymentTools"])
            if not _install_ok(code):
                raise RuntimeError(f"ADK 安装失败，退出码 {code}（UAC 被拒绝也会导致失败）")
            _set_stage("install", "正在静默安装 Windows PE 加载项…")
            code = _run_elevated([str(winpe_setup), "/q", "/norestart"])
            if not _install_ok(code):
                raise RuntimeError(f"WinPE 加载项安装失败，退出码 {code}")
            shutil.rmtree(tmp_dir, ignore_errors=True)
            if not copype_path():
                raise RuntimeError("安装完成但未找到 copype.cmd，请手动检查 ADK 安装")

        # 自动运行构建脚本（产物落到服务端实际 payload 目录）
        script = _scripts_dir() / "build_winpe.ps1"
        if not script.is_file():
            raise RuntimeError(f"未找到构建脚本: {script}")
        boot_dir = BOOT_DIR
        boot_dir.mkdir(parents=True, exist_ok=True)
        server_ip = SERVER_CONFIG.get("server_ip") or _local_ip()
        log_file = LOG_DIR / "winpe-build.log"
        _set_stage("build", f"正在构建 WinPE 引导文件（ServerIP={server_ip}），"
                            "挂载镜像约需 2-5 分钟…")
        # 写临时包装脚本，规避命令行嵌套引号问题
        wrapper = LOG_DIR / "winpe-build-wrapper.ps1"
        wrapper.write_text(
            "$env:IKEDEPLOY_PAYLOAD_DIR = '%s'\n"
            "& powershell -NoProfile -ExecutionPolicy Bypass "
            "-File '%s' -ServerIP '%s' *>&1 | Out-File -FilePath '%s' -Encoding UTF8\n"
            % (boot_dir.parents[1], script, server_ip, log_file),
            encoding="utf-8-sig")
        if is_admin():
            result = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", str(wrapper)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=1800)
        else:
            # 开发模式：UAC 弹一次，构建在提权子进程里完成
            subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 f"Start-Process powershell -Verb RunAs -Wait -ArgumentList "
                 f"'-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', '{wrapper}'"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=1800)
        missing = [name for name in BUILD_PRODUCTS
                   if not (boot_dir / name).is_file()]
        if missing:
            tail = ""
            try:
                tail = log_file.read_text(encoding="utf-8", errors="replace")[-500:]
            except Exception:
                pass
            raise RuntimeError(
                f"构建完成但缺少引导文件: {', '.join(missing)}；"
                f"详情见 {log_file}；输出尾部：{tail}")

        # 自动补齐可在线下载的引导文件（iPXE 三件 + wimboot），
        # 保证引导链完整——漏任何一个学生机都无法完成 PXE 引导
        failed = _auto_download_bootfiles()
        db.audit("admin", "winpe_auto_deploy", detail={"server_ip": server_ip})
        _set_stage("done", "WinPE 引导文件部署完成，引导清单已就绪" +
                   ("；部分在线文件下载失败，可在引导清单页手动下载：" +
                    "、".join(failed) if failed else ""))
    except Exception as exc:
        log.error("WinPE 一键部署失败: %s", exc)
        _set_stage("error", error=str(exc))


def _local_ip() -> str:
    """探测本机内网 IP（UDP 连接法，不发包）。"""
    import socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        sock.close()


def start() -> dict:
    """启动一键部署（同一时间只允许一个任务）。"""
    global _thread
    with _lock:
        if _state["stage"] not in ("idle", "done", "error"):
            raise ValueError("已有部署任务进行中，请等待完成")
        _set_stage("download", "任务已启动")
        _thread = threading.Thread(target=_worker, daemon=True)
        _thread.start()
    return status()
