"""ProxyDHCP 单元测试：解析、架构映射、应答约束、DRY-RUN。"""

import os
import struct
import tempfile


from server.pxe.architecture import (  # noqa: E402
    DHCP_DISCOVER, DHCP_OFFER, DhcpPacket,
    architecture_name, boot_file_for, build_proxy_reply,
)
from server.pxe.proxydhcp import ProxyDhcpService  # noqa: E402
from server.pxe.subnets import parse_ranges  # noqa: E402


def make_discover(mac=b"\xaa\xbb\xcc\xdd\xee\x01", pxe=True, arch=0x0009,
                  ipxe=False, msg_type=DHCP_DISCOVER) -> bytes:
    """构造一个最小合法的 PXE DHCP 报文。"""
    header = bytearray(240)
    header[0] = 1  # BOOTREQUEST
    header[1] = 1  # Ethernet
    header[2] = 6
    struct.pack_into("!I", header, 4, 0x12345678)
    header[28:34] = mac
    header[236:240] = b"\x63\x82\x53\x63"
    options = b""
    if pxe:
        options += bytes([60, 9]) + b"PXEClient"
    options += bytes([53, 1, msg_type])
    options += bytes([93, 2]) + struct.pack("!H", arch)
    if ipxe:
        options += bytes([175, 1, 1])
    options += b"\xff"
    return bytes(header) + options


class FakeTransport:
    def __init__(self):
        self.sent = []

    def sendto(self, data, addr):
        self.sent.append((data, addr))


def test_architecture_mapping():
    assert boot_file_for(0x0000) == "undionly.kpxe"
    assert boot_file_for(0x0006) == "ipxe32.efi"
    assert boot_file_for(0x0007) == "ipxe.efi"
    assert boot_file_for(0x0009) == "ipxe.efi"
    assert architecture_name(0x0000) == "Legacy BIOS"
    # 未知架构回退 Legacy
    assert boot_file_for(0xFFFF) == "undionly.kpxe"
    assert boot_file_for(None) == "undionly.kpxe"


def test_parse_discover():
    packet = DhcpPacket.parse(make_discover())
    assert packet.is_pxe
    assert packet.mac == "AA:BB:CC:DD:EE:01"
    assert packet.arch == 0x0009
    assert packet.xid == 0x12345678
    assert packet.message_type == DHCP_DISCOVER
    assert not packet.is_ipxe


def test_reply_never_assigns_ip():
    """核心安全约束：ProxyDHCP 应答的 yiaddr 必须为 0。"""
    request = DhcpPacket.parse(make_discover())
    reply = build_proxy_reply(request, DHCP_OFFER, "192.168.50.10", "ipxe.efi")
    assert reply[16:20] == b"\x00\x00\x00\x00"  # yiaddr
    assert reply[20:24] == bytes([192, 168, 50, 10])  # siaddr = 服务端
    parsed = DhcpPacket.parse(reply)
    assert parsed.options[67] == b"ipxe.efi"
    assert parsed.options[66] == b"192.168.50.10"
    assert parsed.options[60].startswith(b"PXEClient")


def test_non_pxe_ignored():
    service = ProxyDhcpService(server_ip="192.168.50.10", dry_run=False)
    fake = FakeTransport()
    service._transport = fake
    service.handle_datagram(make_discover(pxe=False), ("192.168.50.100", 68))
    assert fake.sent == []
    assert len(service.events) == 0


def test_dry_run_sends_nothing():
    service = ProxyDhcpService(server_ip="192.168.50.10", dry_run=True)
    fake = FakeTransport()
    service._transport = fake
    service.handle_datagram(make_discover(), ("192.168.50.100", 68))
    assert fake.sent == []
    events = [e["event"] for e in service.events]
    assert "pxe_discover" in events
    assert "dry_run_skip" in events


def test_live_reply_sent():
    service = ProxyDhcpService(server_ip="192.168.50.10", dry_run=False)
    fake = FakeTransport()
    service._transport = fake
    service.handle_datagram(make_discover(), ("192.168.50.100", 68))
    assert len(fake.sent) == 1
    reply, _ = fake.sent[0]
    assert reply[16:20] == b"\x00" * 4
    assert [e["event"] for e in service.events].count("pxe_reply_sent") == 1


def test_ipxe_client_skipped():
    """已运行 iPXE 的客户端不应重复 PXE 应答，避免引导循环。"""
    service = ProxyDhcpService(server_ip="192.168.50.10", dry_run=False)
    fake = FakeTransport()
    service._transport = fake
    service.handle_datagram(make_discover(ipxe=True), ("192.168.50.100", 68))
    assert fake.sent == []


def test_malformed_packet_safe():
    service = ProxyDhcpService(server_ip="192.168.50.10", dry_run=False)
    fake = FakeTransport()
    service._transport = fake
    service.handle_datagram(b"\x01\x02\x03", ("1.2.3.4", 68))
    service.handle_datagram(b"\x00" * 300, ("1.2.3.4", 68))
    assert fake.sent == []


def test_answer_range_rejects_outside():
    """应答范围外的装机请求：不发送应答，记录拒绝事件。"""
    service = ProxyDhcpService(server_ip="192.168.50.10", dry_run=False,
                               allowed_ranges=parse_ranges(
                                   [{"start": "192.168.110.1", "end": "192.168.110.254"}]))
    fake = FakeTransport()
    service._transport = fake
    service.handle_datagram(make_discover(), ("192.168.50.100", 68))
    assert fake.sent == []
    events = [e["event"] for e in service.events]
    assert "subnet_rejected" in events


def test_answer_range_allows_inside_and_auto_registers():
    """范围内的装机请求正常应答，且自动登记进设备管理（发现即入库）。"""
    service = ProxyDhcpService(server_ip="192.168.50.10", dry_run=False,
                               allowed_ranges=parse_ranges(
                                   [{"start": "192.168.110.1", "end": "192.168.110.254"}]))
    fake = FakeTransport()
    service._transport = fake
    mac = "AA:BB:CC:DD:EE:01"  # make_discover 默认 MAC 的归一化格式
    service.handle_datagram(make_discover(), ("192.168.110.55", 68))
    assert len(fake.sent) == 1
    assert [e["event"] for e in service.events].count("pxe_reply_sent") == 1
    from server.db import db
    row = db.query_one("SELECT * FROM machines WHERE mac = ?", (mac,))
    assert row is not None
    assert row["hostname"].startswith("PC-")


def test_answer_range_empty_allows_all():
    """范围为空（默认）= 不限制，任何网段都可应答。"""
    service = ProxyDhcpService(server_ip="192.168.50.10", dry_run=False,
                               allowed_ranges=parse_ranges([]))
    fake = FakeTransport()
    service._transport = fake
    service.handle_datagram(make_discover(), ("10.99.1.2", 68))
    assert len(fake.sent) == 1
