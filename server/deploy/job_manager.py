"""装机批次管理（规格书 §7.5 / §12.1）。

状态机：draft → running ⇄ paused → stopped / finished
- 仅 running 批次参与 PXE 白名单（bootmenu.find_active_job）与部署任务下发
- 破坏性授权在启动时显式开启，暂停不自动解除授权但下发端检查 DRY-RUN
- 批次启动时登记 job_machines 白名单，部署回执逐台流转
"""

import uuid

from server.db import db, utcnow
from server.deploy import driver_manager

VALID_TRANSITIONS = {
    "draft": {"running"},
    "running": {"paused", "stopped", "finished"},
    "paused": {"running", "stopped"},
    "stopped": set(),
    "finished": set(),
}


def _now() -> str:
    return utcnow()


def create_job(name: str, image_id: str, target_machine_ids: list[str],
               apply_mode: str = "dism") -> dict:
    from server.db import Database  # noqa: F401  仅语义引用
    image = db.query_one(
        "SELECT id, status FROM images WHERE id = ?", (image_id,))
    if not image:
        raise ValueError("镜像不存在")
    if image["status"] != "ready":
        raise ValueError(f"镜像状态不可用（{image['status']}），请先完成导入")
    if not target_machine_ids:
        raise ValueError("批次必须至少选择一台目标机器")

    machines = db.query(
        "SELECT id FROM machines WHERE id IN "
        f"({','.join('?' * len(target_machine_ids))})",
        tuple(target_machine_ids))
    missing = set(target_machine_ids) - {m["id"] for m in machines}
    if missing:
        raise ValueError(f"目标设备不存在: {', '.join(sorted(missing))}")

    job_id = uuid.uuid4().hex[:12]
    db.execute(
        """INSERT INTO jobs (id, name, image_id, target_scope, apply_mode,
               status, created_at) VALUES (?, ?, ?, 'explicit', ?, 'draft', ?)""",
        (job_id, name, image_id, apply_mode, _now()))
    # 创建即登记目标机器白名单（draft 可预览目标，启动时刷新状态）
    db.execute_many([
        ("""INSERT OR REPLACE INTO job_machines
                (job_id, machine_id, status, progress, created_at, updated_at)
            VALUES (?, ?, 'pending', 0, ?, ?)""",
         (job_id, machine_id, _now(), _now()))
        for machine_id in target_machine_ids])
    db.audit("admin", "job_create", target=job_id,
             detail={"image": image_id, "targets": len(target_machine_ids)})
    return get_job(job_id)


def get_job(job_id: str) -> dict | None:
    job = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    if not job:
        return None
    job["machines"] = db.query(
        """SELECT jm.*, m.hostname, m.mac, m.board_vendor, m.board_product
           FROM job_machines jm LEFT JOIN machines m ON m.id = jm.machine_id
           WHERE jm.job_id = ? ORDER BY jm.created_at""", (job_id,))
    return job


def list_jobs() -> list[dict]:
    jobs = db.query("SELECT * FROM jobs ORDER BY created_at DESC")
    for job in jobs:
        stats = db.query_one(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN status = 'finished' THEN 1 ELSE 0 END) AS done,
                      SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed
               FROM job_machines WHERE job_id = ?""", (job["id"],))
        job["total"] = stats["total"] or 0
        job["done"] = stats["done"] or 0
        job["failed"] = stats["failed"] or 0
    return jobs


def start_job(job_id: str, destructive_authorized: bool = False) -> dict:
    """启动批次：draft 或 paused → running，登记/刷新目标机器白名单。"""
    job = get_job(job_id)
    if not job:
        raise ValueError("批次不存在")
    if "running" not in VALID_TRANSITIONS.get(job["status"], set()):
        raise ValueError(f"批次状态 {job['status']} 不允许启动")
    db.execute(
        "UPDATE jobs SET status = 'running', destructive_authorized = ?, "
        "started_at = COALESCE(started_at, ?) WHERE id = ?",
        (1 if destructive_authorized else 0, _now(), job_id))
    for machine in job["machines"]:
        db.execute(
            """INSERT OR REPLACE INTO job_machines
                   (job_id, machine_id, status, progress, created_at, updated_at)
               VALUES (?, ?, 'pending', 0, ?, ?)""",
            (job_id, machine["machine_id"], _now(), _now()))
        db.execute(
            "UPDATE machines SET stage = 'deploying', updated_at = ? WHERE id = ?",
            (_now(), machine["machine_id"]))
    db.audit("admin", "job_start", target=job_id,
             detail={"destructive": destructive_authorized})
    return get_job(job_id)


def set_job_status(job_id: str, new_status: str) -> dict:
    job = get_job(job_id)
    if not job:
        raise ValueError("批次不存在")
    if new_status not in VALID_TRANSITIONS.get(job["status"], set()):
        raise ValueError(f"批次状态 {job['status']} 不允许转到 {new_status}")
    finished_at = _now() if new_status in ("stopped", "finished") else None
    if finished_at:
        db.execute(
            "UPDATE jobs SET status = ?, finished_at = ? WHERE id = ?",
            (new_status, finished_at, job_id))
    else:
        db.execute("UPDATE jobs SET status = ? WHERE id = ?", (new_status, job_id))
    db.audit("admin", f"job_{new_status}", target=job_id)
    return get_job(job_id)


def delete_job(job_id: str) -> None:
    job = get_job(job_id)
    if not job:
        raise ValueError("批次不存在")
    if job["status"] == "running":
        raise ValueError("运行中的批次必须先停止再删除")
    db.execute("DELETE FROM job_machines WHERE job_id = ?", (job_id,))
    db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    db.audit("admin", "job_delete", target=job_id)


def report_machine(job_id: str, machine_id: str, status: str,
                   error_message: str = "") -> None:
    """部署回执：job_machines 流转 + machines 台账 stage 同步。"""
    job_status = "finished" if status == "succeeded" else "failed"
    db.execute(
        """UPDATE job_machines SET status = ?, progress = 100,
               current_stage = 'completed', error_message = ?, updated_at = ?
           WHERE job_id = ? AND machine_id = ?""",
        (job_status, error_message, _now(), job_id, machine_id))
    stage = "finished" if status == "succeeded" else "driver_problem"
    db.execute(
        "UPDATE machines SET stage = ?, updated_at = ? WHERE id = ?",
        (stage, _now(), machine_id))
    # 全部完成后自动结束批次
    remaining = db.query_one(
        "SELECT COUNT(*) AS c FROM job_machines WHERE job_id = ? AND "
        "status IN ('pending', 'dispatched', 'deploying')", (job_id,))["c"]
    if remaining == 0:
        job = get_job(job_id)
        if job and job["status"] == "running":
            db.execute(
                "UPDATE jobs SET status = 'finished', finished_at = ? WHERE id = ?",
                (_now(), job_id))


def driver_packs_for_machine(machine: dict) -> list[dict]:
    """批次部署时该机器应注入的驱动包（§9.5 匹配 + 分发 URL）。"""
    suggestions = driver_manager.match_packs(machine)
    packs = []
    for item in suggestions:
        pack = driver_manager.get_pack(item["pack_id"])
        if not pack:
            continue
        packs.append({
            "pack_id": pack["id"],
            "name": pack["name"],
            "url": f"/api/v1/drivers/{pack['id']}/bundle",
            "reason": item["reason"],
        })
    return packs
