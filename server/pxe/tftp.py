"""TFTP 服务（RFC 1350 + blksize 协商，规格书 §6.2）。

只提供小型引导文件（白名单），大文件一律走 HTTP：
- RRQ / DATA / ACK / ERROR / OACK
- blksize 协商（默认 512，上限 1468）
- 超时重传（默认 3 秒，最多 5 次）
- 每次 RRQ 使用独立 UDP 端口（TID）并发传输
- 严格路径白名单，杜绝目录穿越
"""

import asyncio
import logging
import struct
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from server.pxe.subnets import ip_allowed

log = logging.getLogger("ikedeploy.pxe.tftp")

OP_RRQ = 1
OP_DATA = 3
OP_ACK = 4
OP_ERROR = 5
OP_OACK = 6

ERR_NOT_DEFINED = 0
ERR_FILE_NOT_FOUND = 1
ERR_ILLEGAL_OP = 4

# 仅允许这些引导文件通过 TFTP 下载
ALLOWED_FILES = {"undionly.kpxe", "ipxe.efi", "ipxe32.efi", "bootstrap.ipxe"}


def encode_error(code: int, message: str) -> bytes:
    return struct.pack("!HH", OP_ERROR, code) + message.encode() + b"\x00"


class TftpService:
    """UDP 69 上的 TFTP 读服务（仅 RRQ，不支持写入）。"""

    def __init__(self, root_dir: Path, port: int = 69, bind_host: str = "0.0.0.0",
                 dynamic_files: Optional[dict] = None, allowed_subnets=None):
        self.root_dir = Path(root_dir)
        self.port = port
        self.bind_host = bind_host
        # 动态文件（如 bootstrap.ipxe 由 bootmenu 生成）：name → callable() -> bytes
        self.dynamic_files = dynamic_files or {}
        # 网段白名单（ipaddress.IPv4Network 列表）；空 = 不限制
        self.allowed_subnets = list(allowed_subnets or [])
        self._transport: Optional[asyncio.DatagramTransport] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self.events: deque = deque(maxlen=200)

    def record(self, event: str, detail: str = "") -> None:
        self.events.append({
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "event": event, "detail": detail,
        })
        log.info("%s %s", event, detail)

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        service = self

        class Protocol(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, addr) -> None:
                asyncio.ensure_future(service.handle_datagram(data, addr))

        self._transport, _ = await self._loop.create_datagram_endpoint(
            Protocol, local_addr=(self.bind_host, self.port))
        # 支持 port=0 随机绑定（测试与隔离环境），回写实际端口
        self.port = self._transport.get_extra_info("sockname")[1]
        self.record("service_started", detail=f"udp/{self.port}")
        log.info("TFTP 已启动 udp/%s:%s root=%s", self.bind_host, self.port, self.root_dir)

    def stop(self) -> None:
        if self._transport:
            self._transport.close()
            self._transport = None
        self.record("service_stopped")

    def resolve_file(self, name: str) -> Optional[Path]:
        """白名单 + 路径穿越双重检查，非法返回 None。"""
        if name not in ALLOWED_FILES:
            return None
        candidate = (self.root_dir / name).resolve()
        if not str(candidate).startswith(str(self.root_dir.resolve())):
            return None
        return candidate if candidate.is_file() else None

    async def handle_datagram(self, data: bytes, addr) -> None:
        # 网段白名单：来源不在白名单内的 TFTP 请求直接拒绝
        if not ip_allowed(addr[0], self.allowed_subnets):
            self.record("subnet_rejected",
                        detail=f"来源 {addr[0]} 不在网段白名单内，拒绝 TFTP 请求")
            return
        if len(data) < 4:
            return
        opcode = struct.unpack("!H", data[:2])[0]
        if opcode != OP_RRQ:
            # 不支持写请求与其他操作
            await self._send_error(addr, ERR_ILLEGAL_OP, "only RRQ supported")
            return
        try:
            # RRQ: opcode | filename\0 | mode\0 | [opt\0 value\0]...
            parts = data[2:].split(b"\x00")
            filename = parts[0].decode("ascii", errors="strict")
            # Windows 客户端可能带反斜杠路径，只取文件名部分再匹配白名单
            filename = filename.replace("\\", "/").split("/")[-1]
            options = self._parse_options(parts[2:])
        except (UnicodeDecodeError, IndexError):
            await self._send_error(addr, ERR_ILLEGAL_OP, "malformed RRQ")
            return

        self.record("rrq", detail=f"file={filename} from={addr[0]}")
        if filename not in ALLOWED_FILES:
            self.record("rejected", detail=f"非白名单文件: {filename}")
            await self._send_error(addr, ERR_FILE_NOT_FOUND, "file not allowed")
            return

        content: Optional[bytes] = None
        if filename in self.dynamic_files:
            content = self.dynamic_files[filename]()
        else:
            path = self.resolve_file(filename)
            if path:
                content = path.read_bytes()
        if content is None:
            self.record("not_found", detail=filename)
            await self._send_error(addr, ERR_FILE_NOT_FOUND, "file not found")
            return

        blksize = 512
        options_ack: list[tuple[str, str]] = []
        if "blksize" in options:
            try:
                blksize = max(8, min(1468, int(options["blksize"])))
                options_ack.append(("blksize", str(blksize)))
            except ValueError:
                blksize = 512
        if "tsize" in options:
            # RFC 2349：客户端询问文件大小（通常 tsize=0），OACK 中返回实际字节数
            options_ack.append(("tsize", str(len(content))))
        asyncio.ensure_future(self._transfer(addr, filename, content, blksize, options_ack))

    @staticmethod
    def _parse_options(parts: list) -> dict:
        """解析 RRQ 尾部的选项区（已去掉 filename 与 mode），key/value 成对。"""
        options = {}
        items = [p for p in parts if p]
        for i in range(0, len(items) - 1, 2):
            try:
                options[items[i].decode().lower()] = items[i + 1].decode()
            except UnicodeDecodeError:
                continue
        return options

    async def _send_error(self, addr, code: int, message: str) -> None:
        if self._transport:
            self._transport.sendto(encode_error(code, message), addr)

    async def _transfer(self, addr, filename: str, content: bytes, blksize: int,
                        options_ack: list) -> None:
        """独立端口的块传输：可选 OACK 握手 → DATA → ACK，超时重传最多 5 次。"""
        loop = self._loop
        transport, protocol = await loop.create_datagram_endpoint(
            _TransferProtocol, local_addr=(self.bind_host, 0))
        try:
            if options_ack:
                # RFC 2347/2349：OACK 携带确认的 blksize / tsize，等客户端 ACK block 0
                payload = b"".join(
                    key.encode() + b"\x00" + value.encode() + b"\x00"
                    for key, value in options_ack)
                oack = struct.pack("!H", OP_OACK) + payload
                ok = await self._await_ack(transport, protocol, oack, addr, 0)
                if not ok:
                    self.record("transfer_failed", detail=f"file={filename} OACK 无应答")
                    return

            total_blocks = max(1, (len(content) + blksize - 1) // blksize)
            block = 1
            while block <= total_blocks:
                start = (block - 1) * blksize
                chunk = content[start:start + blksize]
                packet = struct.pack("!HH", OP_DATA, block) + chunk
                ok = await self._await_ack(transport, protocol, packet, addr, block)
                if not ok:
                    self.record("transfer_failed", detail=f"file={filename} 块{block}重传耗尽")
                    return
                block += 1
            self.record("transfer_done",
                        detail=f"file={filename} blocks={total_blocks} to={addr[0]}")
        finally:
            transport.close()

    @staticmethod
    async def _await_ack(transport, protocol, packet: bytes, addr, block: int) -> bool:
        """发送一个报文并等待对应 ACK，超时自动重传，成功返回 True。"""
        for attempt in range(5):
            protocol.ack_event = asyncio.Event()
            protocol.expected_block = block
            transport.sendto(packet, addr)
            try:
                await asyncio.wait_for(protocol.ack_event.wait(), timeout=3)
                return True
            except asyncio.TimeoutError:
                log.debug("TFTP 块 %d 超时重传 %d/5", block, attempt + 1)
        return False


class _TransferProtocol(asyncio.DatagramProtocol):
    """接收 ACK 并唤醒等待中的块发送协程。"""

    def __init__(self):
        self.ack_event: Optional[asyncio.Event] = None
        self.expected_block = 0

    def datagram_received(self, data: bytes, addr) -> None:
        if len(data) < 4:
            return
        opcode, block = struct.unpack("!HH", data[:4])
        if opcode == OP_ACK and block == self.expected_block and self.ack_event:
            self.ack_event.set()
