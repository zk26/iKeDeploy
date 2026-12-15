"""日志模块：控制台 + 滚动文件（UTF-8），规格书要求全链路可追踪。"""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from server.config import APP_NAME, VERSION, LOG_DIR

_LOG_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_configured = False


def setup_logging(level: int = logging.INFO) -> None:
    """初始化根日志：控制台 + 滚动文件（单文件 5MB，保留 5 份）。"""
    global _configured
    if _configured:
        return

    formatter = logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT)

    file_handler = RotatingFileHandler(
        str(Path(LOG_DIR) / "ikedeploy.log"),
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)

    root = logging.getLogger()
    root.setLevel(level)
    root.addHandler(file_handler)
    root.addHandler(console_handler)

    # 降低第三方库日志噪音
    for noisy in ("uvicorn.access", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _configured = True
    logging.getLogger(__name__).info("%s v%s 日志系统初始化完成", APP_NAME, VERSION)
