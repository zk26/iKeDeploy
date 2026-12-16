"""PXE 网段白名单：CIDR 解析与来源 IP 匹配（网点只接收指定网段的装机请求）。

规则：
- 白名单为空 = 不限制，应答所有网段（兼容原行为）
- 条目支持 CIDR（192.168.110.0/24）或单 IP（192.168.110.23，按 /32 处理）
- ProxyDHCP 与 TFTP 在收到请求时按来源 IP 过滤，白名单外一律拒绝并记日志
"""

import ipaddress


def parse_subnets(values) -> list:
    """解析网段列表；非法条目抛 ValueError（中文提示，供 API 直接返回）。"""
    networks = []
    for raw in values or []:
        text = str(raw).strip()
        if not text:
            continue
        if "/" not in text:
            text += "/32"
        try:
            networks.append(ipaddress.IPv4Network(text, strict=False))
        except ValueError as exc:
            raise ValueError(
                f"无效的网段：{raw}（正确示例 192.168.110.0/24 或 192.168.110.23）"
            ) from exc
    return networks


def ip_allowed(ip: str, networks) -> bool:
    """来源 IP 是否放行：白名单为空恒放行；解析失败的一律拒绝。"""
    if not networks:
        return True
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    return any(addr in net for net in networks)
