"""SQLite 数据库模块。

设计要点（规格书 §3.1 / §5）：
- WAL 模式 + 写操作互斥锁，避免多线程并发写冲突。
- 连接按线程隔离（threading.local），事务短小。
- 所有时间统一使用本地时间 ISO 8601 格式（带时区偏移，控制台直接展示）。
- 覆盖规格书 §5 的全部 10 张表。
"""

import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional


def now_ts() -> str:
    """本地时间 ISO 8601 字符串（带时区偏移）。

    单机局域网部署工具，使用者与服务器在同一时区，直接存本地时间
    避免控制台显示与实际相差时区；所有写入/比较成对使用本函数，语义一致。
    """
    return datetime.now().astimezone().isoformat(timespec="seconds")


SCHEMA = """
CREATE TABLE IF NOT EXISTS machines (
    id TEXT PRIMARY KEY,
    smbios_uuid TEXT,
    mac TEXT,
    hostname TEXT,

    board_vendor TEXT,
    board_product TEXT,
    board_version TEXT,

    model TEXT,
    cpu TEXT,
    memory_gb REAL,

    os_name TEXT,
    os_build TEXT,
    architecture TEXT,

    hwids_json TEXT,
    devices_json TEXT,
    problem_devices_json TEXT,

    stage TEXT DEFAULT 'unknown',
    agent_version TEXT,

    -- 固定 IP（台账编辑设置，部署 unattend 首登时下发）
    static_ip TEXT,
    static_netmask TEXT,
    static_gateway TEXT,
    static_dns TEXT,

    last_seen TEXT,
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_machines_mac ON machines(mac);
CREATE INDEX IF NOT EXISTS idx_machines_stage ON machines(stage);

CREATE TABLE IF NOT EXISTS images (
    id TEXT PRIMARY KEY,
    name TEXT,
    version TEXT,
    architecture TEXT,
    source_type TEXT,
    source_path TEXT,
    install_path TEXT,
    sha256 TEXT,
    image_index INTEGER,
    image_name TEXT,
    size INTEGER,
    status TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS driver_packs (
    id TEXT PRIMARY KEY,
    name TEXT,
    vendor TEXT,
    version TEXT,

    os_compatibility TEXT,
    architecture TEXT,

    source TEXT,
    origin_url TEXT,

    size INTEGER,
    sha256 TEXT,
    local_path TEXT,

    inf_count INTEGER DEFAULT 0,
    hwid_count INTEGER DEFAULT 0,

    status TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS pack_hwids (
    pack_id TEXT,
    hwid TEXT,
    inf_name TEXT,

    PRIMARY KEY (pack_id, hwid, inf_name)
);

CREATE TABLE IF NOT EXISTS board_driver_map (
    board_vendor TEXT,
    board_product TEXT,
    pack_id TEXT,

    priority INTEGER DEFAULT 100,
    auto_suggested INTEGER DEFAULT 0,
    approved INTEGER DEFAULT 0,

    created_at TEXT,

    PRIMARY KEY (board_vendor, board_product, pack_id)
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    machine_id TEXT,
    kind TEXT,

    payload_json TEXT,

    status TEXT DEFAULT 'pending',
    retry_count INTEGER DEFAULT 0,

    created_at TEXT,
    started_at TEXT,
    finished_at TEXT,

    result_json TEXT,
    error_message TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_machine ON tasks(machine_id);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,

    name TEXT,
    image_id TEXT,

    target_scope TEXT,
    max_concurrent INTEGER DEFAULT 10,

    apply_mode TEXT,
    status TEXT,

    destructive_authorized INTEGER DEFAULT 0,

    -- 快速装机选项（设备页勾选装机时写入）
    unattended INTEGER DEFAULT 1,
    hostname_prefix TEXT,
    custom_password TEXT,

    created_at TEXT,
    started_at TEXT,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS job_machines (
    job_id TEXT,
    machine_id TEXT,

    status TEXT,
    progress INTEGER DEFAULT 0,

    current_stage TEXT,
    error_message TEXT,

    created_at TEXT,
    updated_at TEXT,

    PRIMARY KEY (job_id, machine_id)
);

CREATE TABLE IF NOT EXISTS agent_tokens (
    machine_id TEXT PRIMARY KEY,
    token_hash TEXT,
    created_at TEXT,
    last_used TEXT,
    revoked INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT,
    category TEXT,
    action TEXT,
    target TEXT,
    detail_json TEXT,
    created_at TEXT
);
"""


class Database:
    """线程安全的 SQLite 访问封装。

    - 每线程一个连接（WAL 模式允许并发读）。
    - 写操作通过全局互斥锁串行化，事务内自动提交/回滚。
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.Lock()

    def _connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.path), timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            self._local.conn = conn
        return conn

    def init_schema(self) -> None:
        """创建全部数据表（幂等），并为旧库补齐新增列。"""
        with self._write_lock:
            conn = self._connection()
            conn.executescript(SCHEMA)
            conn.commit()
        self._migrate_columns()

    def _migrate_columns(self) -> None:
        """对已存在的旧库按需 ALTER TABLE（幂等）。"""
        migrations = {
            "driver_packs": [("inf_count", "INTEGER DEFAULT 0"),
                             ("hwid_count", "INTEGER DEFAULT 0")],
            "audit_logs": [("category", "TEXT")],
            "machines": [("static_ip", "TEXT"),
                         ("static_netmask", "TEXT"),
                         ("static_gateway", "TEXT"),
                         ("static_dns", "TEXT")],
            "jobs": [("unattended", "INTEGER DEFAULT 1"),
                     ("hostname_prefix", "TEXT"),
                     ("custom_password", "TEXT")],
        }
        with self._write_lock:
            conn = self._connection()
            for table, columns in migrations.items():
                existing = {row["name"] for row in conn.execute(
                    f"PRAGMA table_info({table})").fetchall()}
                if not existing:
                    continue
                for name, ddl in columns:
                    if name not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
            conn.commit()

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        """执行只读查询，返回字典列表。"""
        conn = self._connection()
        cursor = conn.execute(sql, tuple(params))
        return [dict(row) for row in cursor.fetchall()]

    def query_one(self, sql: str, params: Iterable[Any] = ()) -> Optional[dict]:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        """执行写入操作，返回受影响行数。"""
        with self._write_lock:
            conn = self._connection()
            try:
                cursor = conn.execute(sql, tuple(params))
                conn.commit()
                return cursor.rowcount
            except sqlite3.Error:
                conn.rollback()
                raise

    def insert(self, sql: str, params: Iterable[Any] = ()) -> int:
        """执行 INSERT，返回自增主键（lastrowid）。"""
        with self._write_lock:
            conn = self._connection()
            try:
                cursor = conn.execute(sql, tuple(params))
                conn.commit()
                return cursor.lastrowid or 0
            except sqlite3.Error:
                conn.rollback()
                raise

    def execute_many(self, statements: list[tuple[str, tuple]]) -> None:
        """在单个事务中执行多条写入语句。"""
        with self._write_lock:
            conn = self._connection()
            try:
                for sql, params in statements:
                    conn.execute(sql, tuple(params))
                conn.commit()
            except sqlite3.Error:
                conn.rollback()
                raise

    def audit(self, actor: str, action: str, target: str = "",
              detail: Optional[dict] = None) -> None:
        """记录操作审计日志（规格书 §5.10）。actor 兼作类别（admin/agent/deploy）。"""
        import json
        self.execute(
            "INSERT INTO audit_logs (actor, category, action, target, detail_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (actor, actor, action, target,
             json.dumps(detail, ensure_ascii=False) if detail else None,
             now_ts()),
        )

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None


# 全局数据库实例（路径由配置模块决定，启动时初始化）
from server.config import DATABASE_PATH  # noqa: E402

db = Database(DATABASE_PATH)
