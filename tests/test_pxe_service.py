"""PXE 服务管理测试：启停与运行态同步、应答范围（不绑定真实端口）。"""

import asyncio

import pytest
from fastapi.testclient import TestClient

from server.config import PXE_CONFIG
from server.main import app
from server.pxe import service as pxe_service
from server.pxe.subnets import ip_allowed, parse_ranges, range_from_subnet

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


def test_parse_ranges_valid_and_invalid():
    ranges = parse_ranges([
        {"start": "192.168.110.1", "end": "192.168.110.254"},
        {"start": "", "end": ""},  # 空行跳过
    ])
    assert ranges == [(int("c0a86e01", 16), int("c0a86efe", 16))]
    with pytest.raises(ValueError, match="无效的应答范围"):
        parse_ranges([{"start": "not-an-ip", "end": "192.168.110.254"}])
    with pytest.raises(ValueError, match="起始 IP 不能大于结束 IP"):
        parse_ranges([{"start": "192.168.110.254", "end": "192.168.110.1"}])
    with pytest.raises(ValueError, match="不完整"):
        parse_ranges([{"start": "192.168.110.1", "end": ""}])
    assert parse_ranges(None) == []
    assert parse_ranges([]) == []


def test_range_from_subnet_legacy_conversion():
    """旧版 CIDR 白名单自动转换为起始~结束范围。"""
    assert range_from_subnet("192.168.110.0/24") == {
        "start": "192.168.110.1", "end": "192.168.110.254"}


def test_ip_allowed_matching():
    ranges = parse_ranges([{"start": "192.168.110.1", "end": "192.168.110.254"}])
    assert ip_allowed("192.168.110.55", ranges)
    assert not ip_allowed("192.168.110.0", ranges)  # 范围从 .1 开始
    assert not ip_allowed("192.168.50.100", ranges)
    # 空范围 = 不限制
    assert ip_allowed("8.8.8.8", [])
    # 非法 IP 一律拒绝（有范围时）
    assert not ip_allowed("garbage", ranges)


def test_pxe_start_passes_ranges_to_services(monkeypatch):
    """启动 PXE 时必须把配置里的应答范围传给 ProxyDHCP 与 TFTP。"""
    captured = {}

    class CaptureService(_FakeService):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            captured.setdefault("ranges", []).append(kwargs.get("allowed_ranges"))

    monkeypatch.setattr(pxe_service, "ProxyDhcpService", CaptureService)
    monkeypatch.setattr(pxe_service, "TftpService", CaptureService)
    monkeypatch.setitem(PXE_CONFIG, "answer_ranges",
                        [{"start": "192.168.110.1", "end": "192.168.110.254"}])
    manager = pxe_service.PxeManager()
    asyncio.run(manager.start())
    asyncio.run(manager.stop())
    assert captured["ranges"][0] == [(int("c0a86e01", 16), int("c0a86efe", 16))]


def test_ranges_api_and_persistence(monkeypatch):
    """POST /pxe/ranges：合法范围保存并持久化；非法范围 400；清空恢复不限制。"""
    monkeypatch.setitem(PXE_CONFIG, "answer_ranges", [])

    r = client.post("/api/v1/pxe/ranges", json={"ranges": [
        {"start": "192.168.110.1", "end": "192.168.110.254"}]})
    assert r.status_code == 200
    assert r.json()["answer_ranges"] == [
        {"start": "192.168.110.1", "end": "192.168.110.254"}]

    r = client.post("/api/v1/pxe/ranges", json={"ranges": [
        {"start": "bad-ip", "end": "192.168.110.254"}]})
    assert r.status_code == 400
    assert "无效的应答范围" in r.json()["detail"]

    r = client.post("/api/v1/pxe/ranges", json={"ranges": []})
    assert r.status_code == 200
    assert r.json()["answer_ranges"] == []
