"""PXE 应答范围：起始~结束 IP 段解析与来源匹配（只接收指定网点的装机请求）。

规则：
- 范围为空 = 不限制，应答所有来源（默认行为）
- 条目为 {"start": 起始IP, "end": 结束IP}；旧版 CIDR 字符串自动转换（配置迁移）
- ProxyDHCP 与 TFTP 收到请求时按来源 IP 过滤，范围外一律拒绝并记日志
- 范围内的 PXE 引导请求会自动登记进设备管理（发现即入库）
"""

import ipaddress


def range_from_subnet(cidr) -> dict:
    """旧版 CIDR 白名单条目转范围（兼容 data-config.json 里的历史配置）。"""
    net = ipaddress.IPv4Network(str(cidr).strip(), strict=False)
    if net.prefixlen < 31:
        hosts = (net.network_address + 1, net.broadcast_address - 1)
    else:
        hosts = (net.network_address, net.broadcast_address)
    return {"start": str(hosts[0]), "end": str(hosts[-1])}


def parse_ranges(entries) -> list:
    """解析应答范围列表，返回 [(起始int, 结束int)]；非法条目抛 ValueError（中文提示）。"""
    ranges = []
    for raw in entries or []:
        if isinstance(raw, str):
            raw = range_from_subnet(raw)
        start = str((raw or {}).get("start", "")).strip()
        end = str((raw or {}).get("end", "")).strip()
        if not start and not end:
            continue
        if not start or not end:
            raise ValueError(f"应答范围不完整：{raw}（起始与结束 IP 都必填）")
        try:
            addr_start = int(ipaddress.IPv4Address(start))
            addr_end = int(ipaddress.IPv4Address(end))
        except ValueError as exc:
            raise ValueError(
                f"无效的应答范围：{start} ~ {end}（正确示例 192.168.110.1 ~ 192.168.110.254）"
            ) from exc
        if addr_start > addr_end:
            raise ValueError(f"起始 IP 不能大于结束 IP：{start} ~ {end}")
        ranges.append((addr_start, addr_end))
    return ranges


def ip_allowed(ip: str, ranges) -> bool:
    """来源 IP 是否放行：范围为空恒放行；解析失败的一律拒绝。"""
    if not ranges:
        return True
    try:
        addr = int(ipaddress.IPv4Address(ip))
    except ValueError:
        return False
    return any(start <= addr <= end for start, end in ranges)
