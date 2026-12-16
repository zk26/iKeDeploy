"""iKeDeploy 统一配置管理。

所有关键参数集中在此文件，支持通过环境变量覆盖：
- IKEDEPLOY_DATA_DIR  数据目录（数据库、payload、日志）
- IKEDEPLOY_HOST      服务监听地址
- IKEDEPLOY_PORT      服务监听端口

路径规则：
- 程序目录默认只读（安装目录），可写数据统一放到 DATA_DIR。
- 开发模式（源码运行）DATA_DIR 默认为项目根目录下的 data/。
- 安装模式（Electron 启动）默认跟随安装路径（<安装目录>\data，Electron 注入环境变量；
  安装目录不可写时 Electron 回退 %APPDATA%/iKeDeploy）。
"""

import os
import sys
from pathlib import Path

# 应用基础信息
APP_NAME = "iKeDeploy"
APP_TITLE = "iKeDeploy｜ikee装机中心"
APP_SLOGAN = "一键部署 · 智能运维 · 高效管理"
VERSION = "0.1.2"

# 只读资源根（scripts/、winpe/firstboot 等随安装包分发的静态资源）：
# - 源码模式：项目根（server/ 的上一级）
# - PyInstaller onedir：exe 位于 <安装目录>\resources\server\，上一级即 resources\，
#   与 electron-builder extraResources 的落盘布局（resources\scripts、resources\winpe）对齐
if getattr(sys, "frozen", False):
    RESOURCE_BASE = Path(sys.executable).resolve().parents[1]
else:
    RESOURCE_BASE = Path(__file__).resolve().parent.parent

# 数据目录解析：环境变量优先 → PyInstaller 冻结模式用 exe 同级目录 → 源码模式用项目 data/
def _resolve_data_dir() -> Path:
    env_dir = os.environ.get("IKEDEPLOY_DATA_DIR", "").strip()
    if env_dir:
        candidate = Path(env_dir)
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return candidate
        except OSError:
            print(f"[config] 环境变量指定的数据目录不可写，回退默认目录: {env_dir}", file=sys.stderr)
    if getattr(sys, "frozen", False):
        # PyInstaller onedir：数据放在 ikedeploy-server.exe 同级，避免落进 _internal
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parent.parent
    return base / "data"

DATA_DIR = _resolve_data_dir()

SERVER_CONFIG = {
    "host": os.environ.get("IKEDEPLOY_HOST", "0.0.0.0"),
    "port": int(os.environ.get("IKEDEPLOY_PORT", "8080")),
    "server_ip": "",  # 服务端内网 IP，启动时自动探测，不硬编码
}

PXE_CONFIG = {
    "enabled": False,
    "dry_run": False,         # 快速装机流程默认正式应答（DRY-RUN 可在 PXE 页手动开启）
    "tftp_port": 69,
    "proxydhcp_port": 67,
    "proxy_port": 4011,
    "allowed_subnets": [],    # 网段白名单（空 = 不限制）；启动后由 DIR_CONFIG 覆盖
}


def set_dry_run(enabled: bool) -> None:
    """切换 DRY-RUN 并同步到运行中的服务（保护生产网络的运行时开关）。"""
    PXE_CONFIG["dry_run"] = bool(enabled)
    try:
        from server.pxe.service import pxe_manager
        if pxe_manager.proxydhcp:
            pxe_manager.proxydhcp.dry_run = bool(enabled)
        if pxe_manager.tftp:
            pxe_manager.tftp.dry_run = bool(enabled)
    except Exception:  # 服务未启动时忽略
        pass


def set_allowed_subnets(values) -> list:
    """设置 PXE 网段白名单（空 = 不限制）：校验 → 同步运行中服务 → 持久化。

    非法网段抛 ValueError；返回归一化后的网段字符串列表。
    """
    import json
    from server.pxe.subnets import parse_subnets
    networks = parse_subnets(values)
    normalized = [str(net) for net in networks]
    PXE_CONFIG["allowed_subnets"] = normalized
    try:
        from server.pxe.service import pxe_manager
        if pxe_manager.proxydhcp:
            pxe_manager.proxydhcp.allowed_subnets = networks
        if pxe_manager.tftp:
            pxe_manager.tftp.allowed_subnets = networks
    except Exception:  # 服务未启动时忽略
        pass
    # 持久化到 data-config.json，重启后仍生效
    config_file = DATA_DIR / "data-config.json"
    config = {}
    if config_file.exists():
        try:
            config = json.loads(config_file.read_text(encoding="utf-8"))
        except Exception:
            config = {}
    if normalized:
        config["allowed_subnets"] = normalized
    else:
        config.pop("allowed_subnets", None)
    config_file.write_text(json.dumps(config, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    return normalized

DEPLOY_CONFIG = {
    "max_concurrent": 10,
    "allow_disk_wipe": False,  # 破坏性磁盘操作默认禁止
    "default_apply_mode": "dism",
    "require_confirmation": True,
}

AGENT_CONFIG = {
    "heartbeat_interval": 15,
    "task_poll_interval": 5,
    "retry_limit": 5,
}

STORAGE_CONFIG = {
    "database": "pxe.db",
    "payload": "payload",
    "driverstore": "payload/http/driverstore",
    "logs": "logs",
}


def storage_path(key: str) -> Path:
    """按 STORAGE_CONFIG 的相对键返回数据目录下的绝对路径，并自动创建目录。"""
    relative = STORAGE_CONFIG.get(key)
    if not relative:
        raise KeyError(f"未知的存储配置键: {key}")
    path = (DATA_DIR / relative).resolve()
    # 防止配置被改写后路径逃逸出数据目录
    if not str(path).startswith(str(DATA_DIR.resolve())):
        raise ValueError(f"存储路径非法: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _load_dir_config() -> dict:
    """目录覆盖配置：data-config.json（设置页写入，重启生效）。"""
    try:
        config_file = DATA_DIR / "data-config.json"
        if config_file.exists():
            import json
            return json.loads(config_file.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


DIR_CONFIG = _load_dir_config()

# PXE 网段白名单：data-config.json 持久化覆盖（set_allowed_subnets 写入）
PXE_CONFIG["allowed_subnets"] = list(DIR_CONFIG.get("allowed_subnets") or [])

DATABASE_PATH = storage_path("database")

# payload 目录可覆盖：环境变量（Electron 传入）> data-config.json > 默认数据目录
_payload_override = os.environ.get("IKEDEPLOY_PAYLOAD_DIR") or DIR_CONFIG.get("payload_dir")
if _payload_override:
    PAYLOAD_DIR = Path(_payload_override).resolve()
    PAYLOAD_DIR.mkdir(parents=True, exist_ok=True)
else:
    PAYLOAD_DIR = storage_path("payload")

LOG_DIR = storage_path("logs")

# 需要在启动时确保存在的目录
for _dir in (DATA_DIR, PAYLOAD_DIR, PAYLOAD_DIR / "tftp", PAYLOAD_DIR / "http",
             LOG_DIR):
    _dir.mkdir(parents=True, exist_ok=True)
