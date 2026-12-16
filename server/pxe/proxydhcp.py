"""ProxyDHCP 服务（规格书 §6.1）。

只提供 PXE 引导信息，绝不分配客户端 IP：
- 仅响应带 Option 60=PXEClient 的 DHCPDISCOVER / DHCPREQUEST
- yiaddr 恒为 0，由现有 DHCP 服务器负责地址分配
- 按 Option 93 架构返回对应 iPXE 引导文件（Option 66/67）
- DRY-RUN 模式只记录日志，不发送任何应答
"""

import asyncio
import logging
from collections import deque
from datetime import datetime, timezone
from typing import Optional

from server.pxe.architecture import (
    DHCP_DISCOVER, DHCP_OFFER, DHCP_REQUEST, DHCP_ACK,
    DhcpPacket, architecture_name, boot_file_for, build_proxy_reply,
)
from server.pxe.subnets import ip_allowed

log = logging.getLogger("ikedeploy.pxe.proxydhcp")


class ProxyDhcpService:
    """UDP 67（可选 4011）上的 ProxyDHCP 应答协程服务。"""

    def __init__(self, server_ip: str, port: int = 67, dry_run: bool = True,
                 bind_host: str = "0.0.0.0", allowed_ranges=None):
        self.server_ip = server_ip
        self.port = port
        self.dry_run = dry_run
        self.bind_host = bind_host
        # 应答范围（(起始int, 结束int) 元组列表）；空 = 不限制
        self.allowed_ranges = list(allowed_ranges or [])
        self._transport: Optional[asyncio.DatagramTransport] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        # 有界事件队列，供控制台 PXE 实时日志拉取
        self.events: deque = deque(maxlen=200)

    def record(self, event: str, mac: str = "", detail: str = "") -> None:
        entry = {
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "event": event,
            "mac": mac,
            "detail": detail,
        }
        self.events.append(entry)
        log.info("%s mac=%s %s", event, mac or "-", detail)

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        service = self

        class Protocol(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, addr) -> None:
                service.handle_datagram(data, addr)

            def error_received(self, exc: Exception) -> None:
                log.warning("UDP 接收错误: %s", exc)

        self._transport, _ = await self._loop.create_datagram_endpoint(
            Protocol, local_addr=(self.bind_host, self.port),
            allow_broadcast=True,
        )
        mode = "DRY-RUN（仅记录，不应答）" if self.dry_run else "正式应答"
        self.record("service_started", detail=f"udp/{self.port} {mode}")
        log.info("ProxyDHCP 已启动 udp/%s:%s %s", self.bind_host, self.port, mode)

    def stop(self) -> None:
        if self._transport:
            self._transport.close()
            self._transport = None
        self.record("service_stopped")

    def handle_datagram(self, data: bytes, addr) -> None:
        """处理单个 DHCP 报文（同步执行，避免阻塞事件循环的耗时操作）。"""
        try:
            packet = DhcpPacket.parse(data)
        except ValueError as exc:
            log.debug("忽略非法 DHCP 报文 %s: %s", addr, exc)
            return

        # 非 PXE 客户端一律不应答（规格书验收项）
        if not packet.is_pxe:
            return

        message_type = packet.message_type
        if message_type not in (DHCP_DISCOVER, DHCP_REQUEST):
            return

        # 应答范围：来源不在范围内的装机请求直接忽略（只记日志不应答）
        if not ip_allowed(addr[0], self.allowed_ranges):
            self.record("subnet_rejected", mac=packet.mac,
                        detail=f"来源 {addr[0]} 不在应答范围内，忽略装机请求")
            return

        arch = packet.arch
        boot_file = boot_file_for(arch)
        detail = (f"arch={architecture_name(arch)} file={boot_file} "
                  f"xid=0x{packet.xid:08x} from={addr[0]}")
        self.record("pxe_discover" if message_type == DHCP_DISCOVER else "pxe_request",
                    mac=packet.mac, detail=detail)

        # 发现即登记：范围内的机器自动进入设备管理（幂等，DRY-RUN 也登记）
        try:
            from server.deploy.device_registry import ensure_machine
            ensure_machine(packet.mac, addr[0])
        except Exception:
            log.exception("PXE 发现自动登记失败 mac=%s", packet.mac)

        if packet.is_ipxe:
            # 已在 iPXE 中运行：不再重复引导，交由 bootstrap.ipxe 链处理
            log.debug("客户端 %s 已运行 iPXE，跳过 PXE 应答", packet.mac)
            return

        if self.dry_run:
            self.record("dry_run_skip", mac=packet.mac,
                        detail="DRY-RUN 模式：仅记录，不发送应答")
            return

        reply_type = DHCP_OFFER if message_type == DHCP_DISCOVER else DHCP_ACK
        reply = build_proxy_reply(packet, reply_type, self.server_ip, boot_file)
        if self._transport:
            # BOOTP 广播标志决定回包方式；未知客户端统一走广播兜底
            target = ("255.255.255.255", 68) if packet.flags & 0x8000 else (addr[0], 68)
            try:
                self._transport.sendto(reply, target)
            except OSError:
                # 部分网卡不允许定向 68 端口，退回广播
                self._transport.sendto(reply, ("255.255.255.255", 68))
            self.record("pxe_reply_sent", mac=packet.mac,
                        detail=f"file={boot_file} target={target[0]}")
