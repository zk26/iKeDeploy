"""数据库模块测试：建表、读写、审计。"""

import tempfile
from pathlib import Path

from server.db import Database, utcnow


def make_db() -> Database:
    tmp = Path(tempfile.mkdtemp())
    database = Database(tmp / "pxe.db")
    database.init_schema()
    return database


def test_schema_all_tables():
    database = make_db()
    rows = database.query(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )
    names = {row["name"] for row in rows}
    expected = {"machines", "images", "driver_packs", "pack_hwids", "board_driver_map",
                "tasks", "jobs", "job_machines", "agent_tokens", "audit_logs"}
    assert expected <= names


def test_machine_roundtrip():
    database = make_db()
    database.execute(
        "INSERT INTO machines (id, mac, hostname, board_vendor, board_product, "
        "stage, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("m-001", "AA:BB:CC:DD:EE:01", "PC-01", "ASUS", "PRIME B760M-K",
         "finished", utcnow(), utcnow()),
    )
    machine = database.query_one("SELECT * FROM machines WHERE id = ?", ("m-001",))
    assert machine["hostname"] == "PC-01"
    assert machine["board_product"] == "PRIME B760M-K"


def test_task_defaults():
    database = make_db()
    database.execute(
        "INSERT INTO tasks (machine_id, kind, created_at) VALUES (?, ?, ?)",
        ("m-001", "install_drivers", utcnow()),
    )
    task = database.query_one("SELECT * FROM tasks ORDER BY id DESC")
    assert task["status"] == "pending"
    assert task["retry_count"] == 0


def test_audit_log():
    database = make_db()
    database.audit("admin", "create_job", detail={"job": "j-1"})
    row = database.query_one("SELECT * FROM audit_logs ORDER BY id DESC")
    assert row["action"] == "create_job"
    assert "j-1" in row["detail_json"]


def test_concurrent_writes():
    import threading
    database = make_db()
    def writer(index: int) -> None:
        for i in range(20):
            database.execute(
                "INSERT INTO audit_logs (actor, action, created_at) VALUES (?, ?, ?)",
                (f"t{index}", "test", utcnow()),
            )
    threads = [threading.Thread(target=writer, args=(i,)) for i in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    count = database.query_one("SELECT COUNT(*) AS c FROM audit_logs")["c"]
    assert count == 100
