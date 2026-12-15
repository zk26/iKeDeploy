"""项目根配置入口。

实际配置全部位于 server/config.py，此文件仅作兼容转发，
允许 `import config` 的用法与规格书目录结构保持一致。
"""

from server.config import (  # noqa: F401
    APP_NAME,
    APP_TITLE,
    APP_SLOGAN,
    VERSION,
    DATA_DIR,
    SERVER_CONFIG,
    PXE_CONFIG,
    DEPLOY_CONFIG,
    AGENT_CONFIG,
    STORAGE_CONFIG,
)
