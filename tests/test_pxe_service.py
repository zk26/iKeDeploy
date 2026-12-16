"""PXE 服务管理测试：启停与运行态同步（不绑定真实端口）。"""

import asyncio

from server.config import PXE_CONFIG
from server.pxe import service as pxe_service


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
