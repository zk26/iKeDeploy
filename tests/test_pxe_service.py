"""PXE 服务管理测试：启停与运行态同步、网段白名单（不绑定真实端口）。"""

import asyncio

import pytest
from fastapi.testclient import TestClient

from server.config import PXE_CONFIG
from server.main import app
from server.pxe import service as pxe_service
from server.pxe.subnets import ip_allowed, parse_subnets

client = TestClient(app)


class _FakeService:
    """替身服务：避免测试绑定真实 UDP 端口。"""

    def __init__(self, **kwargs):
        pass

    async def start(self):
        pass

    def stop(self):
        pass


def test_pxe_start_stop_syncs_enabled_state(monkeypatch):
    """启停 PXE 必须同步 PXE_CONFIG["enabled"]——概览页与健康检查读该值，
    此前从不回写导致服务运行中概览页永远显示"关闭"。"""
    monkeypatch.setattr(pxe_service, "ProxyDhcpService", _FakeService)
    monkeypatch.setattr(pxe_service, "TftpService", _FakeService)
    manager = pxe_service.PxeManager()

    asyncio.run(manager.start())
    try:
        assert manager.running
        assert PXE_CONFIG["enabled"] is True
    finally:
        asyncio.run(manager.stop())
    assert not manager.running
    assert PXE_CONFIG["enabled"] is False


def test_parse_subnets_valid_and_invalid():
    nets = parse_subnets(["192.168.110.0/24", "10.1.1.5", "", "  "])
    assert [str(n) for n in nets] == ["192.168.110.0/24", "10.1.1.5/32"]
    with pytest.raises(ValueError):
        parse_subnets(["not-a-subnet"])
    with pytest.raises(ValueError):
        parse_subnets(["192.168.110.0/99"])
    assert parse_subnets(None) == []


def test_ip_allowed_matching():
    nets = parse_subnets(["192.168.110.0/24"])
    assert ip_allowed("192.168.110.55", nets)
    assert not ip_allowed("192.168.50.100", nets)
    # 空白名单 = 不限制
    assert ip_allowed("8.8.8.8", [])
    # 非法 IP 一律拒绝（有白名单时）
    assert not ip_allowed("garbage", nets)


def test_pxe_start_passes_whitelist_to_services(monkeypatch):
    """启动 PXE 时必须把配置里的网段白名单传给 ProxyDHCP 与 TFTP。"""
    captured = {}

    class CaptureService(_FakeService):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            captured.setdefault("subnets", []).append(kwargs.get("allowed_subnets"))

    monkeypatch.setattr(pxe_service, "ProxyDhcpService", CaptureService)
    monkeypatch.setattr(pxe_service, "TftpService", CaptureService)
    monkeypatch.setitem(PXE_CONFIG, "allowed_subnets", ["192.168.110.0/24"])
    manager = pxe_service.PxeManager()
    asyncio.run(manager.start())
    asyncio.run(manager.stop())
    nets = [str(n) for n in captured["subnets"][0]]
    assert nets == ["192.168.110.0/24"]


def test_subnets_api_and_persistence(monkeypatch):
    """POST /pxe/subnets：合法网段保存并持久化；非法网段 400；清空恢复不限制。"""
    monkeypatch.setitem(PXE_CONFIG, "allowed_subnets", [])

    r = client.post("/api/v1/pxe/subnets", json={"subnets": ["192.168.110.0/24"]})
    assert r.status_code == 200
    assert r.json()["allowed_subnets"] == ["192.168.110.0/24"]

    r = client.post("/api/v1/pxe/subnets", json={"subnets": ["bad-subnet"]})
    assert r.status_code == 400
    assert "无效的网段" in r.json()["detail"]

    r = client.post("/api/v1/pxe/subnets", json={"subnets": []})
    assert r.status_code == 200
    assert r.json()["allowed_subnets"] == []
