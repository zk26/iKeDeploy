"""PXE 服务生命周期管理：统一启停 ProxyDHCP 与 TFTP。

约束（规格书 §2.1）：
- 默认全部关闭，控制台显式开启
- DRY-RUN 默认开启，正式应答前必须在隔离网络验证
- 低端口被占用时优雅报错，绝不影响 Web 控制台
"""

import asyncio
import logging

from server.config import PXE_CONFIG, SERVER_CONFIG, PAYLOAD_DIR
from server.pxe import bootmenu
from server.pxe.proxydhcp import ProxyDhcpService
from server.pxe.subnets import parse_ranges
from server.pxe.tftp import TftpService

log = logging.getLogger("ikedeploy.pxe")


class PxeManager:
    def __init__(self):
        self.proxydhcp: ProxyDhcpService | None = None
        self.tftp: TftpService | None = None

    @property
    def running(self) -> bool:
        return self.proxydhcp is not None or self.tftp is not None

    def status(self) -> dict:
        return {
            "enabled": self.running,
            "dry_run": PXE_CONFIG["dry_run"],
            "answer_ranges": PXE_CONFIG.get("answer_ranges", []),
            "suggested_range": self._suggested_range(),
            "server_ip": SERVER_CONFIG.get("server_ip") or "127.0.0.1",
            "port": SERVER_CONFIG["port"],
            "proxydhcp_port": PXE_CONFIG["proxydhcp_port"],
            "tftp_port": PXE_CONFIG["tftp_port"],
            "proxydhcp_running": self.proxydhcp is not None,
            "tftp_running": self.tftp is not None,
            "events": self.events()[-50:],
        }

    @staticmethod
    def _suggested_range() -> dict | None:
        """默认应答范围：服务器所在网段的 x.x.x.1 ~ x.x.x.254（无 IP 时为 None）。"""
        ip = SERVER_CONFIG.get("server_ip")
        if not ip:
            return None
        prefix = ".".join(ip.split(".")[:3])
        return {"start": prefix + ".1", "end": prefix + ".254"}

    def payload_files(self) -> list[dict]:
        """引导文件清单（就绪/缺失、大小），供设置页展示。"""
        tftp_dir = PAYLOAD_DIR / "tftp"
        boot_dir = PAYLOAD_DIR / "http" / "boot"
        files = []
        for base, label in ((tftp_dir, "tftp"), (boot_dir, "http")):
            if not base.is_dir():
                continue
            for path in sorted(base.rglob("*")):
                if path.is_file():
                    files.append({"scope": label,
                                  "name": str(path.relative_to(base)).replace("\\", "/"),
                                  "size": path.stat().st_size})
        return files

    def events(self) -> list:
        events = []
        if self.proxydhcp:
            events.extend(self.proxydhcp.events)
        if self.tftp:
            events.extend(self.tftp.events)
        events.sort(key=lambda e: e["time"])
        return events

    async def start(self) -> None:
        if self.running:
            return
        server_ip = SERVER_CONFIG.get("server_ip") or "127.0.0.1"
        loop = asyncio.get_running_loop()
        ranges = parse_ranges(PXE_CONFIG.get("answer_ranges"))

        self.proxydhcp = ProxyDhcpService(
            server_ip=server_ip,
            port=PXE_CONFIG["proxydhcp_port"],
            dry_run=PXE_CONFIG["dry_run"],
            allowed_ranges=ranges,
        )
        self.tftp = TftpService(
            root_dir=PAYLOAD_DIR / "tftp",
            port=PXE_CONFIG["tftp_port"],
            dynamic_files={"bootstrap.ipxe": bootmenu.static_bootstrap},
            allowed_ranges=ranges,
        )
        try:
            await self.proxydhcp.start()
            await self.tftp.start()
        except OSError as exc:
            # 端口被占用/权限不足：回滚并向上抛出，不影响主服务
            await self.stop()
            raise RuntimeError(f"PXE 网络服务启动失败（端口可能被占用）: {exc}") from exc
        # 回写运行态：概览页/健康检查读 PXE_CONFIG["enabled"]，必须与实际同步
        PXE_CONFIG["enabled"] = True
        log.info("PXE 服务已全部启动 dry_run=%s", PXE_CONFIG["dry_run"])

    async def stop(self) -> None:
        if self.proxydhcp:
            self.proxydhcp.stop()
            self.proxydhcp = None
        if self.tftp:
            self.tftp.stop()
            self.tftp = None
        PXE_CONFIG["enabled"] = False
        log.info("PXE 服务已全部停止")


pxe_manager = PxeManager()
