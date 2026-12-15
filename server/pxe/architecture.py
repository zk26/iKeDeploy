"""PXE 客户端架构识别与 DHCP 报文编解码。

规格书 §6.1：
- Option 60 = "PXEClient..." 标识 PXE 固件
- Option 93 = 客户端系统架构（2 字节大端）
- 架构映射：0=Legacy BIOS，6=EFI IA32，7=EFI BC，9=EFI x86-64
- 0x00 / 0x07 / 0x09 是不同架构，不可混同
"""

import struct
from dataclasses import dataclass, field
from typing import Optional

# Option 93 → (架构名称, TFTP 引导文件)
ARCHITECTURE_MAP = {
    0x0000: ("Legacy BIOS", "undionly.kpxe"),
    0x0001: ("EFI UEFI (旧)", "ipxe.efi"),
    0x0002: ("EFI UEFI (旧)", "ipxe.efi"),
    0x0003: ("EFI BC", "ipxe.efi"),
    0x0006: ("EFI IA32", "ipxe32.efi"),
    0x0007: ("EFI BC", "ipxe.efi"),
    0x0008: ("EFI x86-64", "ipxe.efi"),
    0x0009: ("EFI x86-64", "ipxe.efi"),
}

DEFAULT_BOOT_FILE = "undionly.kpxe"

# DHCP 消息类型
DHCP_DISCOVER = 1
DHCP_OFFER = 2
DHCP_REQUEST = 3
DHCP_ACK = 5

# DHCP 选项编号
OPT_PAD = 0
OPT_SUBNET_MASK = 1
OPT_REQUESTED_IP = 50
OPT_MSG_TYPE = 53
OPT_SERVER_ID = 54
OPT_PARAM_LIST = 55
OPT_MAX_MSG_SIZE = 57
OPT_VENDOR_CLASS = 60
OPT_CLIENT_ID = 61
OPT_TFTP_SERVER = 66
OPT_BOOT_FILE = 67
OPT_CLIENT_ARCH = 93
OPT_END = 255

_MAGIC_COOKIE = b"\x63\x82\x53\x63"


def architecture_name(arch_code: Optional[int]) -> str:
    """Option 93 架构码 → 可读名称；未知返回 Unknown。"""
    if arch_code is None:
        return "Unknown"
    name = ARCHITECTURE_MAP.get(arch_code)
    return name[0] if name else f"Unknown(0x{arch_code:04x})"


def boot_file_for(arch_code: Optional[int]) -> str:
    """按架构选择 TFTP 引导文件；未知架构回退 Legacy BIOS。"""
    entry = ARCHITECTURE_MAP.get(arch_code)
    return entry[1] if entry else DEFAULT_BOOT_FILE


@dataclass
class DhcpPacket:
    """BOOTP/DHCP 报文的解析结果（只保留 ProxyDHCP 关心的字段）。"""

    op: int = 0
    htype: int = 1
    xid: int = 0
    flags: int = 0
    ciaddr: bytes = b"\x00" * 4
    yiaddr: bytes = b"\x00" * 4
    chaddr: bytes = b"\x00" * 16
    options: dict = field(default_factory=dict)

    @property
    def mac(self) -> str:
        """客户端 MAC（BOOTP chaddr 前 hlen 字节，以太网为 6）。"""
        return ":".join(f"{b:02X}" for b in self.chaddr[:6])

    @property
    def is_pxe(self) -> bool:
        """Option 60 是否声明 PXEClient。"""
        vendor = self.options.get(OPT_VENDOR_CLASS, b"")
        return vendor.startswith(b"PXEClient")

    @property
    def is_ipxe(self) -> bool:
        """已运行 iPXE 的客户端（Option 175 或用户类标识），避免重复引导循环。"""
        # iPXE 会在 Option 175 (0xAF) 携带特征；部分固件用 Option 77 user class
        return 175 in self.options or self.options.get(77, b"") == b"iPXE"

    @property
    def arch(self) -> Optional[int]:
        """Option 93 客户端架构码。"""
        raw = self.options.get(OPT_CLIENT_ARCH)
        if raw and len(raw) >= 2:
            return struct.unpack("!H", raw[:2])[0]
        return None

    @property
    def message_type(self) -> Optional[int]:
        raw = self.options.get(OPT_MSG_TYPE)
        return raw[0] if raw else None

    @classmethod
    def parse(cls, data: bytes) -> "DhcpPacket":
        """解析 DHCP 报文；非法报文抛出 ValueError。"""
        if len(data) < 240:
            raise ValueError("DHCP 报文长度不足")
        if data[236:240] != _MAGIC_COOKIE:
            raise ValueError("DHCP magic cookie 不匹配")

        packet = cls(
            op=data[0],
            htype=data[1],
            xid=struct.unpack("!I", data[4:8])[0],
            flags=struct.unpack("!H", data[10:12])[0],
            ciaddr=data[12:16],
            yiaddr=data[16:20],
            chaddr=data[28:44],
        )
        # Option 解析（带越界保护）
        index = 240
        while index < len(data):
            code = data[index]
            if code == OPT_PAD:
                index += 1
                continue
            if code == OPT_END:
                break
            if index + 1 >= len(data):
                break
            length = data[index + 1]
            start = index + 2
            end = start + length
            if end > len(data):
                raise ValueError("DHCP Option 长度越界")
            packet.options[code] = data[start:end]
            index = end
        return packet


def _option(code: int, value: bytes) -> bytes:
    return bytes([code, len(value)]) + value


def build_proxy_reply(request: DhcpPacket, message_type: int, server_ip: str,
                      boot_file: str, tftp_ip: Optional[str] = None) -> bytes:
    """构造 ProxyDHCP 应答报文。

    关键安全约束（规格书 §6.1）：
    - yiaddr 恒为 0.0.0.0（ProxyDHCP 不分配客户端 IP）
    - siaddr = 服务端 IP，file = 引导文件名
    - Option 66 = TFTP 服务器，Option 67 = 引导文件
    - Option 60 = PXEClient（部分固件要求）
    """
    header = bytearray(236)
    header[0] = 2  # BOOTREPLY
    header[1] = request.htype
    header[2] = 6  # hlen
    struct.pack_into("!I", header, 4, request.xid)
    struct.pack_into("!H", header, 10, request.flags)
    header[12:16] = request.ciaddr
    # yiaddr 保持全零：ProxyDHCP 不提供 IP 地址
    header[16:20] = b"\x00" * 4
    header[20:24] = bytes(int(p) for p in server_ip.split("."))  # siaddr
    header[28:44] = request.chaddr
    header[44:108] = server_ip.encode().ljust(64, b"\x00")[:64]   # sname
    header[108:236] = boot_file.encode().ljust(128, b"\x00")[:128]  # file

    options = _MAGIC_COOKIE
    options += _option(OPT_MSG_TYPE, bytes([message_type]))
    options += _option(OPT_VENDOR_CLASS, b"PXEClient")
    options += _option(OPT_SERVER_ID, bytes(int(p) for p in server_ip.split(".")))
    options += _option(OPT_TFTP_SERVER, (tftp_ip or server_ip).encode())
    options += _option(OPT_BOOT_FILE, boot_file.encode())
    options += bytes([OPT_END])
    return bytes(header) + options + b"\x00" * 32  # 尾部填充，兼容旧固件
