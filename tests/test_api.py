"""API 与页面测试：健康检查、系统状态、控制台页面渲染。"""

import os
import tempfile
from pathlib import Path


from fastapi.testclient import TestClient  # noqa: E402

from server.main import app  # noqa: E402

client = TestClient(app)


def test_health():
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["app"] == "iKeDeploy"


def test_system_status():
    response = client.get("/api/v1/system/status")
    assert response.status_code == 200
    body = response.json()
    assert body["version"]
    assert "machines" in body["counts"]
    assert body["database"]["size_bytes"] >= 0


def test_overview_page():
    response = client.get("/")
    assert response.status_code == 200
    text = response.text
    assert "iKeDeploy" in text
    assert "系统概览" in text
    assert "一键部署" in text  # 宣传语


def test_module_pages_all_dedicated():
    """Phase 10 后全部页面均为专页，不再有占位页。"""
    for module in ("overview", "images", "pxe", "jobs", "machines",
                   "drivers", "tasks", "logs", "settings"):
        response = client.get(f"/{module}" if module != "overview" else "/")
        assert response.status_code == 200, module
        assert "规划功能" not in response.text, f"{module} 仍是占位页"


def test_pxe_page_is_dedicated():
    response = client.get("/pxe")
    assert response.status_code == 200
    assert "DRY-RUN" in response.text
    assert "undionly.kpxe" in response.text


def test_images_page_is_dedicated():
    response = client.get("/images")
    assert response.status_code == 200
    assert "导入镜像" in response.text


def test_machines_page_is_dedicated():
    response = client.get("/machines")
    assert response.status_code == 200
    assert "设备列表" in response.text


def test_drivers_page_is_dedicated():
    response = client.get("/drivers")
    assert response.status_code == 200
    assert "导入驱动包" in response.text


def test_jobs_page_is_dedicated():
    response = client.get("/jobs")
    assert response.status_code == 200
    assert "创建装机批次" in response.text


def test_unknown_module_falls_back():
    response = client.get("/not-exist")
    assert response.status_code == 200


def test_static_assets():
    assert client.get("/static/css/app.css").status_code == 200
    assert client.get("/static/js/app.js").status_code == 200
