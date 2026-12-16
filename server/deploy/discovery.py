"""网段设备发现：并发 SendARP 探测在线设备（IP + MAC）。

原理：ARP 是链路层协议，不走 IP 路由、不受 Windows 防火墙拦截——
对网段内每个 IP 调用 Windows API SendARP，在线主机即返回其 MAC 地址。
无需在目标机器上安装任何东西，开机即可被发现。

约束：
- 仅支持与本机同链路（同网段/同 VLAN）的扫描；跨路由网段拿不到 MAC
- 单次扫描上限 1024 个主机地址（约 /22），超出提示缩小范围
"""

import ctypes
import ipaddress
import socket
import struct
from concurrent.futures import ThreadPoolExecutor

from server.pxe.subnets import parse_subnets

MAX_SCAN_HOSTS = 1024
_WORKERS = 64

#iphlpapi.dll：SendARP(DestIP, SrcIP, pMacAddr, pPhyAddrLen)
_arplib = None


def _arplib_handle():
    global _arplib
    if _arplib is None:
        _arplib = ctypes.WinDLL("iphlpapi.dll")
    return _arplib


def send_arp(ip: str) -> str:
    """SendARP 探测：返回 MAC 字符串（aa:bb:cc:…），主机不在线返回空串。"""
    ipaddr = ctypes.c_ulong(struct.unpack("<I", socket.inet_aton(ip))[0])
    mac_buf = ctypes.create_string_buffer(6)
    mac_len = ctypes.c_ulong(6)
    code = _arplib_handle().SendARP(ipaddr, 0, mac_buf, ctypes.byref(mac_len))
    if code != 0 or mac_len.value != 6:
        return ""
    return ":".join(f"{b:02x}" for b in mac_buf.raw[:6])


def scan_subnet(cidr: str) -> list[dict]:
    """扫描网段内在线设备，返回 [{ip, mac}]（按 IP 排序）。"""
    networks = parse_subnets([cidr])
    net = networks[0]
    hosts = [str(ip) for ip in net.hosts()]
    if len(hosts) > MAX_SCAN_HOSTS:
        raise ValueError(
            f"网段过大（{len(hosts)} 个地址），单次扫描最多 {MAX_SCAN_HOSTS} 个，"
            "请缩小范围（如 192.168.110.0/24）")
    if not hosts:
        return []

    with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        probed = list(pool.map(lambda ip: {"ip": ip, "mac": send_arp(ip)}, hosts))
    devices = [item for item in probed if item["mac"]]
    devices.sort(key=lambda item: tuple(int(x) for x in item["ip"].split(".")))
    return devices
