"""pytest 全局配置。

必须在任何 server 模块导入之前固定 IKEDEPLOY_DATA_DIR：
server/config.py 在首次导入时冻结 DATA_DIR，若某个测试模块先导入 server.db
再设置环境变量，会导致各测试文件使用不同数据库（隔离失效 + 污染工作区）。
"""

import os
import tempfile

os.environ["IKEDEPLOY_DATA_DIR"] = tempfile.mkdtemp(prefix="ikedeploy-test-")
