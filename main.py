"""iKeDeploy 服务端一键启动入口。

用法：
    python main.py [--host 0.0.0.0] [--port 8080]

浏览器打开 http://127.0.0.1:8080 即可进入 Web 管理控制台。
"""

import argparse
import logging
import subprocess
import sys

import uvicorn

from server.config import APP_TITLE, SERVER_CONFIG, VERSION
from server.logger import setup_logging

# 防火墙规则名（与 build/installer.nsh 中写入的规则保持一致）
FIREWALL_RULE_NAME = "iKeDeploy 服务端内核"


def ensure_firewall_rule() -> None:
    """打包模式启动兜底：防火墙放行服务端内核入站（UDP 67/69 + TCP 8080）。

    安装器已写规则，此处覆盖安装器未运行到位的场景（如手动替换文件）。
    程序级放行一次覆盖全部端口；非管理员或非打包模式直接跳过。
    """
    if not getattr(sys, "frozen", False):
        return
    try:
        import ctypes
        if ctypes.windll.shell32.IsUserAnAdmin() == 0:
            return
        check = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule",
             "name=" + FIREWALL_RULE_NAME], capture_output=True)
        if check.returncode == 0:
            return  # 规则已存在
        result = subprocess.run(
            ["netsh", "advfirewall", "firewall", "add", "rule",
             "name=" + FIREWALL_RULE_NAME, "dir=in", "action=allow",
             "program=" + sys.executable, "enable=yes", "profile=any"],
            capture_output=True)
        logging.getLogger("ikedeploy").info(
            "防火墙放行规则写入：%s（exit=%s）",
            "成功" if result.returncode == 0 else "失败", result.returncode)
    except Exception as exc:
        logging.getLogger("ikedeploy").warning(
            "防火墙规则检查失败（不影响服务运行）：%s", exc)


def main() -> None:
    parser = argparse.ArgumentParser(description=APP_TITLE)
    parser.add_argument("--host", default=SERVER_CONFIG["host"],
                        help="监听地址（默认 0.0.0.0）")
    parser.add_argument("--port", type=int, default=SERVER_CONFIG["port"],
                        help="监听端口（默认 8080）")
    args = parser.parse_args()

    SERVER_CONFIG["host"] = args.host
    SERVER_CONFIG["port"] = args.port

    setup_logging()
    log = logging.getLogger("ikedeploy")
    log.info("%s v%s 正在启动：%s:%s", APP_TITLE, VERSION, args.host, args.port)
    ensure_firewall_rule()

    # 直接传入 app 对象而非模块字符串，保证 PyInstaller 打包后可靠导入
    from server.main import app
    uvicorn.run(app, host=args.host, port=args.port,
                log_config=None, access_log=False)


if __name__ == "__main__":
    main()
