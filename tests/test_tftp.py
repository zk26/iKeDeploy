"""TFTP 单元测试：白名单、路径安全、真实 loopback 块传输。"""

import asyncio
import os
import struct
import tempfile
from pathlib import Path


from server.pxe.tftp import TftpService  # noqa: E402


def make_service() -> TftpService:
    root = Path(tempfile.mkdtemp())
    (root / "undionly.kpxe").write_bytes(b"PXE-BINARY" * 300)  # 3000 字节多文件
    (root / "secret.txt").write_bytes(b"not allowed")
    return TftpService(root_dir=root, bind_host="127.0.0.1", port=0)


def test_whitelist_and_traversal():
    service = make_service()
    assert service.resolve_file("undionly.kpxe") is not None
    assert service.resolve_file("secret.txt") is None
    assert service.resolve_file("../../../windows/system32/cmd.exe") is None
    assert service.resolve_file("ipxe.efi") is None  # 白名单内但文件不存在


def test_full_rrq_transfer():
    """真实 UDP loopback：RRQ → DATA×N → ACK，校验内容逐字节一致。"""
    async def scenario():
        service = make_service()
        await service.start()
        try:
            loop = asyncio.get_running_loop()
            received = asyncio.Queue()

            class Client(asyncio.DatagramProtocol):
                def datagram_received(self, data, addr):
                    received.put_nowait((data, addr))

            transport, _ = await loop.create_datagram_endpoint(
                Client, local_addr=("127.0.0.1", 0))
            try:
                server = ("127.0.0.1", service.port)
                transport.sendto(struct.pack("!H", 1) + b"undionly.kpxe\x00octet\x00", server)
                content = bytearray()
                blocks = 0
                server_addr = None
                while True:
                    data, addr = await asyncio.wait_for(received.get(), timeout=6)
                    opcode, block = struct.unpack("!HH", data[:4])
                    assert opcode == 3
                    server_addr = addr
                    content.extend(data[4:])
                    blocks += 1
                    transport.sendto(struct.pack("!HH", 4, block), addr)
                    if len(data[4:]) < 512:
                        break
                expected = b"PXE-BINARY" * 300
                assert bytes(content) == expected
                assert blocks == (len(expected) + 511) // 512
            finally:
                transport.close()
        finally:
            service.stop()

    asyncio.run(scenario())


def test_blksize_negotiation():
    """RRQ 带 blksize=1024：先收 OACK，回 ACK0，随后按 1024 块传输。"""
    async def scenario():
        service = make_service()
        await service.start()
        try:
            loop = asyncio.get_running_loop()
            received = asyncio.Queue()

            class Client(asyncio.DatagramProtocol):
                def datagram_received(self, data, addr):
                    received.put_nowait((data, addr))

            transport, _ = await loop.create_datagram_endpoint(
                Client, local_addr=("127.0.0.1", 0))
            try:
                server = ("127.0.0.1", service.port)
                transport.sendto(
                    struct.pack("!H", 1) + b"undionly.kpxe\x00octet\x00blksize\x001024\x00",
                    server)
                # OACK
                data, addr = await asyncio.wait_for(received.get(), timeout=6)
                assert struct.unpack("!H", data[:2])[0] == 6
                assert b"1024" in data
                transport.sendto(struct.pack("!HH", 4, 0), addr)
                # DATA block1，长度应为 1024
                data, addr = await asyncio.wait_for(received.get(), timeout=6)
                opcode, block = struct.unpack("!HH", data[:4])
                assert opcode == 3 and block == 1
                assert len(data[4:]) == 1024
                transport.sendto(struct.pack("!HH", 4, 1), addr)
            finally:
                transport.close()
        finally:
            service.stop()

    asyncio.run(scenario())


def test_tsize_only_negotiation():
    """RRQ 只带 tsize=0：OACK 返回实际文件大小，ACK0 后按默认 512 块传输。"""
    async def scenario():
        service = make_service()
        await service.start()
        try:
            loop = asyncio.get_running_loop()
            received = asyncio.Queue()

            class Client(asyncio.DatagramProtocol):
                def datagram_received(self, data, addr):
                    received.put_nowait((data, addr))

            transport, _ = await loop.create_datagram_endpoint(
                Client, local_addr=("127.0.0.1", 0))
            try:
                server = ("127.0.0.1", service.port)
                transport.sendto(
                    struct.pack("!H", 1) + b"undionly.kpxe\x00octet\x00tsize\x000\x00",
                    server)
                data, addr = await asyncio.wait_for(received.get(), timeout=6)
                assert struct.unpack("!H", data[:2])[0] == 6  # OACK
                assert b"tsize\x003000\x00" in data
                assert b"blksize" not in data  # 未请求 blksize 不得回应
                transport.sendto(struct.pack("!HH", 4, 0), addr)
                data, addr = await asyncio.wait_for(received.get(), timeout=6)
                opcode, block = struct.unpack("!HH", data[:4])
                assert opcode == 3 and block == 1
                assert len(data[4:]) == 512  # 默认块大小
                transport.sendto(struct.pack("!HH", 4, 1), addr)
            finally:
                transport.close()
        finally:
            service.stop()

    asyncio.run(scenario())


def test_blksize_and_tsize_combined():
    """blksize=1024 + tsize=0 组合：OACK 同时携带两项，随后按 1024 块传输。"""
    async def scenario():
        service = make_service()
        await service.start()
        try:
            loop = asyncio.get_running_loop()
            received = asyncio.Queue()

            class Client(asyncio.DatagramProtocol):
                def datagram_received(self, data, addr):
                    received.put_nowait((data, addr))

            transport, _ = await loop.create_datagram_endpoint(
                Client, local_addr=("127.0.0.1", 0))
            try:
                server = ("127.0.0.1", service.port)
                transport.sendto(
                    struct.pack("!H", 1) + b"undionly.kpxe\x00octet\x00"
                    b"blksize\x001024\x00tsize\x000\x00", server)
                data, addr = await asyncio.wait_for(received.get(), timeout=6)
                assert struct.unpack("!H", data[:2])[0] == 6
                assert b"blksize\x001024\x00" in data
                assert b"tsize\x003000\x00" in data
                transport.sendto(struct.pack("!HH", 4, 0), addr)
                data, addr = await asyncio.wait_for(received.get(), timeout=6)
                opcode, block = struct.unpack("!HH", data[:4])
                assert opcode == 3 and block == 1
                assert len(data[4:]) == 1024
                transport.sendto(struct.pack("!HH", 4, 1), addr)
            finally:
                transport.close()
        finally:
            service.stop()

    asyncio.run(scenario())


def test_non_whitelist_rejected():
    async def scenario():
        service = make_service()
        await service.start()
        try:
            loop = asyncio.get_running_loop()
            received = asyncio.Queue()

            class Client(asyncio.DatagramProtocol):
                def datagram_received(self, data, addr):
                    received.put_nowait((data, addr))

            transport, _ = await loop.create_datagram_endpoint(
                Client, local_addr=("127.0.0.1", 0))
            try:
                server = ("127.0.0.1", service.port)
                transport.sendto(struct.pack("!H", 1) + b"secret.txt\x00octet\x00", server)
                data, _ = await asyncio.wait_for(received.get(), timeout=6)
                opcode, code = struct.unpack("!HH", data[:4])
                assert opcode == 5 and code == 1  # ERROR file not found
            finally:
                transport.close()
        finally:
            service.stop()

    asyncio.run(scenario())
