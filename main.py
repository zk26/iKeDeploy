"""iKeDeploy 服务端一键启动入口。

用法：
    python main.py [--host 0.0.0.0] [--port 8080]

浏览器打开 http://127.0.0.1:8080 即可进入 Web 管理控制台。
"""

import argparse
import logging

import uvicorn

from server.config import APP_TITLE, SERVER_CONFIG, VERSION
from server.logger import setup_logging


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

    # 直接传入 app 对象而非模块字符串，保证 PyInstaller 打包后可靠导入
    from server.main import app
    uvicorn.run(app, host=args.host, port=args.port,
                log_config=None, access_log=False)


if __name__ == "__main__":
    main()
