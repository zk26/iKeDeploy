"""iKeDeploy FastAPI 应用装配。

- /api/v1/*：JSON 接口（health、后续各资源域）。
- /*：Jinja2 渲染的 Web 管理控制台（规格书 §11，9 个页面）。
"""

import contextlib
import logging
import socket
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from server.api.health import router as health_router, _STARTED_AT
from server.api.pxe import router as pxe_router
from server.api.boot import router as boot_router
from server.api.images import router as images_router
from server.api.deploy import router as deploy_router
from server.api.agents import router as agents_router
from server.api.machines import router as machines_router
from server.api.drivers import router as drivers_router
from server.api.jobs import router as jobs_router
from server.api.repair import router as repair_router
from server.config import (
    APP_TITLE, APP_SLOGAN, VERSION,
    SERVER_CONFIG, PXE_CONFIG, DEPLOY_CONFIG, AGENT_CONFIG,
    DATA_DIR, DATABASE_PATH,
)
from server.db import db, utcnow
from server.logger import setup_logging

BASE_DIR = Path(__file__).resolve().parent

setup_logging()
log = logging.getLogger("ikedeploy.web")

# 建表幂等，模块加载即执行：保证 TestClient（不触发 lifespan）与生产行为一致
db.init_schema()

@contextlib.asynccontextmanager
async def lifespan(_: FastAPI):
    SERVER_CONFIG["server_ip"] = _server_ip()
    log.info("%s 服务端启动完成：http://%s:%s（数据目录 %s）",
             APP_TITLE, SERVER_CONFIG["server_ip"], SERVER_CONFIG["port"], DATA_DIR)
    yield


app = FastAPI(title=APP_TITLE, version=VERSION, lifespan=lifespan)
app.include_router(health_router)
app.include_router(pxe_router)
app.include_router(boot_router)
app.include_router(images_router)
app.include_router(deploy_router)
app.include_router(agents_router)
app.include_router(machines_router)
app.include_router(drivers_router)
app.include_router(jobs_router)
app.include_router(repair_router)
from server.api.admin import router as admin_router
app.include_router(admin_router)

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

# 侧边导航图标（内置字符图标，logo 确定后替换）
NAV_ICONS = {
    "overview": "◈", "images": "▣", "pxe": "⇄", "jobs": "▶",
    "machines": "◫", "drivers": "⚙", "tasks": "≡", "logs": "▤", "settings": "⚒",
}

# 后续阶段实现的模块页面：导航与占位内容统一维护
MODULE_PAGES = {
    "images": {"title": "镜像管理", "phase": "Phase 4", "features": [
        "ISO 导入 / WIM-ESD 识别", "DISM 镜像索引读取", "SHA256 完整性校验",
        "默认镜像设置", "镜像完整性检测",
    ]},
    "pxe": {"title": "PXE 管理", "phase": "Phase 2", "features": [
        "ProxyDHCP 开关（DRY-RUN 默认开启）", "TFTP 引导文件服务",
        "UEFI / Legacy 架构映射", "bootstrap.ipxe 动态生成", "PXE 请求实时日志",
    ]},
    "jobs": {"title": "批量装机", "phase": "Phase 10", "features": [
        "在线设备选择与白名单", "装机批次创建 / 开始 / 暂停 / 恢复 / 取消",
        "并发控制与任务队列", "磁盘擦除授权与目标校验", "批次与单机进度",
    ]},
    "machines": {"title": "机器台账", "phase": "Phase 6", "features": [
        "MAC / UUID / 主板 / CPU / 内存台账", "硬件清单与异常设备列表",
        "设备详情页", "重新采集", "删除设备记录",
    ]},
    "drivers": {"title": "驱动中心", "phase": "Phase 7-9", "features": [
        "驱动包导入与在线搜索", "INF 硬件 ID 解析与索引",
        "主板驱动映射（人工确认）", "一键分发 / 一键修复", "驱动安装记录",
    ]},
    "tasks": {"title": "任务中心", "phase": "Phase 6", "features": [
        "任务列表与状态筛选", "任务详情与执行结果", "重试 / 取消", "清理过期任务",
    ]},
    "logs": {"title": "日志中心", "phase": "Phase 12", "features": [
        "ProxyDHCP / TFTP / HTTP / Agent 日志", "驱动安装与修复日志",
        "管理员操作审计", "按机器、时间、级别、任务 ID 筛选",
    ]},
    "settings": {"title": "系统设置", "phase": "Phase 12", "features": [
        "服务端 IP 与端口", "PXE 配置", "镜像 / 驱动目录", "Agent 心跳与任务超时",
        "安全策略与日志保留",
    ]},
}


def _server_ip() -> str:
    """自动探测本机内网 IP（不硬编码，规格书 §3.3）。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("223.5.5.5", 80))
            return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def _base_context(request: Request, active: str, **extra) -> dict:
    context = {
        "request": request,
        "active": active,
        "app_title": APP_TITLE,
        "app_slogan": APP_SLOGAN,
        "version": VERSION,
        "modules": MODULE_PAGES,
        "nav_icons": {**NAV_ICONS, **{"overview": "◈"}},
        **extra,
    }
    return context


def _overview_stats() -> dict:
    try:
        machines_total = db.query_one("SELECT COUNT(*) AS c FROM machines")["c"]
        online = db.query_one(
            "SELECT COUNT(*) AS c FROM machines WHERE last_seen IS NOT NULL "
            "AND last_seen >= ?", (utcnow()[:10],)
        )["c"] if machines_total else 0
        deploying = db.query_one(
            "SELECT COUNT(*) AS c FROM machines WHERE stage IN ('deploying','installing')"
        )["c"]
        finished = db.query_one(
            "SELECT COUNT(*) AS c FROM machines WHERE stage = 'finished'"
        )["c"]
        driver_problem = db.query_one(
            "SELECT COUNT(*) AS c FROM machines WHERE stage = 'driver_problem'"
        )["c"]
        jobs_active = db.query_one(
            "SELECT COUNT(*) AS c FROM jobs WHERE status IN ('running','pending')"
        )["c"]
    except Exception:
        machines_total = online = deploying = finished = driver_problem = jobs_active = 0

    return {
        "machines_total": machines_total,
        "machines_online": online,
        "deploying": deploying,
        "finished": finished,
        "driver_problem": driver_problem,
        "jobs_active": jobs_active,
        "server_ip": _server_ip(),
        "port": SERVER_CONFIG["port"],
        "pxe_enabled": PXE_CONFIG["enabled"],
        "pxe_dry_run": PXE_CONFIG["dry_run"],
        "data_dir": str(DATA_DIR),
        "database": str(DATABASE_PATH),
        "uptime_seconds": int(time.time() - _STARTED_AT),
    }


@app.get("/")
def page_overview(request: Request):
    """系统概览：卡片式统计 + 服务状态。"""
    return templates.TemplateResponse(request, "overview.html",
                                      _base_context(request, "overview", stats=_overview_stats()))


@app.get("/images")
def page_images(request: Request):
    """镜像管理页：导入 / 列表 / 校验 / 删除。"""
    return templates.TemplateResponse(
        request, "images.html",
        _base_context(request, "images", page=MODULE_PAGES["images"]))


@app.get("/jobs")
def page_jobs(request: Request):
    """批量装机页：批次创建 / 启停 / 进度跟踪。"""
    return templates.TemplateResponse(
        request, "jobs.html",
        _base_context(request, "jobs", page=MODULE_PAGES["jobs"]))


@app.get("/tasks")
def page_tasks(request: Request):
    """任务中心页：任务列表 / 筛选 / 重试。"""
    return templates.TemplateResponse(
        request, "tasks.html",
        _base_context(request, "tasks", page=MODULE_PAGES["tasks"]))


@app.get("/logs")
def page_logs(request: Request):
    """日志中心页：审计日志 / PXE 事件。"""
    return templates.TemplateResponse(
        request, "logs.html",
        _base_context(request, "logs", page=MODULE_PAGES["logs"]))


@app.get("/settings")
def page_settings(request: Request):
    """系统设置页：DRY-RUN / 数据目录 / 引导文件清单。"""
    return templates.TemplateResponse(
        request, "settings.html",
        _base_context(request, "settings", page=MODULE_PAGES["settings"]))


@app.get("/drivers")
def page_drivers(request: Request):
    """驱动中心页：驱动包 / 主板映射 / 设备推荐。"""
    return templates.TemplateResponse(
        request, "drivers.html",
        _base_context(request, "drivers", page=MODULE_PAGES["drivers"]))


@app.get("/machines")
def page_machines(request: Request):
    """机器台账页：列表 / 详情 / 删除 / 重新采集。"""
    return templates.TemplateResponse(
        request, "machines.html",
        _base_context(request, "machines", page=MODULE_PAGES["machines"]))


@app.get("/pxe")
def page_pxe(request: Request):
    """PXE 管理页：开关 / DRY-RUN / 架构映射 / 实时日志。"""
    return templates.TemplateResponse(
        request, "pxe.html",
        _base_context(request, "pxe", page=MODULE_PAGES["pxe"]))


@app.get("/{module}")
def page_module(request: Request, module: str):
    """后续阶段模块页面：统一占位布局。"""
    if module not in MODULE_PAGES:
        return templates.TemplateResponse(request, "overview.html",
                                          _base_context(request, "overview", stats=_overview_stats()))
    meta = MODULE_PAGES[module]
    return templates.TemplateResponse(
        request, "module.html",
        _base_context(request, module, page=meta,
                      settings={**SERVER_CONFIG, "pxe": PXE_CONFIG,
                                "deploy": DEPLOY_CONFIG, "agent": AGENT_CONFIG}))
